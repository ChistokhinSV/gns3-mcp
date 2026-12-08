"""Tests for plugin/MCPB packaging support (GM-91, GM-92)

- cli.load_config_env: settings fall back process env > ./.env > user-level .env, and empty
  values (what the Claude plugin passes when Cowork never prompted) count as unset
- scripts/prepare_mcpb.bundle_pyproject: bundle deps/version follow the root pyproject
"""

import importlib.util
import json
import re
import sys
from pathlib import Path

import pytest
import tomllib

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from gns3_mcp.cli import load_config_env  # noqa: E402

KEYS = ("GNS3_HOST", "GNS3_PORT", "GNS3_USER", "GNS3_PASSWORD")


@pytest.fixture
def clean_env(monkeypatch, tmp_path):
    for key in KEYS:
        monkeypatch.delenv(key, raising=False)
    monkeypatch.chdir(tmp_path)
    user_env = tmp_path / "user" / ".env"
    user_env.parent.mkdir()
    monkeypatch.setenv("GNS3_MCP_ENV_FILE", str(user_env))
    return tmp_path, user_env


def test_empty_values_fall_back_to_user_env(clean_env, monkeypatch):
    _, user_env = clean_env
    user_env.write_text("GNS3_HOST=10.0.0.5\nGNS3_PASSWORD=from-file\n")
    for key in KEYS:
        monkeypatch.setenv(key, "")

    load_config_env()

    import os

    assert os.environ["GNS3_HOST"] == "10.0.0.5"
    assert os.environ["GNS3_PASSWORD"] == "from-file"
    # Keys nobody set stay unset, so the CLI defaults (port 80, admin) apply
    assert "GNS3_PORT" not in os.environ


def test_precedence_env_then_cwd_then_user(clean_env, monkeypatch):
    cwd, user_env = clean_env
    user_env.write_text("GNS3_HOST=user\nGNS3_USER=user\nGNS3_PASSWORD=user\n")
    (cwd / ".env").write_text("GNS3_HOST=cwd\nGNS3_USER=cwd\n")
    monkeypatch.setenv("GNS3_HOST", "process")

    load_config_env()

    import os

    assert os.environ["GNS3_HOST"] == "process"
    assert os.environ["GNS3_USER"] == "cwd"
    assert os.environ["GNS3_PASSWORD"] == "user"


def test_plugin_options_win_and_empty_ones_fall_back(clean_env, monkeypatch):
    """GM-107: the plugin hands its settings over as CLAUDE_PLUGIN_OPTION_<KEY>"""
    _, user_env = clean_env
    user_env.write_text("GNS3_USER=from-file\nGNS3_PASSWORD=from-file\n")
    monkeypatch.setenv("GNS3_HOST", "from-shell")
    monkeypatch.setenv("GNS3_PORT", "8080")
    monkeypatch.setenv("CLAUDE_PLUGIN_OPTION_GNS3_HOST", "lab.example")  # filled in: wins
    monkeypatch.setenv("CLAUDE_PLUGIN_OPTION_GNS3_PORT", "")  # empty: shell value stays
    monkeypatch.setenv("CLAUDE_PLUGIN_OPTION_GNS3_USER", "")  # empty: file value applies
    monkeypatch.setenv("CLAUDE_PLUGIN_OPTION_GNS3_PASSWORD", "secret")

    load_config_env()

    import os

    assert os.environ["GNS3_HOST"] == "lab.example"
    assert os.environ["GNS3_PORT"] == "8080"
    assert os.environ["GNS3_USER"] == "from-file"
    assert os.environ["GNS3_PASSWORD"] == "secret"
    assert not any(k.startswith("CLAUDE_PLUGIN_OPTION_GNS3_") for k in os.environ)


def test_missing_explicit_env_file_exits(clean_env):
    cwd, _ = clean_env
    with pytest.raises(SystemExit):
        load_config_env(cwd / "nope.env")


