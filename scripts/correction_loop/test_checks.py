"""Each rule must flag the mistake it was written for and leave correct code alone."""

import contextlib
import io
import itertools
import json
import shlex
import subprocess
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

import checks

EM = checks.EM_DASH
EN = checks.EN_DASH


class TreeCase(unittest.TestCase):
    """A scratch git repository to run the tree rules against."""

    def setUp(self) -> None:
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.git("init", "-q", "-b", "main")
        self.git("config", "core.hooksPath", "/dev/null")

    def git(self, *args: str) -> str:
        return subprocess.run(
            [
                "git",
                "-C",
                str(self.root),
                "-c",
                "user.name=Test",
                "-c",
                "user.email=test@example.com",
                "-c",
                "commit.gpgsign=false",
                "-c",
                "color.ui=false",
                *args,
            ],
            capture_output=True,
            check=True,
            text=True,
        ).stdout

    def write(self, path: str, text: str) -> None:
        target = self.root / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")

    def commit(self, message: str) -> str:
        self.git("add", "-A")
        self.git("commit", "-q", "--allow-empty", "-m", message)
        return self.git("rev-parse", "HEAD").strip()

    def scan(self, rule_id: str) -> list[checks.Finding]:
        return checks.run_tree_rules(self.root, [rule_id])[rule_id]

    def run_main(self, *args: str) -> tuple[int, str]:
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            code = checks.main(["--root", str(self.root), *args])
        return code, out.getvalue()


class DashInCopyTests(TreeCase):
    def test_flags_em_dash_en_dash_and_entity_in_docs(self) -> None:
        self.write(
            "docs/guide.md",
            f"One {EM} two\nplain line\nPages 3{EN}4 and &mdash; here\n",
        )
        found = [(f.line, f.col, f.detail) for f in self.scan("AMW001")]
        self.assertEqual(
            found,
            [(1, 5, "em dash"), (3, 8, "en dash"), (3, 15, "dash entity &mdash;")],
        )

    def test_hyphens_and_minus_signs_are_not_dashes(self) -> None:
        self.write(
            "docs/guide.md",
            "A well-known case - with a spaced hyphen, and 3-4 pages.\n",
        )
        self.assertEqual(self.scan("AMW001"), [])

    def test_license_text_is_not_copy(self) -> None:
        self.write("LICENSE", f"Terms {EM} conditions\n")
        self.write("gateway/LICENSE.md", f"Terms {EM} conditions\n")
        self.assertEqual(self.scan("AMW001"), [])

    def test_flags_product_strings_but_not_comments_or_tests(self) -> None:
        self.write(
            "gateway/app/errors.py",
            f'# a comment with {EM} is not copy\nMESSAGE = "Denied {EM} no permit"\n',
        )
        self.write(
            "gateway/app/tests/test_errors.py", f'CASE = "Denied {EM} no permit"\n'
        )
        self.write("gateway/scripts/tool.py", f'NOTE = "internal {EM} script"\n')
        found = [(f.path, f.line, f.detail) for f in self.scan("AMW001")]
        self.assertEqual(found, [("gateway/app/errors.py", 2, "em dash in a string")])

    def test_reports_the_line_inside_a_multiline_string(self) -> None:
        self.write(
            "sdk/python/src/amw/help.py", f'TEXT = """first\nsecond {EM} third\n"""\n'
        )
        self.assertEqual([f.line for f in self.scan("AMW001")], [2])

    def test_flags_site_script_strings_but_not_comments(self) -> None:
        self.write(
            "site/app.js", f'// note {EM} skipped\nconst label = "Pay {EM} now";\n'
        )
        self.assertEqual(
            [(f.path, f.line) for f in self.scan("AMW001")], [("site/app.js", 2)]
        )


class ScriptLexerTests(TreeCase):
    SOURCE = (
        f'const a = "Use // x {EM} y";\n'
        f"const b = `see https://example.com/a\nthen {EM} wait`;\n"
        f"/* block {EM} comment\n   second {EM} line TODO */\n"
        f"const c = 'it\\'s {EM} fine'; // HACK {EM} note\n"
        'const d = "Use // TODO here";\n'
    )

    def test_a_comment_marker_inside_a_string_starts_no_comment(self) -> None:
        self.write("site/app.js", self.SOURCE)
        lines = self.SOURCE.split("\n")
        self.assertEqual(
            [(f.line, f.col) for f in self.scan("AMW001")],
            [
                (1, lines[0].index(EM) + 1),
                (3, lines[2].index(EM) + 1),
                (6, lines[5].index(EM) + 1),
            ],
        )

    def test_comments_are_found_on_every_line_of_a_block(self) -> None:
        self.write("site/app.js", self.SOURCE)
        self.assertEqual(
            [(f.line, f.detail) for f in self.scan("AMW003")],
            [
                (5, "excuses a workaround or defers work"),
                (6, "excuses a workaround or defers work"),
            ],
        )

    def test_code_keeps_its_columns_and_comments_keep_their_lines(self) -> None:
        code, comments = checks.split_js("a(); // one\n/* two\n   three */ b();\n")
        self.assertEqual(code, ["a();       ", "      ", "            b();", ""])
        self.assertEqual(
            comments, [(1, 5, "// one"), (2, 0, "/* two"), (3, 3, "three */")]
        )

    def test_a_template_literal_stays_code_across_its_lines(self) -> None:
        code, comments = checks.split_js(
            "const t = `first\nsecond // TODO text\nthird`; // real\n"
        )
        self.assertEqual(code[1], "second // TODO text")
        self.assertEqual(comments, [(3, 8, "// real")])

    def test_a_url_outside_a_string_starts_no_comment(self) -> None:
        line = "<a>see https://example.com/a</a> // real"
        code, comments = checks.split_js(line + "\n")
        self.assertEqual(comments, [(1, line.index("// real"), "// real")])
        self.assertEqual(code[0].rstrip(), "<a>see https://example.com/a</a>")

    def test_an_unclosed_quote_ends_with_its_line(self) -> None:
        _, comments = checks.split_js("const a = 'oops\n// TODO next\n")
        self.assertEqual(comments, [(2, 0, "// TODO next")])


class ApacheImportsGatewayTests(TreeCase):
    def test_flags_every_way_of_importing_the_gateway(self) -> None:
        self.write(
            "sdk/python/src/amw/cli.py",
            "import importlib\n"
            "import app\n"
            "from app.replay.cli import main\n"
            "def lazy():\n"
            '    return importlib.import_module("app.replay")\n'
            'legacy = __import__("app.core")\n',
        )
        found = [(f.line, f.detail) for f in self.scan("AMW002")]
        self.assertEqual(
            sorted(found),
            [
                (2, "import app"),
                (3, "from app.replay.cli import ..."),
                (5, 'import_module("app.replay")'),
                (6, '__import__("app.core")'),
            ],
        )

    def test_a_sibling_app_module_cannot_hide_a_gateway_submodule(self) -> None:
        self.write("sdk/tool/app.py", "name = 1\n")
        self.write(
            "sdk/tool/main.py", "from app import name\nfrom app.replay import run\n"
        )
        self.assertEqual(
            [(f.line, f.detail) for f in self.scan("AMW002")],
            [(2, "from app.replay import ...")],
        )
        # A local package can have submodules of its own.
        self.write("sdk/tool/app/__init__.py", "")
        self.assertEqual(self.scan("AMW002"), [])

    def test_leaves_other_modules_alone(self) -> None:
        self.write(
            "integrations/langchain/src/tool.py",
            "import application\nfrom apps import x\nfrom .app import y\nimport amw.app\n",
        )
        self.assertEqual(self.scan("AMW002"), [])

    def test_a_local_app_module_is_not_the_gateway(self) -> None:
        self.write("integrations/demo/app.py", "VALUE = 1\n")
        self.write("integrations/demo/run.py", "from app import VALUE\n")
        self.assertEqual(self.scan("AMW002"), [])

    def test_the_gateway_may_import_itself(self) -> None:
        self.write("gateway/app/main.py", "from app.core import config\n")
        self.assertEqual(self.scan("AMW002"), [])


