"""Test the public boundaries of the core, engine and frontend packages."""

import ast
import subprocess
import sys
import textwrap
from pathlib import Path

import ombria
from ombria.core import Level, Masker, Rules, SessionStore, load_rules
from ombria.engine import Gateway, ToolBox
from ombria.frontends.cli import main


def test_core_exports_headless_public_api():
    """The core exports reusable primitives without importing a frontend implementation."""
    # keep the assertions focused on the public types exposed to external clients
    assert all(item is not None for item in (Level, Masker, Rules, SessionStore, load_rules))


def test_engine_exports_headless_runtime_api():
    """The engine exports the agent runtime independently of a frontend."""
    # verify that an external client can discover the main engine entry points
    assert all(item is not None for item in (Gateway, ToolBox))


def test_cli_frontend_exports_its_entry_point():
    """The CLI is exposed as a frontend entry point."""
    # verify that packaging can point to the frontend module
    assert callable(main)


def test_project_configuration_uses_only_ombria_toml(tmp_path: Path):
    """Project rules are loaded only from ``.ombria.toml``."""
    # write both a supported and an unsupported project configuration name
    (tmp_path / ".ombria.toml").write_text('[paths]\nlevel4 = ["clear.txt"]\n', encoding="utf-8")
    (tmp_path / ".ombria").write_text('[paths]\nlevel1 = ["clear.txt"]\n', encoding="utf-8")

    # the supported configuration controls the classification
    rules = load_rules(tmp_path, user_config=tmp_path / "missing.toml")
    assert rules.classify_path("clear.txt").level == Level.CLEAR


# The layers, from the innermost: a package may import its own layer and the ones before it, never a later one.
CORE_PACKAGES = ("__init__", "config", "core", "execution", "formats", "masking", "policy")
ENGINE_PACKAGES = ("agent", "engine")
FRONTEND_PACKAGES = ("app", "cli", "frontends", "__main__")
LAYERS = (CORE_PACKAGES, ENGINE_PACKAGES, FRONTEND_PACKAGES)


def _layer_of(package: str) -> int:
    """
    Tell the layer of a package of ``ombria``.

    :param package: the first name under ``ombria``, such as ``masking`` or ``app``
    :return: 0 for the core, 1 for the engine, 2 for the frontends
    """
    # every package must be listed, so a new one cannot escape the rule
    for number, names in enumerate(LAYERS):
        if package in names:
            return number
    raise AssertionError(f"package {package!r} is not assigned to a layer: add it to LAYERS")


def test_every_import_goes_to_the_same_layer_or_an_inner_one():
    """The core imports no engine and no frontend, and the engine imports no frontend: the layers nest."""
    # read every module, also the imports inside functions, and collect the imports that point outwards
    root = Path(ombria.__file__).parent
    outwards = []
    for path in sorted(root.rglob("*.py")):
        parts = path.relative_to(root).with_suffix("").parts
        layer = _layer_of(parts[0])
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            names = [node.module] if isinstance(node, ast.ImportFrom) and node.module and node.level == 0 else []
            names += [alias.name for alias in node.names] if isinstance(node, ast.Import) else []
            for name in names:
                target = name.split(".")
                if target[0] == "ombria" and len(target) > 1 and _layer_of(target[1]) > layer:
                    outwards.append(f"{'.'.join(parts)} imports {name}")

    # an empty list means that the inner layers can be used without the outer ones
    assert outwards == []


# Run in a fresh interpreter where nothing of the engine, the frontends, the model SDK or the window can be imported.
CORE_ALONE = textwrap.dedent(
    """
    import importlib.abc
    import sys
    import tempfile
    from pathlib import Path

    BLOCKED = ("ombria.agent", "ombria.engine", "ombria.app", "ombria.cli", "ombria.frontends", "openai", "webview", "mcp")


    class Block(importlib.abc.MetaPathFinder):
        def find_spec(self, name, path, target=None):
            if name in BLOCKED or name.startswith(tuple(item + "." for item in BLOCKED)):
                raise ImportError("blocked: " + name)


    sys.meta_path.insert(0, Block())
    from ombria.core import Level, Masker, SessionStore, build_analyzer, load, load_rules

    # mask and restore a fictional IBAN with the rules alone, so no model has to load
    masker = Masker(build_analyzer(()), SessionStore("alone", None))
    masked = masker.mask("Send it to GB82 WEST 1234 5698 7654 32 today.")
    assert "GB82" not in masked, masked
    assert masker.unmask(masked) == "Send it to GB82 WEST 1234 5698 7654 32 today."

    # classify a path and read a table, both from the core alone
    with tempfile.TemporaryDirectory() as folder:
        (Path(folder) / "prices.csv").write_text("item,price\\nbook,12.5\\n", encoding="utf-8")
        rules = load_rules(Path(folder), user_config=Path(folder) / "none.toml")
        assert rules.classify_path("prices.csv").level == Level.STRUCTURE
        assert len(load(Path(folder) / "prices.csv")) == 1

    loaded = sorted(name for name in sys.modules if name.startswith(("ombria.agent", "ombria.app", "ombria.cli")))
    assert loaded == [], loaded
    print("core alone: ok")
    """
)


def test_core_works_alone_in_a_clean_interpreter():
    """The core masks, classifies and reads files with the engine, the frontends and their libraries unavailable."""
    # start a new interpreter, so modules that other tests already imported cannot hide a dependency
    result = subprocess.run(
        [sys.executable, "-I", "-c", CORE_ALONE], check=False, capture_output=True, text=True, timeout=120
    )
    assert result.returncode == 0, result.stderr
    assert "core alone: ok" in result.stdout