def _load_prepare_mcpb():
    spec = importlib.util.spec_from_file_location(
        "prepare_mcpb", ROOT / "scripts" / "prepare_mcpb.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_bundle_pyproject_follows_root():
    """The bundle installs the root's deps, but gns3v3 travels as source (GM-113)"""
    with open(ROOT / "pyproject.toml", "rb") as f:
        root = tomllib.load(f)
    prepare = _load_prepare_mcpb()

    rendered = tomllib.loads(prepare.bundle_pyproject(root))
    deps = rendered["project"]["dependencies"]

    assert rendered["project"]["version"] == root["project"]["version"]
    assert rendered["tool"]["uv"]["package"] is False
    names = [prepare.requirement_name(d) for d in deps]
    assert "gns3v3" not in names
    assert len(names) == len(set(names))
    for dep in root["project"]["dependencies"]:
        if prepare.requirement_name(dep) != "gns3v3":
            assert dep in deps
    assert "httpx" in names  # gns3v3's own dependency


def test_bundle_swaps_local_package_for_its_dependencies():
    root = {
        "project": {
            "version": "1.0.0",
            "requires-python": ">=3.10",
            "dependencies": ["a>=1", "gns3v3>=0.1", "b"],
        }
    }
    local = {"gns3v3": {"project": {"dependencies": ["A>=2", "c[x]>=3"]}}}

    deps = _load_prepare_mcpb().bundle_dependencies(root, local)

    assert deps == ["a>=1", "c[x]>=3", "b"]  # the root's own pin wins


def test_in_repo_gns3v3_satisfies_the_root_requirement():
    """gns3-mcp on PyPI pulls gns3v3 from PyPI: the in-repo version must be the one it asks for"""
    from packaging.requirements import Requirement

    with open(ROOT / "packages" / "gns3v3" / "pyproject.toml", "rb") as f:
        version = tomllib.load(f)["project"]["version"]
    init = (ROOT / "packages" / "gns3v3" / "src" / "gns3v3" / "__init__.py").read_text(
        encoding="utf-8"
    )
    assert f'__version__ = "{version}"' in init

    with open(ROOT / "pyproject.toml", "rb") as f:
        deps = tomllib.load(f)["project"]["dependencies"]
    (requirement,) = [Requirement(d) for d in deps if Requirement(d).name == "gns3v3"]
    assert requirement.specifier.contains(version)


def test_manifest_uses_uv_runtime_and_env_credentials():
    manifest = json.loads((ROOT / "mcp-server" / "manifest.json").read_text(encoding="utf-8"))
    server = manifest["server"]

    assert server["type"] == "uv"
    assert (ROOT / "mcp-server" / server["entry_point"]).exists()
    # No secret on the command line (process listings)
    assert not any("password" in arg.lower() for arg in server["mcp_config"]["args"])
    assert server["mcp_config"]["env"]["GNS3_PASSWORD"] == "${user_config.password}"
    assert "linux" not in manifest["compatibility"]["platforms"]


def test_runtime_data_files_are_package_data():
    """GM-94: setuptools ships only .py files unless package-data lists the rest"""
    with open(ROOT / "pyproject.toml", "rb") as f:
        package_data = tomllib.load(f)["tool"]["setuptools"].get("package-data", {})

    declared = {
        (ROOT / package.replace(".", "/") / pattern).resolve()
        for package, patterns in package_data.items()
        for pattern in patterns
    }
    data_files = {
        p.resolve()
        for p in (ROOT / "gns3_mcp").rglob("*")
        if p.is_file()
        and p.suffix not in {".py", ".pyc"}
        and p.name != "py.typed"  # shipped by setuptools automatically
        and "__pycache__" not in p.parts
    }
    assert data_files, "expected at least instructions.md"
    assert data_files <= declared, sorted(str(p) for p in data_files - declared)


# Distribution name -> top-level module, where they differ
IMPORT_NAMES = {"python-dotenv": "dotenv"}
# Runtime dependencies gns3_mcp does not import itself, each with the reason it stays
# (GM-119: fastapi was the last one; FastMCP serves HTTP via starlette + uvicorn)
NOT_IMPORTED: dict[str, str] = {}


def test_runtime_dependencies_are_imported():
    """GM-111: every PyPI/uvx/MCPB/plugin install pulls these, so each must be used by gns3_mcp
    (docker was listed for years while only ssh-proxy, with its own requirements.txt, used it).
    Imports inside functions count too."""
    import ast

    with open(ROOT / "pyproject.toml", "rb") as f:
        deps = tomllib.load(f)["project"]["dependencies"]

    imported = set()
    for path in (ROOT / "gns3_mcp").rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Import):
                imported.update(alias.name.split(".")[0] for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                imported.add(node.module.split(".")[0])

    unused = []
    for dep in deps:
        name = re.match(r"[A-Za-z0-9._-]+", dep).group(0).lower()
        if name in NOT_IMPORTED:
            continue
        if IMPORT_NAMES.get(name, name.replace("-", "_")) not in imported:
            unused.append(name)
    assert not unused, f"runtime dependencies nothing in gns3_mcp imports: {unused}"


def test_icons_exist_and_are_square():
    """plugin.json and the MCPB manifest point at PNGs rendered from plugin/assets/icon.svg"""
    from PIL import Image

    plugin = json.loads((ROOT / "plugin" / ".claude-plugin" / "plugin.json").read_text())
    manifest = json.loads((ROOT / "mcp-server" / "manifest.json").read_text(encoding="utf-8"))
    for path, min_size in (
        (ROOT / "plugin" / plugin["icon"], 512),  # Anthropic directory: 512-2048 px
        (ROOT / "mcp-server" / manifest["icon"], 256),  # MCPB: 256 px minimum
    ):
        with Image.open(path) as img:
            assert img.format == "PNG" and img.width == img.height >= min_size, path


@pytest.mark.parametrize("readme", ["README.md", "packages/gns3v3/README.md"])
def test_pypi_readme_has_no_relative_urls(readme):
    """PyPI shows the README with no base URL: a relative image or link breaks there (GM-125)"""
    text = (ROOT / readme).read_text(encoding="utf-8")
    relative = re.findall(r"\]\((?!https?:|#|mailto:)([^)]+)\)", text)
    relative += re.findall(r'src="(?!https?:)([^"]+)"', text)
    assert not relative, f"{readme}: use absolute GitHub URLs for {relative}"


def test_plugin_runs_matching_server_version():
    plugin = json.loads((ROOT / "plugin" / ".claude-plugin" / "plugin.json").read_text())
    mcp = (ROOT / "plugin" / ".mcp.json").read_text()

    # Cowork ignores a server whose referenced options have no default
    for name in re.findall(r"\$\{user_config\.(\w+)\}", mcp):
        assert "default" in plugin["userConfig"][name], name
    # GM-107: the directory accepts only CLAUDE_PLUGIN_OPTION_<KEY> names for options, and the
    # server maps them to GNS3_* (cli.load_config_env)
    env = json.loads(mcp)["mcpServers"]["gns3"]["env"]
    for name, value in env.items():
        key = re.fullmatch(r"\$\{user_config\.(\w+)\}", value).group(1)
        assert name == f"CLAUDE_PLUGIN_OPTION_{key.upper()}", name


def test_plugin_server_is_locked_for_the_directory():
    """GM-107: Anthropic's plugin directory accepts no PyPI version as a pin. The plugin is a
    uv project whose uv.lock pins gns3-mcp and every dependency by hash."""
    plugin_dir = ROOT / "plugin"
    plugin = json.loads((plugin_dir / ".claude-plugin" / "plugin.json").read_text())
    server = json.loads((plugin_dir / ".mcp.json").read_text())["mcpServers"]["gns3"]
    project = tomllib.loads((plugin_dir / "pyproject.toml").read_text(encoding="utf-8"))
    # Windows checkouts can turn the lock's line endings into CRLF
    lock = (plugin_dir / "uv.lock").read_text(encoding="utf-8").replace("\r\n", "\n")

    assert server["command"] == "uv"
    assert server["args"] == ["run", "--locked", "--project", "${CLAUDE_PLUGIN_ROOT}", "gns3-mcp"]
    version = plugin["version"]
    assert project["project"]["version"] == version
    assert project["project"]["dependencies"] == [f"gns3-mcp=={version}"]
    assert f'name = "gns3-mcp"\nversion = "{version}"' in lock
    # Over 256 KiB the directory holds the file for a reviewer; Python 3.10/3.11 double it
    assert (plugin_dir / "uv.lock").stat().st_size < 256 * 1024
    # CI locks the plugin after the PyPI upload, so it may trail the package, never lead it
    package = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    as_key = lambda v: tuple(int(p) for p in v.split("."))  # noqa: E731
    assert as_key(version) <= as_key(package["project"]["version"])


# What Anthropic's directory accepts from organisations that are not Verified
DIRECTORY_FILE_TYPES = {".md", ".txt", ".json", ".yaml", ".yml", ".png", ".jpg", ".jpeg"}
DIRECTORY_FILE_TYPES |= {".gif", ".webp", ".ico"}


def test_skill_plugin_is_what_the_directory_accepts():
    """GM-107: the directory refuses a local MCP server and any file other than Markdown, text,
    JSON, YAML or images from unverified organisations. It lists skill-plugin/ (gns3-lab-guide):
    the same skill and icon as plugin/, nothing that runs, same version as the package."""
    skill_dir = ROOT / "skill-plugin"
    files = [p for p in skill_dir.rglob("*") if p.is_file()]
    assert files
    assert [p for p in files if p.suffix.lower() not in DIRECTORY_FILE_TYPES] == []
    assert not (skill_dir / ".mcp.json").exists()
    manifest = json.loads((skill_dir / ".claude-plugin" / "plugin.json").read_text())
    assert not {"mcpServers", "userConfig", "hooks"} & manifest.keys()
    package = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    assert manifest["version"] == package["project"]["version"]

    spec = importlib.util.spec_from_file_location(
        "sync_skill_plugin", ROOT / "scripts" / "sync_skill_plugin.py"
    )
    sync = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(sync)
    # Fix with: python scripts/sync_skill_plugin.py
    assert sync.differences() == []


# Text that tells the user or Claude to set up a server: the directory refuses it in a plugin
# that does not declare that server (review of gns3-lab-guide, GM-129)
SERVER_SETUP_TEXT = (
    r"\buvx\b",
    r"\bpip install\b",
    r"\bnpx\b",
    r"claude mcp add",
    r"gns3-mcp configure",
    r"plugin install gns3-lab\b(?!-guide)",
)


def test_skill_plugin_passes_the_directory_review():
    """GM-129: findings of the directory review of gns3-lab-guide. A display name naming a
    brand says who makes the plugin; no text sets up the server the plugin does not declare
    (name the gns3-lab plugin instead); the icon sits at .claude-plugin/icon.png."""
    from PIL import Image

    skill_dir = ROOT / "skill-plugin"
    manifest = json.loads((skill_dir / ".claude-plugin" / "plugin.json").read_text())
    full = json.loads((ROOT / "plugin" / ".claude-plugin" / "plugin.json").read_text())
    for plugin in (manifest, full):
        assert plugin["displayName"].endswith("(Unofficial)"), plugin["displayName"]
        assert plugin["name"].lower() != "gns3"

    assert manifest["icon"] == "./.claude-plugin/icon.png"
    with Image.open(skill_dir / manifest["icon"]) as img:
        assert img.format == "PNG" and img.width == img.height >= 512

    found = []
    for path in skill_dir.rglob("*"):
        if path.is_file() and path.suffix in {".md", ".json"}:
            text = path.read_text(encoding="utf-8")
            found += [
                f"{path.relative_to(ROOT)}: {p}" for p in SERVER_SETUP_TEXT if re.search(p, text)
            ]
    assert found == []
