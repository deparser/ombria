"""Install Ombria as a macOS application, so it starts from the Dock, the Launchpad or Spotlight.

The application is a small bundle in ``~/Applications``: its program starts ``ombria-app --start`` with a link to the
Python that installed it, and its icon is drawn from the SVG of the pages. Nothing is copied: the bundle points to this
installation, so it must be installed again when the project moves to another folder or virtual environment.
"""

import os
import plistlib
import shlex
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Mapping
from pathlib import Path
from xml.sax.saxutils import escape

from ombria.app.api import STATIC_DIR
from ombria.config.files import API_KEY_PATH_ENV

APP_NAME = "Ombria"
APP_PATH = Path.home() / "Applications" / f"{APP_NAME}.app"
BUNDLE_ID = "io.github.deparser.ombria"
ICON_SOURCE = STATIC_DIR / "icon.svg"
# the link to the Python program, inside the bundle
BUNDLE_PYTHON = "python"

# the sizes of a macOS icon set: each size once and twice as dense
ICON_SIZES = (16, 32, 128, 256, 512)


def render_png(source: Path, target: Path, size: int) -> None:
    """
    Draw an SVG as a square PNG with the image library of macOS.

    :param source: the SVG file
    :param target: the PNG file to write
    :param size: the side in pixels
    :return: nothing
    :raises RuntimeError: if macOS cannot read the SVG or write the PNG
    """
    # AppKit reads SVG since macOS 14 and comes with the window library
    import AppKit

    image = AppKit.NSImage.alloc().initWithContentsOfFile_(str(source))
    if image is None:
        raise RuntimeError(f"macOS cannot read {source.name}")

    # draw it in an empty bitmap of the size asked for
    bitmap = AppKit.NSBitmapImageRep.alloc().initWithBitmapDataPlanes_pixelsWide_pixelsHigh_bitsPerSample_samplesPerPixel_hasAlpha_isPlanar_colorSpaceName_bytesPerRow_bitsPerPixel_(
        None, size, size, 8, 4, True, False, AppKit.NSDeviceRGBColorSpace, 0, 0
    )
    AppKit.NSGraphicsContext.saveGraphicsState()
    try:
        AppKit.NSGraphicsContext.setCurrentContext_(AppKit.NSGraphicsContext.graphicsContextWithBitmapImageRep_(bitmap))
        image.drawInRect_(((0, 0), (size, size)))
    finally:
        AppKit.NSGraphicsContext.restoreGraphicsState()

    # save it as PNG
    data = bitmap.representationUsingType_properties_(AppKit.NSBitmapImageFileTypePNG, {})
    if data is None or not data.writeToFile_atomically_(str(target), True):
        raise RuntimeError(f"cannot write {target}")


def build_icns(source: Path, target: Path) -> None:
    """
    Turn the SVG icon into the ``.icns`` file of a macOS bundle.

    :param source: the SVG file
    :param target: the ``.icns`` file to write
    :return: nothing
    :raises RuntimeError: if a size cannot be drawn
    :raises subprocess.CalledProcessError: if ``iconutil`` refuses the set
    """
    # draw every size of the set, then let the tool of macOS pack them
    with tempfile.TemporaryDirectory() as folder:
        iconset = Path(folder) / f"{APP_NAME}.iconset"
        iconset.mkdir()
        for size in ICON_SIZES:
            render_png(source, iconset / f"icon_{size}x{size}.png", size)
            render_png(source, iconset / f"icon_{size}x{size}@2x.png", size * 2)
        subprocess.run(["iconutil", "-c", "icns", str(iconset), "-o", str(target)], check=True, capture_output=True)


def gui_python() -> Path:
    """
    Find the Python program that opens windows itself, without starting another application.

    The Python of python.org starts the ``Python.app`` inside its framework to open windows, and macOS would then show
    that application in the Dock instead of Ombria. Linked from inside the bundle, the same program is Ombria.

    :return: the program of ``Python.app`` for a framework Python, otherwise the real file of this Python
    """
    # the framework keeps its windowed program in Resources; other builds open windows themselves
    framework = Path(sys.base_prefix) / "Resources" / "Python.app" / "Contents" / "MacOS" / "Python"
    return framework if framework.is_file() else Path(sys._base_executable).resolve()


