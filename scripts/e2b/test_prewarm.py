"""Offline tests for the AMW E2B dependency template."""

import json
import sys
import unittest
import uuid
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

if __package__:
    from . import jobs
else:
    import jobs

image = jobs.IMAGE


class DependencyImage(unittest.TestCase):
    def setUp(self):
        self.data = {
            image.GATEWAY: b"pytest>=9.2.0 # ignore comments\n",
            image.TOOLS: b"ruff==0.17.6\n",
            image.SDK: b"""
[build-system]
requires = ["hatchling"]
[project]
dependencies = ["httpx>=0.27.0,<1"]
[project.optional-dependencies]
verify = ["cryptography>=50.0.0"]
mcp = ["mcp>=1.29.0,<2"]
dev = ["pytest"]
""",
            image.JS: json.dumps(
                {
                    "packages": {
                        "node_modules/typescript": {
                            "resolved": "https://registry.npmjs.org/typescript/-/typescript-7.0.2.tgz"
                        }
                    }
                }
            ).encode(),
        }
        self.digest = image.signature(self.data)
        self.name = "amw-checks-" + self.digest[:16]
        self.build = str(uuid.uuid4())
        self.pin = self.name + ":" + self.build
        self.template = Mock()
        self.template.get_info.return_value = SimpleNamespace(
            template_id="private",
            public=False,
            default_build=SimpleNamespace(build_id=self.build),
            build_status=SimpleNamespace(value="ready"),
        )
        self.enterContext(
            patch.dict(sys.modules, e2b=SimpleNamespace(Template=self.template))
        )

    def test_only_dependency_changes_invalidate_image(self):
        self.data["gateway/app/main.py"] = b"source"
        self.assertEqual(image.signature(self.data), self.digest)
        for path in image.MANIFESTS:
            changed = dict(self.data)
            changed[path] += b"\n"
            self.assertNotEqual(image.signature(changed), self.digest)

    def test_builder_rejects_nonregistry_and_local_dependencies(self):
        for item in (
            b"-r local.txt",
            b"./local",
            b"package @ https://example.invalid",
            b"$HOME",
            b"pytest; exit",
        ):
            with self.subTest(item=item), self.assertRaises(ValueError):
                image.recipe({**self.data, image.GATEWAY: item})
        self.data[image.JS] = self.data[image.JS].replace(
            b"registry.npmjs.org", b"example.invalid"
        )
        with self.assertRaises(ValueError):
            image.recipe(self.data)

    def test_recipe_has_no_source_or_local_paths(self):
        self.data[".env"] = b"excluded"
        self.data["gateway/app/main.py"] = b"excluded"
        commands = "\n".join(image.recipe(self.data))
        self.assertNotIn("excluded", commands)
        self.assertNotIn("ignore comments", commands)
        self.assertNotIn(str(Path.cwd()), commands)
        self.assertIn("--only-binary :all:", commands)
        self.assertIn("--ignore-scripts", commands)

    def test_no_rebuild_of_existing_template(self):
        self.template.exists.return_value = True
        with self.assertRaises(ValueError):
            image.build(self.data, "unused")
        self.template.build.assert_not_called()

    def test_rejects_mutable_tag_or_changed_dependencies_locally(self):
        for name in ("other:" + self.build, self.name, self.name + ":latest"):
            with self.assertRaises(jobs.InputError):
                jobs.resolve_image(name, self.digest, "unused")
        self.template.get_info.assert_not_called()

    def test_no_sandbox_with_missing_or_replaced_default_build(self):
        for current in (None, SimpleNamespace(build_id=str(uuid.uuid4()))):
            self.template.get_info.return_value.default_build = current
            with self.assertRaises(jobs.InputError):
                jobs.resolve_image(self.pin, self.digest, "unused")

    def test_checks_provider_visibility_and_readiness(self):
        self.assertEqual(
            jobs.resolve_image(self.pin, self.digest, "unused"),
            (self.pin, "private", self.digest),
        )
        detail = self.template.get_info.return_value
        for detail.public, detail.build_status.value in (
            (True, "ready"),
            (None, "ready"),
            (False, "building"),
        ):
            with self.assertRaises(jobs.InputError):
                jobs.resolve_image(self.pin, self.digest, "unused")

    def test_all_project_profiles_install_and_run_offline(self):
        self.assertEqual(set(image.JOBS), set(jobs.PATHS) - {"lab"})
        for name in image.JOBS:
            setup, check = jobs.project_job(name, [], warm=True)
            self.assertIn("--offline", setup)
            for step in (setup, check):
                self.assertIn("UV_OFFLINE=1", step)
                self.assertIn("npm_config_offline=true", step)
            self.assertNotIn("python3 -m pip", setup)
            if name in ("gateway", "pilot", "sdk", "integrations"):
                self.assertIn("sdk/python", setup)
                self.assertIn("amw.__file__", setup)