class RouterImportTests(TreeCase):
    def found(self) -> list[tuple[str, int, str]]:
        return sorted((f.path, f.line, f.detail) for f in self.scan("AMW006"))

    def test_flags_every_way_a_lower_package_imports_a_router(self) -> None:
        self.write(
            "gateway/app/services/demo.py",
            "import importlib\n"
            "import app.routers.mcp\n"
            "from app.routers.mcp_standard import ttl\n"
            "from app import routers\n"
            "from ..routers.mcp import run\n"
            "from .. import routers as http\n"
            "def lazy():\n"
            "    from ..routers import mcp\n"
            '    return importlib.import_module("app.routers.mcp")\n'
            'legacy = __import__("app.routers")\n',
        )
        path = "gateway/app/services/demo.py"
        self.assertEqual(
            self.found(),
            [
                (path, 2, "import app.routers.mcp"),
                (path, 3, "from app.routers.mcp_standard import ..."),
                (path, 4, "from app import routers"),
                (path, 5, "from app.routers.mcp import ..."),
                (path, 6, "from app import routers"),
                (path, 8, "from app.routers import ..."),
                (path, 9, 'import_module("app.routers.mcp")'),
                (path, 10, '__import__("app.routers")'),
            ],
        )

    def test_a_relative_import_is_read_from_where_the_file_sits(self) -> None:
        self.write(
            "gateway/app/services/billing/ledger.py",
            "from ...routers.mcp import run\nfrom ..routers import local\n",
        )
        self.write("gateway/app/trust/__init__.py", "from ..routers import mcp\n")
        self.write("gateway/app/worker.py", "from .routers import mcp\n")
        self.assertEqual(
            self.found(),
            [
                # Two dots from services/billing name app.services, not app.
                (
                    "gateway/app/services/billing/ledger.py",
                    1,
                    "from app.routers.mcp import ...",
                ),
                ("gateway/app/trust/__init__.py", 1, "from app.routers import ..."),
                ("gateway/app/worker.py", 1, "from app.routers import ..."),
            ],
        )

    def test_a_relative_name_handed_to_importlib_is_resolved_too(self) -> None:
        self.write(
            "gateway/app/services/demo.py",
            "import importlib\n"
            'mcp = importlib.import_module("..routers.mcp", __package__)\n'
            'local = importlib.import_module(".routers", __package__)\n'
            'beyond = importlib.import_module("...routers", __package__)\n',
        )
        # One dot from app.services names app.services.routers. Three leave the tree.
        self.assertEqual(
            self.found(),
            [("gateway/app/services/demo.py", 2, 'import_module("app.routers.mcp")')],
        )

    def test_importlib_with_its_package_written_out_is_resolved_against_it(
        self,
    ) -> None:
        self.write(
            "gateway/app/services/demo.py",
            "import importlib\n"
            'a = importlib.import_module(".mcp", "app.routers")\n'
            'b = importlib.import_module(".mcp", package="app.routers")\n'
            'c = importlib.import_module(".permits", "app.services")\n',
        )
        path = "gateway/app/services/demo.py"
        self.assertEqual(
            self.found(),
            [
                (path, 2, 'import_module("app.routers.mcp")'),
                (path, 3, 'import_module("app.routers.mcp")'),
            ],
        )

    def test_a_module_name_given_by_keyword_is_read(self) -> None:
        self.write(
            "gateway/app/services/demo.py",
            "import importlib\n"
            'a = importlib.import_module(name="app.routers.mcp")\n'
            'b = importlib.import_module(package="app.routers", name=".mcp")\n'
            'c = __import__(name="app.routers.mcp")\n'
            'd = importlib.import_module(name="app.services.permits")\n',
        )
        path = "gateway/app/services/demo.py"
        self.assertEqual(
            self.found(),
            [
                (path, 2, 'import_module("app.routers.mcp")'),
                (path, 3, 'import_module("app.routers.mcp")'),
                (path, 4, '__import__("app.routers.mcp")'),
            ],
        )

    def test_a_relative_dunder_import_is_resolved_from_its_level(self) -> None:
        self.write(
            "gateway/app/services/demo.py",
            'a = __import__("routers.mcp", globals(), locals(), [], 2)\n'
            'b = __import__("routers.mcp", globals(), level=2)\n'
            'c = __import__("routers.mcp", globals(), locals(), [], 1)\n'
            'd = __import__("routers.mcp")\n',
        )
        path = "gateway/app/services/demo.py"
        # Level 1 names app.services.routers. With no level the name is absolute.
        self.assertEqual(
            self.found(),
            [
                (path, 1, '__import__("app.routers.mcp")'),
                (path, 2, '__import__("app.routers.mcp")'),
            ],
        )

    def test_a_router_named_in_a_fromlist_is_reported(self) -> None:
        self.write(
            "gateway/app/services/demo.py",
            'a = __import__("app", fromlist=["routers"])\n'
            'b = __import__("app", globals(), locals(), ("core", "routers"))\n'
            'c = __import__("", globals(), locals(), ["routers"], 2)\n'
            'd = __import__("app", fromlist=["core"])\n'
            'e = __import__("app.routers", fromlist=["mcp"])\n',
        )
        path = "gateway/app/services/demo.py"
        self.assertEqual(
            self.found(),
            [
                (path, 1, '__import__("app.routers")'),
                (path, 2, '__import__("app.routers")'),
                (path, 3, '__import__("app.routers")'),
                (path, 5, '__import__("app.routers")'),
            ],
        )

    def test_an_import_call_is_known_by_its_binding_not_its_name(self) -> None:
        self.write(
            "gateway/app/services/demo.py",
            "import importlib as il\n"
            "from importlib import import_module as load\n"
            "class Registry:\n"
            "    def import_module(self, name):\n"
            "        return name\n"
            'a = load("app.routers")\n'
            'b = il.import_module("app.routers.mcp")\n'
            'c = Registry().import_module("app.routers")\n'
            'd = registry.import_module("app.routers")\n',
        )
        path = "gateway/app/services/demo.py"
        # A method that shares the name imports nothing.
        self.assertEqual(
            self.found(),
            [
                (path, 6, 'import_module("app.routers")'),
                (path, 7, 'import_module("app.routers.mcp")'),
            ],
        )

    def test_a_name_that_several_imports_bind_is_read_each_way(self) -> None:
        # Which import a call means depends on the order the file runs in and on
        # scope. The scanner reads neither, so it tries every meaning.
        sources = {
            "module_rebound.py": (
                "import importlib as loader\n"
                'loader.import_module("app.routers")\n'
                "import builtins as loader\n"
            ),
            "function_rebound.py": (
                "from importlib import import_module as load\n"
                'load("..routers", __package__)\n'
                "from builtins import __import__ as load\n"
            ),
            "two_scopes.py": (
                "def a():\n"
                '    import importlib as m; return m.import_module("app.routers")\n'
                "def b():\n"
                '    import builtins as m; return m.__import__("app.core")\n'
            ),
        }
        for name, source in sources.items():
            self.write(f"gateway/app/services/{name}", source)
        self.assertEqual(
            self.found(),
            [
                (f"gateway/app/services/{name}", 2, 'import_module("app.routers")')
                for name in sorted(sources)
            ],
        )

    def test_a_name_the_file_also_binds_some_other_way_is_not_followed(self) -> None:
        load = "from importlib import import_module as load\n"
        call = 'load("app.routers")\n'
        relative = "import importlib\nimportlib.import_module("
        sources = {
            "parameter_takes_builtin": (
                'def run(__import__):\n    return __import__("app.routers")\n'
            ),
            "parameter": f"{load}def run(load):\n    return {call}",
            "function": f"{load}def load(name):\n    return name\n{call}",
            "class": f"{load}class load:\n    pass\n{call}",
            "assignment": f"{load}load = str\n{call}",
            "loop": f"{load}for load in (str,):\n    {call}",
            "handler": f"{load}try:\n    pass\nexcept OSError as load:\n    {call}",
            "pattern": f"{load}match [str]:\n    case [load]:\n        {call}",
            "other_import": f"{load}from json import loads as load\n{call}",
            "other_module": (
                "import importlib as m\nimport json as m\n"
                'm.import_module("app.routers")\n'
            ),
            "package": f'{relative}"..routers", __package__)\n__package__ = "x.y"\n',
            "dunder_name": f'{relative}"...routers", __name__)\n__name__ = "x.y.z"\n',
            "globals_function": (
                "def globals():\n    return {}\n"
                '__import__("routers", globals(), level=2)\n'
            ),
        }
        for name, source in sources.items():
            compile(source, name, "exec")
            self.write(f"gateway/app/services/{name}.py", source)
        self.assertEqual(self.found(), [])

    def test_the_same_import_written_twice_is_one_meaning(self) -> None:
        self.write(
            "gateway/app/services/demo.py",
            "def a():\n    import importlib\n"
            '    return importlib.import_module("app.routers")\n'
            "def b():\n    import importlib\n"
            '    return importlib.import_module("app.routers.mcp")\n',
        )
        path = "gateway/app/services/demo.py"
        self.assertEqual(
            self.found(),
            [
                (path, 3, 'import_module("app.routers")'),
                (path, 6, 'import_module("app.routers.mcp")'),
            ],
        )

    def test_a_fromlist_written_as_a_set_is_read(self) -> None:
        self.write(
            "gateway/app/services/demo.py",
            '__import__("app", fromlist={"core", "routers"})\n',
        )
        self.assertEqual(
            self.found(),
            [("gateway/app/services/demo.py", 1, '__import__("app.routers")')],
        )

    def test_the_builtin_import_is_known_through_its_modules_too(self) -> None:
        self.write(
            "gateway/app/services/demo.py",
            "import builtins\n"
            "import importlib.util\n"
            "from builtins import __import__ as load\n"
            'a = builtins.__import__("app.routers")\n'
            'b = importlib.__import__("app.routers.mcp")\n'
            'c = load("app.routers")\n'
            'd = loader.__import__("app.routers")\n',
        )
        path = "gateway/app/services/demo.py"
        self.assertEqual(
            self.found(),
            [
                (path, 4, '__import__("app.routers")'),
                (path, 5, '__import__("app.routers.mcp")'),
                (path, 6, '__import__("app.routers")'),
            ],
        )

    def test_an_absolute_name_is_reported_whatever_it_is_anchored_to(self) -> None:
        self.write(
            "gateway/app/services/demo.py",
            "import importlib\n"
            'a = importlib.import_module("app.routers", some.package)\n'
            'b = __import__("app.routers", namespace)\n'
            'c = __import__("app", namespace, None, ["routers"])\n',
        )
        path = "gateway/app/services/demo.py"
        # Only a name with leading dots, or a level, counts from its anchor.
        self.assertEqual(
            self.found(),
            [
                (path, 2, 'import_module("app.routers")'),
                (path, 3, '__import__("app.routers")'),
                (path, 4, '__import__("app.routers")'),
            ],
        )

    def test_importlib_counts_dots_from_the_package_it_is_given(self) -> None:
        self.write(
            "gateway/app/services/demo.py",
            "import importlib\n"
            'a = importlib.import_module("...routers", __name__)\n'
            'b = importlib.import_module("..routers", __name__)\n'
            'c = importlib.import_module("..routers", some.package)\n'
            'd = importlib.import_module("..routers")\n',
        )
        self.write(
            "gateway/app/trust/__init__.py",
            'import importlib\ne = importlib.import_module("..routers", __name__)\n',
        )
        # __name__ is app.services.demo, one part longer than __package__. In an
        # __init__ file the two are the same. A package that cannot be read, or that
        # is missing, is left alone: Python refuses the second and the first is a guess.
        self.assertEqual(
            self.found(),
            [
                ("gateway/app/services/demo.py", 2, 'import_module("app.routers")'),
                ("gateway/app/trust/__init__.py", 2, 'import_module("app.routers")'),
            ],
        )

    def test_a_relative_dunder_import_counts_from_the_globals_it_is_given(
        self,
    ) -> None:
        self.write(
            "gateway/app/services/demo.py",
            'a = __import__("routers", {"__package__": "app"}, fromlist=["*"], level=1)\n'
            'b = __import__("routers", {"__package__": "app.services"}, level=1)\n'
            'c = __import__("routers", namespace, fromlist=["*"], level=2)\n'
            'd = __import__("routers", level=2)\n'
            'e = __import__("routers", {"__package__": "app", **other}, level=1)\n'
            'f = __import__("routers", {**other, "__package__": "app"}, level=1)\n',
        )
        path = "gateway/app/services/demo.py"
        # What is spread in after `__package__` may replace it, so `e` cannot be read.
        self.assertEqual(
            self.found(),
            [
                (path, 1, '__import__("app.routers")'),
                (path, 6, '__import__("app.routers")'),
            ],
        )

    def test_tests_kept_beside_the_code_may_import_routers(self) -> None:
        self.write(
            "gateway/app/services/tests/test_router.py", "from app import routers\n"
        )
        self.write("gateway/app/services/test_mcp.py", "from app.routers import mcp\n")
        self.write("gateway/app/services/conftest.py", "from app.routers import mcp\n")
        # "test_" inside a longer name does not make a module a test.
        self.write(
            "gateway/app/services/latest_prices.py", "from app.routers import mcp\n"
        )
        self.assertEqual(
            self.found(),
            [
                (
                    "gateway/app/services/latest_prices.py",
                    1,
                    "from app.routers import ...",
                )
            ],
        )

    def test_routers_and_the_entry_point_may_import_routers(self) -> None:
        self.write(
            "gateway/app/routers/mcp.py",
            "from .mcp_standard import ttl\nfrom app.routers import health\n",
        )
        self.write(
            "gateway/app/main.py",
            "from app.routers import mcp\nfrom .routers import health\n",
        )
        self.assertEqual(self.found(), [])

    def test_a_path_that_only_starts_like_the_entry_point_is_checked(self) -> None:
        paths = [
            "gateway/app/main.py/helpers.py",
            "gateway/app/main.py_helpers.py",
            "gateway/app/main_helpers.py",
            "gateway/app/routers_helpers.py",
            "gateway/app/services/main.py",
        ]
        for path in paths:
            self.write(path, "from app import routers\n")
        self.assertEqual(
            self.found(), [(path, 1, "from app import routers") for path in paths]
        )

    def test_leaves_other_imports_and_other_trees_alone(self) -> None:
        self.write(
            "gateway/app/services/demo.py",
            "import app.routerset\n"
            "from app.core import routers\n"
            "from .routers import local\n"
            "from app.services import permits\n"
            'name = "from app.routers import mcp"\n',
        )
        self.write("gateway/tests/test_mcp.py", "from app.routers import mcp\n")
        self.write("sdk/python/src/amw/client.py", "from app.routers import mcp\n")
        self.write("gateway/app/routers.md", "from app.routers import mcp\n")
        self.assertEqual(self.found(), [])

    def test_a_file_python_cannot_parse_is_skipped(self) -> None:
        self.write("gateway/app/services/broken.py", "from app.routers import (\n")
        self.assertEqual(self.found(), [])

    def test_a_new_router_import_fails_and_says_how_to_fix_the_cause(self) -> None:
        self.write("gateway/app/services/demo.py", "from ..routers.mcp import run\n")
        code, output = self.run_main("--rule", "AMW006")
        self.assertEqual(code, 1)
        self.assertIn("gateway/app/services/demo.py:1:1: AMW006", output)
        self.assertIn(checks.RULES["AMW006"].fix, output)

    def test_a_router_import_in_the_baseline_is_not_reported_again(self) -> None:
        self.write("gateway/app/services/demo.py", "from ..routers.mcp import run\n")
        self.assertEqual(self.run_main("--update-baseline")[0], 0)
        self.assertEqual(self.run_main("--rule", "AMW006")[0], 0)
        self.write(
            "gateway/app/services/demo.py",
            "from ..routers.mcp import run\nfrom ..routers.health import ping\n",
        )
        code, output = self.run_main("--rule", "AMW006")
        self.assertEqual(code, 1)
        self.assertIn("2 here, 1 in the baseline: 1 over", output)


