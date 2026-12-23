"""
Copy the web libraries of the app (CodeMirror 6 and xterm.js) into ``src/ombria/app/static/vendor``.

The app has no build step and no network: the libraries are plain ES modules loaded through an import map, which this
script writes into ``index.html`` between two markers. Every package comes from the npm registry, its tarball is checked
against the registry's sha512 and only the module files and the licence are kept. Nothing downloaded is ever run.

Run it again to update the libraries: ``uv run python scripts/vendor_web.py``.
"""

import base64
import hashlib
import io
import json
import re
import shutil
import tarfile
import urllib.request
from pathlib import Path

REGISTRY = "https://registry.npmjs.org"
STATIC = Path(__file__).resolve().parent.parent / "src" / "ombria" / "app" / "static"
VENDOR = STATIC / "vendor"
INDEX = STATIC / "index.html"
MAP_START = "<!-- import map: written by scripts/vendor_web.py -->"
MAP_END = "<!-- end of import map -->"
USER_AGENT = "ombria-vendor"

# the packages the app imports; their dependencies are added by the script
ROOTS = (
    "@codemirror/state",
    "@codemirror/view",
    "@codemirror/commands",
    "@codemirror/language",
    "@codemirror/search",
    "@codemirror/lang-python",
    "@codemirror/lang-json",
    "@codemirror/lang-markdown",
    "@codemirror/lang-javascript",
    "@lezer/highlight",
    "@xterm/xterm",
    "@xterm/addon-fit",
)

# xterm.js ships its module and its style under lib/ and css/, not dist/
EXTRA_FILES = {"@xterm/xterm": ("css/xterm.css",)}
LICENCES = ("LICENSE", "LICENSE.md", "LICENSE.txt", "LICENCE")
IMPORT = re.compile(r"""^\s*(?:import|export)\b(?:[^'";]*?\bfrom)?\s*['"]([^'"\n]+)['"]""", re.MULTILINE)


def fetch(url: str) -> bytes:
    """
    Download one URL.

    :param url: the address
    :return: the body
    """
    # a plain request with a generic client name
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(request, timeout=60) as response:
        return response.read()


def entry_point(manifest: dict) -> str:
    """
    Find the ES module a package exposes as its main entry.

    :param manifest: the package.json of the version
    :return: the path of the module inside the package
    :raises ValueError: if the package has no ES module
    """
    # the "exports" field wins, then "module"
    exports = manifest.get("exports")
    if isinstance(exports, dict):
        main = exports.get(".", exports)
        if isinstance(main, dict):
            for key in ("import", "module", "default"):
                if isinstance(main.get(key), str) and main[key].endswith((".js", ".mjs")):
                    return main[key].removeprefix("./")
    if manifest.get("module"):
        return manifest["module"].removeprefix("./")
    raise ValueError(f"{manifest['name']} has no ES module")


def vendor_package(name: str) -> tuple[str, list[str]]:
    """
    Copy one package into the vendor folder.

    :param name: the npm name
    :return: the served path of its entry module and the names of its dependencies
    :raises ValueError: if the tarball does not match the registry's checksum
    """
    # the latest version and its checksum
    meta = json.loads(fetch(f"{REGISTRY}/{name}/latest"))
    dist = meta["dist"]
    tarball = fetch(dist["tarball"])
    algorithm, _, digest = dist["integrity"].partition("-")
    if base64.b64encode(hashlib.new(algorithm, tarball).digest()).decode() != digest:
        raise ValueError(f"{name}: the tarball does not match its checksum")

    # keep the module files next to the entry, the extra files and the licence; nothing else
    entry = entry_point(meta)
    folder = entry.rsplit("/", 1)[0] + "/" if "/" in entry else ""
    target = VENDOR / name
    shutil.rmtree(target, ignore_errors=True)
    with tarfile.open(fileobj=io.BytesIO(tarball), mode="r:gz") as archive:
        for member in archive.getmembers():
            inner = member.name.split("/", 1)[1] if "/" in member.name else member.name
            keep = (
                (
                    inner.startswith(folder)
                    and inner.endswith((".js", ".mjs"))
                    and "/" not in inner[len(folder) :]
                    and not inner.endswith(".config.js")
                )
                or inner in EXTRA_FILES.get(name, ())
                or inner in LICENCES
            )
            if not member.isfile() or not keep:
                continue
            path = target / inner
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(archive.extractfile(member).read())
    print(f"{name} {meta['version']} ({meta.get('license', '?')})")
    return f"./vendor/{name}/{entry}", list(meta.get("dependencies", {}))


def check_imports(imports: dict[str, str]) -> None:
    """
    Check that every bare import of the vendored modules is in the map, and every relative one exists.

    :param imports: the import map
    :raises ValueError: on the first import that would fail in the window
    """
    # read every module once
    for module in VENDOR.rglob("*.*js"):
        for spec in IMPORT.findall(module.read_text(encoding="utf-8")):
            if spec.startswith("."):
                if not (module.parent / spec).resolve().is_file():
                    raise ValueError(f"{module}: missing {spec}")
            elif spec not in imports:
                raise ValueError(f"{module}: {spec} is not in the import map")


def write_import_map(imports: dict[str, str]) -> None:
    """
    Write the import map into index.html, between its markers.

    :param imports: bare name to served path
    """
    # replace whatever is between the markers
    block = json.dumps({"imports": dict(sorted(imports.items()))}, indent=2)
    html = INDEX.read_text(encoding="utf-8")
    start, end = html.index(MAP_START) + len(MAP_START), html.index(MAP_END)
    html = html[:start] + f'\n<script type="importmap">\n{block}\n</script>\n' + html[end:]
    INDEX.write_text(html, encoding="utf-8")


def main() -> None:
    """
    Vendor the packages and their dependencies, then write the import map.

    :return: nothing
    """
    # walk the dependencies breadth first, each package once
    shutil.rmtree(VENDOR, ignore_errors=True)
    imports: dict[str, str] = {}
    queue = list(ROOTS)
    while queue:
        name = queue.pop(0)
        if name in imports:
            continue
        entry, dependencies = vendor_package(name)
        imports[name] = entry
        queue.extend(dependencies)

    # nothing may fail to load in the window
    check_imports(imports)
    write_import_map(imports)
    print(f"{len(imports)} packages in {VENDOR}")


if __name__ == "__main__":
    main()
