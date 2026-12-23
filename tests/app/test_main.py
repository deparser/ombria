"""Tests of the start of the desktop app that need no window."""

import plistlib
import sys
from xml.etree import ElementTree

import pytest

from ombria.app.api import STATIC_DIR
from ombria.app.launcher import install_launcher, launcher_script
from ombria.app.main import ICON_PATH, main, set_app_identity


def test_icon_and_logo_are_drawings_of_two_circles():
    """The icon of the Dock and the logo of the pages are valid SVG files with the light circle and its shadow."""
    # both files parse, and each draws two circles
    for path in (ICON_PATH, STATIC_DIR / "logo.svg"):
        root = ElementTree.parse(path).getroot()
        circles = root.findall("{http://www.w3.org/2000/svg}circle")
        assert root.tag.endswith("svg") and len(circles) == 2


def test_app_identity_can_be_set_before_the_window_opens():
    """Setting the name and the icon never fails, on macOS or elsewhere."""
    # the call is harmless without a window
    set_app_identity()


def test_launcher_script_names_the_key_file_but_never_the_key():
    """The Dock gives no environment: the path of the key file is written in the launcher, the key never is."""
    # a fictional key and key file path
    env = {"API_KEY_PATH": "/tmp/fictional dir/key.py", "OPENROUTER_API_KEY": "sk-or-fictional-0000"}
    script = launcher_script("/tmp/venv/bin/python", env)

    # the path is quoted for the shell, the key is absent, and the app opens on its start screen
    assert "export API_KEY_PATH='/tmp/fictional dir/key.py'" in script
    assert "sk-or-fictional" not in script
    assert "__PYVENV_LAUNCHER__=/tmp/venv/bin/python" in script and "ombria.app.main --start" in script


@pytest.mark.skipif(sys.platform != "darwin", reason="the bundle and its icon are for macOS")
def test_install_launcher_writes_a_bundle_with_its_icon(tmp_path):
    """The bundle has its description, its program, the link to Python and the icon."""
    # install in a temporary folder, twice: the second time replaces the first
    target = tmp_path / "Ombria.app"
    install_launcher(target, env={})
    app = install_launcher(target, env={})

    # macOS finds the name, the program and the icon where the description says
    info = plistlib.loads((app / "Contents" / "Info.plist").read_bytes())
    assert info["CFBundleName"] == "Ombria" and info["CFBundlePackageType"] == "APPL"
    program = app / "Contents" / "MacOS" / info["CFBundleExecutable"]
    assert program.stat().st_mode & 0o111
    assert (app / "Contents" / "MacOS" / "python").resolve().is_file()
    assert (app / "Contents" / "Resources" / f"{info['CFBundleIconFile']}.icns").stat().st_size > 0


def test_main_reports_a_missing_window_library_on_the_start_screen_too(monkeypatch, capsys, tmp_path):
    """With --start no folder is opened or remembered, and a missing window library is still reported."""
    # no window library, and the log and the recent folders in a temporary place
    monkeypatch.setitem(sys.modules, "webview", None)
    monkeypatch.setattr("ombria.app.main.setup_logging", lambda: tmp_path / "app.log")
    remembered = []
    monkeypatch.setattr("ombria.app.main.remember_folder", remembered.append)
    # no folder was opened before, so the start screen is shown
    monkeypatch.setattr("ombria.app.main.load_recent", list)

    # the start fails cleanly and remembers nothing
    assert main(["--start"]) == 1
    assert "pywebview is not installed" in capsys.readouterr().err and remembered == []