class RouterImportsAgainstPythonTests(unittest.TestCase):
    """Run small programs in Python, and ask the AMW006 scanner about the same text.

    A report is wrong when Python imports no router, and a silence is wrong when it
    does. The README names what is missed, so a miss must be one of those.
    """

    RUNNER = """
import json, sys
sys.path.insert(0, sys.argv[1])
results = []
for program in json.load(sys.stdin):
    for name in [n for n in sys.modules if n.split(".")[0] == "app"]:
        del sys.modules[name]
    import app.services
    here = {"__name__": "app.services.demo", "__package__": "app.services"}
    error = ""
    try:
        exec(compile(program, "demo", "exec"), here)
    except Exception as raised:
        error = type(raised).__name__
    results.append(["app.routers" in sys.modules, error])
json.dump(results, sys.stdout)
"""
    LOAD = "from importlib import import_module as load\n"
    CALL = 'load("app.routers")\n'

    def compare(self, programs: list[str]) -> list[tuple[str, bool, bool, str]]:
        """Each program, whether it is reported, whether it imports, and its error."""
        with TemporaryDirectory() as folder:
            for module in ("", "core", "routers", "services"):
                package = Path(folder, "app", module)
                package.mkdir(exist_ok=True)
                (package / "__init__.py").touch()
            done = subprocess.run(
                [sys.executable, "-B", "-W", "ignore", "-c", self.RUNNER, folder],
                input=json.dumps(programs),
                capture_output=True,
                text=True,
                check=True,
            )
        path = "gateway/app/services/demo.py"
        return [
            (text, bool(list(checks.imported_router_modules(text, path))), *result)
            for text, result in zip(programs, json.loads(done.stdout), strict=True)
        ]

    def test_a_name_bound_or_deleted_in_any_other_way_is_not_followed(self) -> None:
        others = [
            "load = str",
            "load: object = str",
            "load, _ = str, 1",
            "*load, _ = [1, 2]",
            "for load in (str,): pass",
            "import contextlib\nwith contextlib.nullcontext(str) as load: pass",
            "(load := str)",
            "[load for load in (str,)]",
            "def load(name): pass",
            "async def load(name): pass",
            "class load:\n    def __init__(self, name): pass",
            "def other(load): pass",
            "def other(*load): pass",
            "def other(**load): pass",
            "lambda load: load",
            "class Other:\n    def load(self): pass",
            "import json as load",
            "from json import loads as load",
            "try:\n    raise OSError\nexcept OSError as load: pass",
            "match str:\n    case load: pass",
            "match [1]:\n    case [*load]: pass",
            "match {}:\n    case {**load}: pass",
            "del load",
            "def other():\n    load: object",
        ]
        if sys.version_info >= (3, 12):
            others += ["type load = int", "def other[load](): pass"]
        programs = [
            program
            for other in others
            for program in (
                f"{self.LOAD}{other}\n{self.CALL}",
                f"{self.LOAD}{self.CALL}{other}\n",
            )
        ]
        reported = [text for text, found, *_ in self.compare(programs) if found]
        self.assertEqual(reported, [])

    def test_naming_a_function_without_binding_it_changes_nothing(self) -> None:
        mentions = [
            "load",
            "load: object",
            "if True:\n    load: object",
            "class Other:\n    load: object",
            "def other():\n    global load",
            "dict(load=1)",
            "class Other: pass\nOther.load = 1",
        ]
        programs = [f"{self.LOAD}{mention}\n{self.CALL}" for mention in mentions]
        programs.append('__import__: object\n__import__("app.routers")\n')
        for text, found, imports, error in self.compare(programs):
            with self.subTest(text):
                self.assertEqual((found, imports, error), (True, True, ""))

    def test_an_annotation_in_a_function_hides_the_import_from_it(self) -> None:
        program = f"{self.LOAD}def run():\n    load: object\n    {self.CALL}run()\n"
        [(_, found, imports, error)] = self.compare([program])
        self.assertEqual((found, imports, error), (False, False, "UnboundLocalError"))

    def test_a_call_is_reported_only_when_its_arguments_import_a_router(self) -> None:
        before = (
            "import importlib\n"
            f"{self.LOAD}"
            "zero, one, two, key = 0, 1, 2, '__package__'\n"
            "package, names = 'app.services', ['routers']\n"
        )
        agreed = """
            load("app.routers")
            load("app.routers", None)
            load("app.routers", package)
            load(name="app.routers")
            load("app" ".routers")
            load(b"app.routers")
            load("..routers")
            load("..routers", None)
            load("..routers", "")
            load("..routers", "app.services")
            load(package="app.services", name="..routers")
            load("..routers", __package__)
            load("..routers", __name__)
            load("...routers", __name__)
            load(".", "app.routers")
            load("app.routers", level=0)
            load("app.routers", None, None)
            load("app.routers", name="app.routers")
            load(*["app.core"], "app.routers")
            load(*["..core"], "app.routers")
            __import__("app")
            __import__("app.routers")
            __import__("app.routers", package=None)
            __import__("app.routers", level=0)
            __import__("app.routers", level=False)
            __import__("app.routers", level=1)
            __import__("app.routers", level=-1)
            __import__("app.routers", level=None)
            __import__("app.routers", level=0.0)
            __import__("app.routers", level="0")
            __import__("app.routers", level=one)
            __import__("app.routers", level=0 + 1)
            __import__("app.routers", globals(), None, (), one)
            __import__("app.routers", globals(), None, (), -1)
            __import__("app.routers", **{"level": 1})
            __import__("app.routers", fromlist=names)
            __import__("app", fromlist=["routers"])
            __import__("app", fromlist=("core", "routers"))
            __import__("app", fromlist={"routers"})
            __import__("app", fromlist=["routers.mcp"])
            __import__("app", fromlist=["core"])
            __import__("app", fromlist="routers")
            __import__("app", fromlist=["*"])
            __import__("app", fromlist=[object(), "routers"])
            __import__("app", fromlist=[1, "routers"])
            __import__("app", fromlist=["routers"], level=one)
            __import__("app", fromlist=["routers"], level=-1)
            __import__("app", fromlist=["routers"], **{"level": 1})
            __import__("app", *[None], ["routers"])
            __import__("routers", globals(), level=2)
            __import__("routers", globals(), None, None, 2)
            __import__("routers", globals(), level=1)
            __import__("routers", globals(), level=-2)
            __import__("routers", globals(), level=3)
            __import__("routers", level=2)
            __import__("", globals(), None, ["routers"], 2)
            __import__("routers", {"__package__": "app.services"}, level=2)
            __import__("routers", {key: "x.y", "__package__": "app.services"}, level=2)
            __import__("routers", {"__package__": "app.services", key: "x.y"}, level=2)
            __import__("routers", {"__package__": "app.services", **{key: "x"}}, level=2)
            importlib.import_module("app.routers")
            importlib.__import__("app", None, None, ["routers"])
        """
        # Every one imports a router and is not reported, for the reason beside it.
        missed = {
            "load(*['app.routers'])": "unpacked arguments",
            "load('app.routers', **{})": "unpacked arguments",
            "__import__('app', **{'fromlist': ['routers']})": "unpacked arguments",
            "__import__('app', *[None, None], ['routers'])": "unpacked arguments",
            "load('..routers', package)": "a computed package",
            "__import__('app.routers', level=zero)": "a computed level",
            "__import__('routers', globals(), level=two)": "a computed level",
            "__import__('app', fromlist=names)": "a computed fromlist",
            "__import__('app', fromlist=[names[0]])": "a computed fromlist",
            "__import__('app', fromlist=['routers', names[0]])": "a computed fromlist",
            "__import__('app', fromlist={'routers': 1})": "a computed fromlist",
            "__import__('routers', locals(), level=2)": "a computed package",
            "__import__('routers', {'__name__': __name__}, level=2)": "only __name__",
        }
        calls = [line.strip() for line in agreed.strip().splitlines()]
        compared = self.compare([f"{before}{call}\n" for call in [*calls, *missed]])
        wrong = [
            (text.removeprefix(before).strip(), found)
            for text, found, imports, _ in compared
            if found != imports
        ]
        self.assertEqual(wrong, [(call, False) for call in missed])

    def test_names_that_only_imports_bind_miss_nothing_in_any_order(self) -> None:
        functions = [
            "from importlib import import_module as load",
            "from importlib import __import__ as load",
            "from builtins import __import__ as load",
        ]
        modules = ["import importlib as load", "import builtins as load"]
        arguments = [
            '("app.routers")',
            '("..routers", __package__)',
            '("app", fromlist=["routers"])',
            '("routers", globals(), level=2)',
            '("app.core")',
        ]
        programs = []
        for statements, names in (
            (functions, ["load"]),
            (modules, ["load.import_module", "load.__import__"]),
        ):
            for first, second in itertools.product(statements, repeat=2):
                for name, given in itertools.product(names, arguments):
                    call = f"{name}{given}"
                    programs += [
                        f"{first}\n{second}\n{call}\n",
                        f"{first}\n{call}\n{second}\n",
                        f"{call}\n{first}\n",
                        f"{first}\ndef other():\n    {second}\n{call}\n",
                        f"def other():\n    {first}\n{call}\n",
                    ]
        for text, found, imports, error in self.compare(programs):
            with self.subTest(text):
                if imports:
                    self.assertTrue(found)
                elif found:
                    # The name has another of its meanings there, or none yet.
                    self.assertNotEqual(error, "")


