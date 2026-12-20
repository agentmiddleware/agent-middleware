"""Private AMW dependency images. Only reviewed package coordinates reach the builder."""

import hashlib
import json
import re
import shlex
import tempfile
import tomllib

PYTHON = "3.12"
UV = "0.13.17"
NODE = "22.18.0"
BASE = "/home/user/.amw"
GATEWAY = "gateway/requirements.txt"
TOOLS = "gateway/requirements-dev.txt"
SDK = "sdk/python/pyproject.toml"
JS = "sdk/typescript/package-lock.json"
MANIFESTS = (GATEWAY, TOOLS, SDK, JS)
JOBS = ("gateway", "pilot", "sdk", "integrations", "lint", "site", "typescript")
ENV = (
    f"export PATH={BASE}/tools/bin:{BASE}/node/node_modules/node-linux-x64/bin:$PATH\n"
    f"export UV_CACHE_DIR={BASE}/cache UV_PYTHON_INSTALL_DIR={BASE}/python\n"
    f"export npm_config_cache={BASE}/npm\n"
)
OFFLINE = ENV + "export UV_OFFLINE=1 npm_config_offline=true\n"
PACKAGE = re.compile(
    r"[A-Za-z0-9][A-Za-z0-9_.-]*(?:\[[\w,.-]+\])?(?:[=<>!~]{1,2}[0-9.]+(?:,[=<>!~]{1,2}[0-9.]+)*)?",
    re.ASCII,
)


class ExistingBuild(ValueError):
    """Prevent a repeated build from replacing an existing template."""


def requirements(data):
    sdk = tomllib.loads(data[SDK].decode())
    project = sdk["project"]
    extras = project["optional-dependencies"]
    gateway = [
        line.split("#", 1)[0].strip() for line in data[GATEWAY].decode().splitlines()
    ]
    ruff = re.findall(r"^ruff==[0-9.]+$", data[TOOLS].decode(), flags=re.MULTILINE)
    if len(ruff) != 1:
        raise ValueError("Expected one Ruff pin")
    packages = [
        *filter(None, gateway),
        *project["dependencies"],
        *extras["verify"],
        *extras["mcp"],
    ]
    extra = [
        *sdk["build-system"]["requires"],
        *extras["dev"],
        *ruff,
        "editables",
        "langchain-core",
        "pytest",
        "cryptography>=50.0.0",
    ]
    if not all(PACKAGE.fullmatch(p) for p in packages + extra):
        raise ValueError("Only simple PyPI requirements are allowed")
    return packages, extra


def tarballs(data):
    urls = []
    for name, details in json.loads(data[JS])["packages"].items():
        if (
            not name
            or "linux" not in details.get("os", ["linux"])
            or "x64" not in details.get("cpu", ["x64"])
        ):
            continue
        url = details["resolved"]
        if (
            not re.fullmatch(
                r"https://registry\.npmjs\.org/[@A-Za-z0-9_./+-]+\.tgz", url
            )
            or ".." in url
        ):
            raise ValueError("Expected a public npm registry tarball")
        urls.append(url)
    return sorted(urls)


def recipe(data):
    gateway, extra = requirements(data)
    return [
        (
            f'test "$(id -un)" = user && mkdir -p {BASE} && '
            f"python3 -m pip install --disable-pip-version-check -q --target {BASE}/tools uv=={UV}"
        ),
        ENV + f"uv venv --python {PYTHON} {BASE}/gateway && "
        f"uv pip install --quiet --only-binary :all: --python {BASE}/gateway/bin/python "
        + shlex.join(gateway),
        ENV + f"uv venv --python {PYTHON} {BASE}/extras && "
        f"uv pip install --quiet --only-binary :all: --python {BASE}/extras/bin/python "
        + shlex.join(extra),
        ENV
        + f"npm install --prefix {BASE}/node --ignore-scripts --no-audit --no-fund node-linux-x64@{NODE} && "
        + " && ".join(
            "npm cache add --ignore-scripts " + shlex.quote(url)
            for url in tarballs(data)
        ),
    ]


def signature(data):
    inputs = {name: hashlib.sha256(data[name]).hexdigest() for name in MANIFESTS}
    return hashlib.sha256(
        json.dumps([inputs, recipe(data)], sort_keys=True).encode()
    ).hexdigest()


def matches(detail, build_id):
    return (
        detail.public is False
        and detail.build_status.value == "ready"
        and detail.default_build is not None
        and detail.default_build.build_id == build_id
    )


def build(data, key):
    from e2b import Template

    digest = signature(data)
    name = "amw-checks-" + digest[:16]
    print("Dependency image", name, flush=True)
    if Template.exists(name, api_key=key):
        raise ExistingBuild(
            "Template already exists. Review its build status before retrying."
        )
    with tempfile.TemporaryDirectory() as empty:
        image = (
            Template(file_context_path=empty)
            .from_base_image()
            .set_user("user")
            .set_workdir("/home/user")
        )
        for step in recipe(data):
            image = image.run_cmd(step)
        image = image.run_cmd(f"echo {digest} > {BASE}/signature")
        info = Template.build(image, name, cpu_count=2, memory_mb=512, api_key=key)
    detail = Template.get_info(name, api_key=key)
    if detail.template_id != info.template_id or not matches(detail, info.build_id):
        raise RuntimeError("Private build not confirmed")
    print("Private template", info.template_id, flush=True)
    print(f"AMW_E2B_TEMPLATE={name}:{info.build_id}", flush=True)