def launcher_script(venv_python: str | None, env: Mapping[str, str]) -> str:
    """
    Write the program of the bundle: it starts the app on its start screen with the Python linked in the bundle.

    The Dock gives no shell environment, so the path of a key file set now (``API_KEY_PATH``) is written in the
    script. Only the path: the key itself is never written.

    :param venv_python: the Python of the virtual environment that has Ombria, or None outside of one
    :param env: the environment of the installation
    :return: the text of the script
    """
    # the virtual environment is named the way its own Python names it to the framework, then the key file path
    lines = ["#!/bin/sh", "# Start Ombria on its start screen. Written by: ombria-app --install-launcher"]
    if venv_python:
        lines.append(f"export __PYVENV_LAUNCHER__={shlex.quote(venv_python)}")
    if env.get(API_KEY_PATH_ENV):
        lines.append(f"export {API_KEY_PATH_ENV}={shlex.quote(env[API_KEY_PATH_ENV])}")

    # the app runs from inside the bundle, so macOS shows it as Ombria; its output goes nowhere, the log has it all
    lines.append(f'exec "$(dirname "$0")/{BUNDLE_PYTHON}" -m ombria.app.main --start "$@" >/dev/null 2>&1')
    return "\n".join(lines) + "\n"


def install_launcher(target: Path = APP_PATH, env: Mapping[str, str] | None = None) -> Path:
    """
    Create, or create again, the application bundle of Ombria, for the Python that runs this.

    :param target: where the bundle goes, ending in ``.app``
    :param env: the environment to read the key file path from, or None for the real one
    :return: the bundle
    :raises RuntimeError: if the icon cannot be drawn
    """
    # a bundle written before is replaced as a whole
    env = os.environ if env is None else env
    if target.exists():
        shutil.rmtree(target)
    contents = target / "Contents"
    (contents / "MacOS").mkdir(parents=True)
    (contents / "Resources").mkdir()

    # what macOS reads to show the application: its name, its program and its icon
    info = {
        "CFBundleName": APP_NAME,
        "CFBundleDisplayName": APP_NAME,
        "CFBundleIdentifier": BUNDLE_ID,
        "CFBundleExecutable": APP_NAME,
        "CFBundleIconFile": APP_NAME,
        "CFBundlePackageType": "APPL",
        "CFBundleShortVersionString": _version(),
        "LSMinimumSystemVersion": "14.0",
        "NSHighResolutionCapable": True,
    }
    (contents / "Info.plist").write_bytes(plistlib.dumps(info))

    # the program and the icon
    venv_python = sys.executable if sys.prefix != sys.base_prefix else None
    program = contents / "MacOS" / APP_NAME
    program.write_text(launcher_script(venv_python, env), encoding="utf-8")
    program.chmod(0o755)
    (contents / "MacOS" / BUNDLE_PYTHON).symlink_to(gui_python())
    build_icns(ICON_SOURCE, contents / "Resources" / f"{APP_NAME}.icns")
    return target


def add_to_dock(app: Path) -> bool:
    """
    Keep an application in the Dock, unless it is there already.

    :param app: the bundle
    :return: True when it was added, False when the Dock had it
    :raises subprocess.CalledProcessError: if the Dock settings cannot be changed
    """
    # the Dock lists its applications by URL in its preferences
    url = app.resolve().as_uri() + "/"
    current = subprocess.run(
        ["defaults", "read", "com.apple.dock", "persistent-apps"], capture_output=True, text=True, check=False
    ).stdout
    if url in current:
        return False

    # add the tile and restart the Dock, which reads its preferences only when it starts
    tile = (
        "<dict><key>tile-data</key><dict><key>file-data</key><dict>"
        f"<key>_CFURLString</key><string>{escape(url)}</string><key>_CFURLStringType</key><integer>15</integer>"
        "</dict></dict></dict>"
    )
    subprocess.run(["defaults", "write", "com.apple.dock", "persistent-apps", "-array-add", tile], check=True)
    subprocess.run(["killall", "Dock"], check=True)
    return True


def _version() -> str:
    """
    Read the version of the installed package.

    :return: the version, or ``0`` when the package metadata is missing
    """
    # the metadata of the package, written by the installer
    from importlib.metadata import PackageNotFoundError, version

    try:
        return version("ombria")
    except PackageNotFoundError:
        return "0"