class SuppressionCommentTests(TreeCase):
    def test_flags_comments_that_silence_a_checker(self) -> None:
        self.write(
            "gateway/app/a.py",
            "import x  # type: ignore[import-not-found]\n"
            "y = 1  # noqa: E501\n"
            "z = 2  # pragma: no cover\n",
        )
        self.write("site/a.js", "// eslint-disable-next-line no-undef\nfoo();\n")
        self.write("sdk/typescript/src/a.ts", "// @ts-ignore\nconst a = b;\n")
        found = [(f.path, f.line, f.detail) for f in self.scan("AMW003")]
        self.assertEqual(
            found,
            [
                ("gateway/app/a.py", 1, "silences a checker"),
                ("gateway/app/a.py", 2, "silences a checker"),
                ("gateway/app/a.py", 3, "silences a checker"),
                ("sdk/typescript/src/a.ts", 1, "silences a checker"),
                ("site/a.js", 1, "silences a checker"),
            ],
        )

    def test_flags_comments_that_defer_work(self) -> None:
        self.write(
            "gateway/app/b.py",
            "# TODO: handle the retry\nvalue = 1  # temporary workaround\n",
        )
        self.write(".github/workflows/x.yml", "steps: []  # skip for now\n")
        found = [(f.path, f.line, f.detail) for f in self.scan("AMW003")]
        self.assertEqual(
            found,
            [
                (".github/workflows/x.yml", 1, "excuses a workaround or defers work"),
                ("gateway/app/b.py", 1, "excuses a workaround or defers work"),
                ("gateway/app/b.py", 2, "excuses a workaround or defers work"),
            ],
        )

    def test_strings_urls_and_plain_comments_pass(self) -> None:
        self.write(
            "gateway/app/c.py",
            'HELP = "write TODO items in the tracker, never # noqa"\n'
            "# Explains why the permit is checked before the debit.\n",
        )
        self.write(
            "site/c.js",
            'const url = "https://example.com/todo";\n// Renders the receipt.\n',
        )
        self.assertEqual(self.scan("AMW003"), [])


class BaselineTests(TreeCase):
    def test_a_file_fails_only_above_its_baseline(self) -> None:
        self.write("docs/old.md", f"a {EM} b {EM} c\n")
        self.write("docs/new.md", f"a {EM} b\n")
        findings = self.scan("AMW001")
        over = checks.over_baseline(findings, {"docs/old.md": 2})
        self.assertEqual({f.path for f in over}, {"docs/new.md"})
        over = checks.over_baseline(findings, {"docs/old.md": 1})
        self.assertEqual(
            [(f.path, f.line, f.count) for f in over],
            [("docs/new.md", 1, 1), ("docs/old.md", 0, 1)],
        )

    def test_a_file_over_its_baseline_reports_how_far_over_it_is(self) -> None:
        self.write("docs/old.md", f"a {EM} b {EM} c {EM} d {EM} e\n")
        over = checks.over_baseline(self.scan("AMW001"), {"docs/old.md": 2})
        self.assertEqual(
            [(f.path, f.line, f.col, f.count) for f in over], [("docs/old.md", 0, 0, 2)]
        )
        self.assertEqual(over[0].detail, "4 here, 2 in the baseline: 2 over")
        self.assertEqual(
            checks.over_baseline(self.scan("AMW001"), {"docs/old.md": 4}), []
        )

    def test_the_command_the_report_names_shows_what_the_branch_added(self) -> None:
        self.write("docs/old.md", f"a {EM} b\nc {EM} d\n")
        self.commit("first")
        self.git("checkout", "-q", "-b", "work")
        self.write("docs/old.md", f"a {EM} b\nc {EM} d\nmine {EM} here\n")
        self.commit("add a line")
        # The base moves on and fixes a line the branch never touched.
        self.git("checkout", "-q", "main")
        self.write("docs/old.md", f"a b\nc {EM} d\n")
        self.commit("fix a line on main")
        self.git("checkout", "-q", "work")
        self.write(
            "docs/old.md", f"a {EM} b\nc {EM} d\nmine {EM} here\nand {EM} this\n"
        )

        command = checks.BRANCH_DIFF.replace("<base>", "main")
        shown = self.git(*shlex.split(command.replace("<file>", "docs/old.md"))[1:])
        changed = [
            line
            for line in shown.splitlines()
            if line[:1] in "+-" and line[:3] not in ("+++", "---")
        ]
        # The branch's own lines, committed or not, and nothing the base did.
        self.assertEqual(changed, [f"+mine {EM} here", f"+and {EM} this"])

    def test_main_counts_how_far_a_file_is_over_its_baseline(self) -> None:
        self.write("docs/old.md", f"a {EM} b {EM} c\n")
        self.commit("first")
        self.run_main("--update-baseline")
        self.write("docs/old.md", f"a {EM} b {EM} c\nmore {EM} text {EM} here\n")
        self.write("docs/new.md", f"fresh {EM} text\n")
        code, output = self.run_main("--rule", "AMW001")
        self.assertEqual(code, 1)
        self.assertIn(
            "docs/old.md: AMW001 Em dash or en dash in user facing copy. "
            "(4 here, 2 in the baseline: 2 over)",
            output,
        )
        self.assertNotIn("docs/old.md:1:", output)
        self.assertIn("docs/new.md:1:7: AMW001", output)
        # One counted file with two over, and one new file with one: three in all.
        self.assertIn("AMW001 dash-in-copy: 3 to fix.", output)
        self.assertIn("Correction checks found 3 problem(s).", output)
        # The count says how far the file is over. It does not say who added what.
        self.assertIn("  Where: a file with a baseline is counted as a whole", output)
        self.assertIn("run: git diff --merge-base <base> -- <file> (", output)
        self.assertIn(
            "renamed: git diff --merge-base -M <base> -- <old path> <file>)", output
        )
        self.assertNotIn("your change", output)

        _, annotated = self.run_main("--rule", "AMW001", "--github")
        self.assertIn(
            "::warning file=docs/old.md,title=AMW001 dash-in-copy::"
            "Em dash or en dash in user facing copy. "
            "(4 here, 2 in the baseline: 2 over) ",
            annotated,
        )

    def test_baseline_is_written_then_only_goes_down(self) -> None:
        self.write("docs/old.md", f"a {EM} b {EM} c\n")
        self.commit("first")
        code, _ = self.run_main("--update-baseline")
        self.assertEqual(code, 0)
        stored = json.loads((self.root / checks.BASELINE_PATH).read_text())
        self.assertEqual(stored["rules"]["AMW001"], {"docs/old.md": 2})
        self.assertEqual(stored["totals"]["AMW001"], 2)
        self.assertEqual(sorted(stored), ["rules", "totals"])

        self.write("docs/old.md", f"a {EM} b {EM} c {EM} d\n")
        code, output = self.run_main("--update-baseline")
        self.assertEqual(code, 1)
        self.assertIn("AMW001 docs/old.md: 2 -> 3", output)
        stored = json.loads((self.root / checks.BASELINE_PATH).read_text())
        self.assertEqual(stored["rules"]["AMW001"], {"docs/old.md": 2})

        self.write("docs/old.md", f"a {EM} b, c\n")
        code, _ = self.run_main("--update-baseline")
        self.assertEqual(code, 0)
        stored = json.loads((self.root / checks.BASELINE_PATH).read_text())
        self.assertEqual(stored["rules"]["AMW001"], {"docs/old.md": 1})

    def test_main_fails_on_a_new_occurrence_and_says_how_to_fix_it(self) -> None:
        self.write("docs/old.md", f"a {EM} b\n")
        self.commit("first")
        self.run_main("--update-baseline")
        code, output = self.run_main("--rule", "AMW001")
        self.assertEqual((code, output.strip()), (0, "Correction checks passed."))

        self.write("docs/new.md", f"fresh {EM} text\n")
        code, output = self.run_main("--rule", "AMW001")
        self.assertEqual(code, 1)
        self.assertIn("docs/new.md:1:7: AMW001", output)
        self.assertNotIn("docs/old.md", output)
        self.assertNotIn("  Where:", output)
        self.assertIn(checks.RULES["AMW001"].fix, output)

        code, _ = self.run_main("--rule", "AMW001", "--advisory")
        self.assertEqual(code, 0)


class RevisionTests(TreeCase):
    def test_the_rules_can_read_one_commit_instead_of_the_checkout(self) -> None:
        self.write("docs/page.md", f"a {EM} b\n")
        self.write("sdk/client.py", "from app.core import settings\n")
        first = self.commit("first")
        self.write("docs/page.md", f"a {EM} b {EM} c\n")
        second = self.commit("second")
        self.write("docs/page.md", f"a {EM} b {EM} c {EM} d\n")
        self.write("docs/untracked.md", f"new {EM} text\n")

        def count(rev: str, rule_id: str = "AMW001") -> int:
            return len(checks.run_tree_rules_at(self.root, rev, [rule_id])[rule_id])

        self.assertEqual(len(self.scan("AMW001")), 4)
        self.assertEqual((count(first), count(second), count("HEAD")), (1, 2, 2))
        self.assertEqual(count(first, "AMW002"), 1)
        self.assertEqual(
            [
                f.path
                for f in checks.run_tree_rules_at(self.root, first, ["AMW001"])[
                    "AMW001"
                ]
            ],
            ["docs/page.md"],
        )
        # Reading a commit leaves the checkout and its index as they were.
        self.assertEqual(
            self.git("status", "--porcelain", "--untracked-files=all").splitlines(),
            [" M docs/page.md", "?? docs/untracked.md"],
        )

    def test_a_revision_that_does_not_exist_is_an_error(self) -> None:
        self.commit("first")
        with self.assertRaises(subprocess.CalledProcessError):
            checks.run_tree_rules_at(self.root, "no-such-branch", ["AMW001"])

    def test_a_commit_is_read_with_its_own_files_not_the_ones_at_head(self) -> None:
        self.write("docs/gone.md", f"a {EM} b\n")
        first = self.commit("first")
        self.git("rm", "-q", "docs/gone.md")
        self.write("docs/later.md", f"c {EM} d\n")
        second = self.commit("second")

        def paths(rev: str) -> list[str]:
            found = checks.run_tree_rules_at(self.root, rev, ["AMW001"])["AMW001"]
            return [finding.path for finding in found]

        self.assertEqual(paths(first), ["docs/gone.md"])
        self.assertEqual(paths(second), ["docs/later.md"])


class TrackedFileTests(TreeCase):
    def test_a_file_in_a_merge_conflict_is_listed_once(self) -> None:
        self.write("page.md", "one\n")
        self.commit("first")
        self.git("checkout", "-q", "-b", "other")
        self.write("page.md", "two\n")
        self.commit("second")
        self.git("checkout", "-q", "main")
        self.write("page.md", "three\n")
        self.commit("third")
        with self.assertRaises(subprocess.CalledProcessError):
            self.git("merge", "-q", "other")
        self.assertEqual(checks.tracked_files(self.root), ["page.md"])


class RenameTests(TreeCase):
    PAGE = "# Page\n\nfirst line of text\nsecond line of text\nlast line of text\n"

    def setUp(self) -> None:
        super().setUp()
        self.write("docs/old.md", self.PAGE + f"a {EM} b {EM} c\n")
        self.commit("first")
        self.run_main("--update-baseline")
        self.commit("record the baseline")
        self.git("mv", "docs/old.md", "docs/moved.md")
        self.commit("rename the page")

    def test_a_renamed_file_keeps_its_baseline(self) -> None:
        self.assertEqual(
            checks.renames_since_baseline(self.root), {"docs/moved.md": "docs/old.md"}
        )
        code, output = self.run_main("--rule", "AMW001")
        self.assertEqual((code, output.strip()), (0, "Correction checks passed."))

    def test_staged_forwarder_keeps_the_commit_rename(self) -> None:
        self.write("docs/old.md", "See [the moved page](moved.md).\n")
        self.git("add", "docs/old.md")
        code, output = self.run_main("--rule", "AMW001")
        self.assertEqual(code, 0, output)
        self.git("mv", "docs/moved.md", "docs/new.md")
        code, output = self.run_main("--update-baseline")
        self.assertEqual(code, 0, output)
        self.assertEqual(
            checks.load_baseline(self.root)["rules"]["AMW001"], {"docs/new.md": 2}
        )

    def test_a_recreated_file_does_not_share_the_moved_baseline(self) -> None:
        self.write("docs/old.md", self.PAGE + f"a {EM} b {EM} c\n")
        code, output = self.run_main("--rule", "AMW001")
        self.assertEqual(code, 1, output)
        self.assertIn("docs/old.md", output)
        self.assertNotIn("docs/moved.md", output)
        code, _ = self.run_main("--update-baseline")
        self.assertEqual(code, 1)

    def test_a_renamed_file_still_fails_above_its_baseline(self) -> None:
        self.write("docs/moved.md", self.PAGE + f"a {EM} b {EM} c\nmore {EM} text\n")
        code, output = self.run_main("--rule", "AMW001")
        self.assertEqual(code, 1)
        self.assertIn("docs/moved.md", output)
        self.assertIn("AMW001 dash-in-copy: 1 to fix.", output)

    def test_the_command_the_report_names_for_a_renamed_file_shows_what_was_added(
        self,
    ) -> None:
        base = self.git("rev-parse", "HEAD~1").strip()
        self.write("docs/moved.md", self.PAGE + f"a {EM} b {EM} c\nmore {EM} text\n")
        _, output = self.run_main("--rule", "AMW001")
        self.assertIn(checks.BRANCH_DIFF, output)
        self.assertIn(checks.RENAMED_DIFF, output)

        def added(command: str) -> list[str]:
            for name, value in (
                ("<base>", base),
                ("<old path>", "docs/old.md"),
                ("<file>", "docs/moved.md"),
            ):
                command = command.replace(name, value)
            shown = self.git(*shlex.split(command)[1:])
            return [
                line[1:]
                for line in shown.splitlines()
                if line.startswith("+") and not line.startswith("+++")
            ]

        self.assertEqual(added(checks.RENAMED_DIFF), [f"more {EM} text"])
        # Asked for the new path only, git shows the whole file as added.
        self.assertEqual(len(added(checks.BRANCH_DIFF)), 7)

    def test_the_baseline_can_be_rewritten_after_a_rename(self) -> None:
        code, _ = self.run_main("--update-baseline")
        self.assertEqual(code, 0)
        stored = json.loads((self.root / checks.BASELINE_PATH).read_text())
        self.assertEqual(stored["rules"]["AMW001"], {"docs/moved.md": 2})

    def test_a_new_file_does_not_borrow_another_file_baseline(self) -> None:
        self.write("docs/other.md", f"fresh {EM} text\n")
        code, output = self.run_main("--rule", "AMW001")
        self.assertEqual(code, 1)
        self.assertIn("docs/other.md", output)
        self.assertNotIn("docs/moved.md", output)

    def test_a_folder_that_is_not_a_repository_has_no_renames(self) -> None:
        with TemporaryDirectory() as temp:
            self.assertEqual(checks.renames_since_baseline(Path(temp)), {})


class CommitSignOffTests(TreeCase):
    def test_flags_only_commits_without_the_trailer(self) -> None:
        self.commit("base")
        base = self.git("rev-parse", "HEAD").strip()
        self.write("a.txt", "a\n")
        unsigned = self.commit("add a")
        self.write("b.txt", "b\n")
        self.commit("add b\n\nSigned-off-by: Test <test@example.com>")
        commits = checks.commits_in_range(self.root, base)
        self.assertEqual(len(commits), 2)
        found = checks.scan_commit_sign_off(commits)
        self.assertEqual(
            [(f.path, f.detail) for f in found], [(unsigned[:12], "add a")]
        )

    def test_a_control_byte_in_a_message_does_not_split_the_commit(self) -> None:
        self.commit("base")
        base = self.git("rev-parse", "HEAD").strip()
        self.write("a.txt", "a\n")
        odd = self.commit(
            "add a \x1e with \x1f bytes\n\nSigned-off-by: Test <test@example.com>"
        )
        self.write("b.txt", "b\n")
        plain = self.commit("add b \x1e and nothing else")
        commits = checks.commits_in_range(self.root, base)
        self.assertEqual(
            [(c.sha, c.signed_off) for c in commits], [(plain, False), (odd, True)]
        )
        self.assertEqual(
            commits[1].message,
            "add a \x1e with \x1f bytes\n\nSigned-off-by: Test <test@example.com>",
        )
        # The finding names the first line, whatever bytes that line holds.
        found = checks.scan_commit_sign_off(commits)
        self.assertEqual(
            [(f.path, f.detail) for f in found],
            [(plain[:12], "add b \x1e and nothing else")],
        )

    def test_evidence_taken_on_a_merge_commit_counts(self) -> None:
        self.commit("base")
        self.git("checkout", "-q", "-b", "work")
        self.write("a.txt", "a\n")
        added = self.commit("add a\n\nSigned-off-by: Test <test@example.com>")
        self.git("checkout", "-q", "main")
        self.write("m.txt", "m\n")
        later = self.commit("later on main")
        self.git("checkout", "-q", "work")
        self.git("merge", "-q", "--no-ff", "-m", "Merge main into work", "main")
        merge = self.git("rev-parse", "HEAD").strip()

        plain = [c.sha for c in checks.commits_in_range(self.root, "main")]
        self.assertEqual(plain, [added])
        every = [c.sha for c in checks.commits_in_range(self.root, "main", merges=True)]
        self.assertEqual(sorted(every), sorted([added, merge]))
        self.assertNotIn(later, every)

        body = self.root.parent / f"{self.root.name}-body.md"
        self.addCleanup(body.unlink)
        body.write_text(
            f"## Validation\n\n<!-- amw-evidence commit={merge} exit=0 tree=clean -->\n"
        )
        code, output = self.run_main(
            "--rule",
            "AMW004",
            "--rule",
            "AMW005",
            "--base",
            "main",
            "--pr-body-file",
            str(body),
        )
        self.assertEqual((code, output.strip()), (0, "Correction checks passed."))

    def test_evidence_on_the_runners_own_merge_does_not_count(self) -> None:
        fork = self.commit("base")
        self.git("checkout", "-q", "-b", "work")
        self.write("a.txt", "a\n")
        head = self.commit("add a\n\nSigned-off-by: Test <test@example.com>")
        self.git("checkout", "-q", "main")
        self.write("m.txt", "m\n")
        base = self.commit("later on main")
        # What a CI runner checks out: the base branch with the pull request merged in.
        self.git("merge", "-q", "--no-ff", "-m", "Merge work into main", "work")
        runner = self.git("rev-parse", "HEAD").strip()

        body = self.root.parent / f"{self.root.name}-body.md"
        self.addCleanup(body.unlink)

        def check(sha: str, since: str) -> tuple[int, str]:
            body.write_text(
                f"## Validation\n\n<!-- amw-evidence commit={sha} exit=0 tree=clean -->\n"
            )
            return self.run_main(
                "--rule",
                "AMW004",
                "--rule",
                "AMW005",
                "--base",
                since,
                "--head",
                head,
                "--pr-body-file",
                str(body),
            )

        code, output = check(runner, base)
        self.assertEqual(code, 1)
        self.assertIn("evidence names no commit of this pull request", output)
        # Measured from the fork point as well: the unsigned commit that reached main
        # later is not one of this pull request's commits.
        for since in (base, fork):
            code, output = check(head, since)
            self.assertEqual((code, output.strip()), (0, "Correction checks passed."))

    def test_a_trailer_without_an_address_does_not_count(self) -> None:
        self.commit("base")
        base = self.git("rev-parse", "HEAD").strip()
        self.write("a.txt", "a\n")
        nameless = self.commit("add a\n\nSigned-off-by: Test")
        found = checks.scan_commit_sign_off(checks.commits_in_range(self.root, base))
        self.assertEqual([f.path for f in found], [nameless[:12]])
        self.assertFalse(checks.signed_off("Test"))
        self.assertFalse(checks.signed_off(""))
        self.assertTrue(checks.signed_off("Test <test@example.com>"))
        self.assertTrue(
            checks.signed_off("Test" + checks.TRAILER_GAP + "Other <other@example.com>")
        )

    def test_a_sign_off_above_the_trailer_block_does_not_count(self) -> None:
        self.commit("base")
        base = self.git("rev-parse", "HEAD").strip()
        self.write("a.txt", "a\n")
        # The shape a squash merge leaves: the sign off, a rule, then the co-author.
        above = self.commit(
            "add a\n\nSigned-off-by: Test <test@example.com>\n\n---------\n\n"
            "Co-authored-by: Other <other@example.com>"
        )
        self.write("b.txt", "b\n")
        self.commit(
            "add b\n\nCo-authored-by: Other <other@example.com>\n"
            "Signed-off-by: Test <test@example.com>"
        )
        commits = checks.commits_in_range(self.root, base)
        self.assertEqual([c.signed_off for c in commits], [True, False])
        found = checks.scan_commit_sign_off(commits)
        self.assertEqual(
            [(f.path, f.detail) for f in found],
            [(above[:12], "add a; " + checks.SIGN_OFF_MISPLACED)],
        )


class PullRequestEvidenceTests(unittest.TestCase):
    HEAD = "1234567890abcdef1234567890abcdef12345678"
    OTHER = "ffffffffffffffffffffffffffffffffffffffff"

    def details(self, body: str) -> list[str]:
        return [f.detail for f in checks.scan_pr_evidence(body, [self.HEAD])]

    def block(self, sha: str, exit_code: int = 0, tree: str = "clean") -> str:
        return f"<!-- amw-evidence commit={sha} exit={exit_code} tree={tree} -->"

    def test_a_body_without_a_validation_section_fails(self) -> None:
        self.assertEqual(
            self.details("## Summary\n\nDid a thing.\n"), ["no Validation section"]
        )

    def test_a_claim_in_prose_is_not_evidence(self) -> None:
        body = "## Validation\n\n- Tests: 22 passed\n- Other checks: ruff clean\n"
        self.assertEqual(self.details(body), ["Validation has no evidence block"])

    def test_evidence_for_a_commit_of_the_pull_request_passes(self) -> None:
        body = f"## Validation\n\n{self.block(self.HEAD)}\n- Exit code: 0\n\n## Risk\n\nNone.\n"
        self.assertEqual(self.details(body), [])
        short = f"## Validation\n\n{self.block(self.HEAD[:12])}\n"
        self.assertEqual(self.details(short), [])

    def test_a_deeper_heading_stays_inside_the_validation_section(self) -> None:
        body = (
            f"## Validation\n\n### Unit tests\n\n{self.block(self.HEAD)}\n\n## Risk\n"
        )
        self.assertEqual(self.details(body), [])
        shallower = (
            f"### Validation\n\n- Tests: passed\n\n## Risk\n\n{self.block(self.HEAD)}\n"
        )
        self.assertEqual(self.details(shallower), ["Validation has no evidence block"])

    def test_a_hash_line_in_captured_output_does_not_end_the_section(self) -> None:
        body = (
            "## Validation\n\n"
            "Output:\n\n````text\n# Coverage report\n```\n## Totals\n````\n\n"
            f"{self.block(self.HEAD)}\n\n## Risk\n"
        )
        self.assertEqual(self.details(body), [])

    def test_evidence_outside_the_validation_section_does_not_count(self) -> None:
        body = (
            f"## Validation\n\n- Tests: passed\n\n## Risk\n\n{self.block(self.HEAD)}\n"
        )
        self.assertEqual(self.details(body), ["Validation has no evidence block"])

    def test_a_fenced_example_is_not_the_validation_section(self) -> None:
        body = (
            "## Summary\n\nPaste a block like this one:\n\n"
            f"```markdown\n## Validation\n\n{self.block(self.HEAD)}\n```\n\n"
            "## Validation\n\nPending.\n"
        )
        self.assertEqual(checks.validation_section(body).strip(), "Pending.")
        self.assertEqual(self.details(body), ["Validation has no evidence block"])
        tilde = body.replace("```", "~~~")
        self.assertEqual(self.details(tilde), ["Validation has no evidence block"])
        only_fenced = f"## Summary\n\n```markdown\n## Validation\n\n{self.block(self.HEAD)}\n```\n"
        self.assertEqual(self.details(only_fenced), ["no Validation section"])

    def test_inline_code_at_the_start_of_a_line_does_not_open_a_fence(self) -> None:
        block = self.block(self.HEAD)
        for span in (
            "```retry()``` now backs off.",
            "```pytest -q```",
            "```js `x` is the new call.",
        ):
            above = f"## Summary\n\n{span}\n\n## Validation\n\n{block}\n\n## Risk\n"
            self.assertEqual(self.details(above), [], span)
            inside = f"## Validation\n\n{span}\n\n{block}\n\n## Risk\n"
            self.assertEqual(self.details(inside), [], span)
        # The fence after the span is still a fence, so what it quotes does not count.
        quoted = (
            f"## Summary\n\n```x``` is fixed.\n\n```\n## Validation\n{block}\n```\n"
        )
        self.assertEqual(self.details(quoted), ["no Validation section"])
        # A tilde fence may carry backticks after it and is still a fence.
        tilde = f"## Summary\n\n~~~ `x`\n## Validation\n{block}\n~~~\n"
        self.assertEqual(self.details(tilde), ["no Validation section"])

    def test_a_line_ends_at_a_line_break_and_nowhere_else(self) -> None:
        block = self.block(self.HEAD)
        for gap in ("\x0c", "\u2028", "\x1e", "\x85"):
            # Not a new line, so the backticks after it open no fence.
            body = f"## Summary\n\nSee below{gap}```\n\n## Validation\n\n{block}\n"
            self.assertEqual(self.details(body), [], repr(gap))
            # Not a new line, so the heading after it is not a heading.
            run_on = f"## Summary\n\nSee below{gap}## Validation\n\n{block}\n"
            self.assertEqual(self.details(run_on), ["no Validation section"], repr(gap))
        for ending in ("\r\n", "\r"):
            body = f"## Validation\n\n```text\n{block}\n```\n\n## Risk\n"
            self.assertEqual(
                self.details(body.replace("\n", ending)),
                ["Validation has no evidence block"],
                repr(ending),
            )
            beside = f"## Validation\n\n{block}\n\n## Risk\n"
            self.assertEqual(
                self.details(beside.replace("\n", ending)), [], repr(ending)
            )

    def test_evidence_on_a_last_line_with_no_line_break_is_read(self) -> None:
        body = f"## Validation\n\n{self.block(self.HEAD)}"
        self.assertEqual(self.details(body), [])

    def test_a_marker_that_shares_its_line_is_only_mentioned(self) -> None:
        block = self.block(self.HEAD)
        for mention in (
            f"`{block}`",
            f"The block starts with {block} and I did not run it.",
            f"{block} and I did not run it.",
            f"- {block}",
            f"> {block}",
            f"    {block}",
        ):
            body = f"## Validation\n\n{mention}\n\n## Risk\n"
            self.assertEqual(
                self.details(body), ["Validation has no evidence block"], mention
            )
        # Up to three spaces before it are still ordinary text.
        self.assertEqual(self.details(f"## Validation\n\n   {block}\n"), [])

    def test_an_open_comment_owns_its_fence_lines(self) -> None:
        for delimiter in ("```", "~~~"):
            comment = f"<!-- template\n{delimiter}text\n## Risk\n-->\n"
            marker = self.block(self.HEAD)
            for body in (
                f"{comment}## Validation\n{marker}",
                f"## Validation\n{comment}{marker}",
            ):
                self.assertEqual(self.details(body), [], body)

    def test_validation_heading_can_open_a_comment_over_a_marker(self) -> None:
        marker = self.block(self.HEAD)
        for heading in ("## Validation", "### Test plan"):
            hidden = f"{heading} <!-- template\n{marker}\n-->\n"
            self.assertEqual(self.details(hidden), ["Validation has no evidence block"])
            # A hidden failed example must not invalidate a subsequent real run.
            failed = self.block(self.HEAD, exit_code=1)
            self.assertEqual(self.details(hidden.replace(marker, failed) + marker), [])

    def test_comment_closed_or_quoted_on_heading_keeps_real_evidence(self) -> None:
        for note in ("<!-- note -->", "`<!--`"):
            body = f"## Validation {note}\n{self.block(self.HEAD)}"
            self.assertEqual(self.details(body), [])

    def test_template_marker_in_a_multiline_comment_does_not_count(self) -> None:
        body = f"## Validation\n<!-- template\n{self.block(self.HEAD)}\n-->\n"
        self.assertEqual(self.details(body), ["Validation has no evidence block"])

    def test_a_heading_inside_a_comment_is_not_a_heading(self) -> None:
        block = self.block(self.HEAD)
        hidden = f"<!--\n## Validation\n\n{block}\n-->\n\n## Validation\n\nPending.\n"
        self.assertEqual(self.details(hidden), ["Validation has no evidence block"])
        example = f"<!--\n## Validation\nexample\n-->\n\n## Validation\n\n{block}\n"
        self.assertEqual(self.details(example), [])
        # Inline code and fenced output that hold the opener hide nothing.
        for opener in ("Use `<!--` to open one.", "```\n<!--\n```"):
            body = f"{opener}\n\n## Validation\n\n{block}\n"
            self.assertEqual(self.details(body), [], opener)

    def test_an_indented_heading_opens_and_closes_the_section(self) -> None:
        block = self.block(self.HEAD)
        self.assertEqual(self.details(f"   ## Validation\n\n{block}\n"), [])
        outside = f"## Validation\n\nPending.\n\n   ## Risk\n\n{block}\n"
        self.assertEqual(self.details(outside), ["Validation has no evidence block"])

    def test_the_halves_of_a_marker_are_not_joined_across_a_fence(self) -> None:
        body = (
            f"## Validation\n\n<!-- amw-evidence commit={self.HEAD} exit=0\n"
            "```\nx\n```\n tree=clean -->\n"
        )
        self.assertEqual(self.details(body), ["Validation has no evidence block"])

    def test_a_rule_asked_for_by_name_needs_its_inputs(self) -> None:
        for arguments in (["--rule", "AMW004"], ["--rule", "AMW005", "--base", "main"]):
            errors = io.StringIO()
            with (
                contextlib.redirect_stderr(errors),
                self.assertRaises(SystemExit) as end,
            ):
                checks.main(arguments)
            self.assertEqual(end.exception.code, 2)
            self.assertIn("needs --base", errors.getvalue())

    def test_a_run_ended_by_a_signal_fails(self) -> None:
        passed, ended = self.block(self.HEAD), self.block(self.HEAD, exit_code=-15)
        self.assertEqual(
            self.details(f"## Validation\n\n{passed}\n\n{ended}\n"),
            [f"evidence for {self.HEAD} exited -15"],
        )

    def test_a_fence_is_closed_by_a_run_of_its_own_kind(self) -> None:
        block = self.block(self.HEAD)
        for opened, other in (("```", "~~~"), ("~~~", "```")):
            body = f"## Validation\n\n{opened}\n{other}\n{block}\n{opened}\n"
            self.assertEqual(
                self.details(body), ["Validation has no evidence block"], opened
            )

    def test_only_spaces_and_tabs_may_follow_the_run_that_closes_a_fence(self) -> None:
        block = self.block(self.HEAD)
        for tail in ("", " ", "\t", " \t "):
            body = f"## Validation\n\n```\ncaptured output\n```{tail}\n\n{block}\n"
            # The line break is not part of what follows the run, whichever it is.
            for ending in ("\n", "\r\n", "\r"):
                found = self.details(body.replace("\n", ending))
                self.assertEqual(found, [], repr((tail, ending)))
        # Any other character is text, a no-break space included, so the fence runs on.
        for tail in ("\u00a0", "\u2003", "\x0c", " x"):
            body = f"## Validation\n\n```\ncaptured output\n```{tail}\n\n{block}\n"
            self.assertEqual(
                self.details(body), ["Validation has no evidence block"], repr(tail)
            )

    def test_a_marker_inside_a_code_fence_is_not_evidence(self) -> None:
        body = f"## Validation\n\n```text\n{self.block(self.HEAD)}\n```\n"
        self.assertEqual(self.details(body), ["Validation has no evidence block"])
        self.assertEqual(checks.evidence_blocks(body), [])
        beside = f"## Validation\n\n```text\n2 passed\n```\n\n{self.block(self.HEAD)}\n"
        self.assertEqual(self.details(beside), [])

    def test_evidence_for_another_commit_fails(self) -> None:
        body = f"## Validation\n\n{self.block(self.OTHER)}\n"
        self.assertEqual(
            self.details(body),
            [f"evidence names no commit of this pull request: {self.OTHER}"],
        )

    def test_a_failed_run_is_not_evidence(self) -> None:
        body = f"## Validation\n\n{self.block(self.HEAD, exit_code=1)}\n"
        self.assertEqual(self.details(body), [f"evidence for {self.HEAD} exited 1"])

    def test_a_run_with_uncommitted_changes_is_not_evidence(self) -> None:
        body = f"## Validation\n\n{self.block(self.HEAD, tree='dirty')}\n"
        self.assertEqual(
            self.details(body),
            [
                (
                    f"evidence for {self.HEAD} was taken with uncommitted changes; "
                    "commit, then run it again"
                )
            ],
        )


class RuleCatalogTests(unittest.TestCase):
    def test_every_rule_says_what_is_wrong_and_how_to_fix_the_cause(self) -> None:
        for rule in checks.RULES.values():
            with self.subTest(rule=rule.id):
                self.assertGreater(len(rule.problem), 20)
                self.assertGreater(len(rule.fix), 60)
                self.assertIn(rule.kind, {"tree", "commits", "pr"})

    def test_every_tree_rule_has_a_scanner(self) -> None:
        tree_rules = {rule.id for rule in checks.RULES.values() if rule.kind == "tree"}
        self.assertEqual(tree_rules, set(checks.TREE_SCANNERS))


if __name__ == "__main__":
    unittest.main()
