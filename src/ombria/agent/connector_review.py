"""Read the code of a Python connector and point at what the user should check before letting the model use it.

A connector runs outside the sandbox with the rights of the user, and the model chooses its arguments. Most of the
dangerous patterns are visible in the code without running it: a shell, code built at run time, files written or
deleted, a key written in the code, output printed into the protocol. This check reads the syntax tree only: it never
imports or runs the file. It cannot prove a connector safe; it finds what is worth a look.
"""

import ast
import re
from pathlib import Path

# calls that run a command through a shell, whatever their arguments
SHELL_CALLS = frozenset({"os.system", "os.popen", "subprocess.getoutput", "subprocess.getstatusoutput"})

# calls that run code, or import a module, chosen while the connector runs
CODE_CALLS = frozenset({"eval", "exec", "compile", "__import__", "importlib.import_module"})

# calls that read data which can run code when it is loaded
PICKLE_CALLS = frozenset({"pickle.load", "pickle.loads", "marshal.load", "marshal.loads", "shelve.open"})

# calls that write, move or delete files; for the methods of a path the last part of the name is enough, except
# rename and replace, which strings have too (os.rename and os.replace are in the list)
WRITE_CALLS = frozenset(
    {"os.remove", "os.unlink", "os.rmdir", "os.rename", "os.replace", "os.makedirs", "os.mkdir"}
    | {"shutil.rmtree", "shutil.move", "shutil.copy", "shutil.copy2", "shutil.copyfile", "shutil.copytree"}
)
WRITE_METHODS = frozenset({"write_text", "write_bytes", "unlink", "rmdir", "touch", "mkdir"})

# keys that services print in a form of their own, and names of variables that usually hold a secret
KEY_SHAPES = re.compile(
    r"sk-[A-Za-z0-9_-]{20,}|ghp_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}|AKIA[0-9A-Z]{16}|xox[abposr]-[A-Za-z0-9-]{10,}"
    r"|AIza[0-9A-Za-z_-]{30,}|-----BEGIN [A-Z ]*PRIVATE KEY-----"
)
SECRET_NAMES = re.compile(r"key|token|secret|password|passwd|credential", re.IGNORECASE)
MIN_SECRET_CHARS = 12


def _call_name(node: ast.Call) -> str:
    """
    Write the name of the function a call uses, as it is written: ``os.system``, ``eval``, ``path.write_text``.

    :param node: the call
    :return: the dotted name, or an empty text when the function is not a plain name
    """
    # follow the attributes down to a name
    parts = []
    target = node.func
    while isinstance(target, ast.Attribute):
        parts.append(target.attr)
        target = target.value
    if not isinstance(target, ast.Name):
        return "." + ".".join(reversed(parts)) if parts else ""
    parts.append(target.id)
    return ".".join(reversed(parts))


def _opens_for_writing(node: ast.Call) -> bool:
    """
    Tell whether a call to ``open`` asks for a mode that writes.

    :param node: a call to ``open`` or to the ``open`` method of a path
    :return: True when the mode is written and has w, a, x or +
    """
    # the mode is the second argument of open, the first of Path.open, or the keyword
    mode = next((keyword.value for keyword in node.keywords if keyword.arg == "mode"), None)
    if mode is None:
        position = 1 if isinstance(node.func, ast.Name) else 0
        mode = node.args[position] if len(node.args) > position else None
    return isinstance(mode, ast.Constant) and isinstance(mode.value, str) and bool(set(mode.value) & set("wax+"))


def _lines(numbers: list[int]) -> str:
    """
    Write a list of line numbers for a sentence.

    :param numbers: the line numbers
    :return: ``line 4`` or ``lines 4, 9, 12``
    """
    # a few numbers are enough to find them
    unique = sorted(set(numbers))
    shown = ", ".join(str(number) for number in unique[:6]) + (", …" if len(unique) > 6 else "")
    return f"line {shown}" if len(unique) == 1 else f"lines {shown}"


def review_script(path: Path) -> list[str]:
    """
    Read a Python connector and list what to check, one short sentence per kind of finding, with its lines.

    :param path: the file
    :return: the sentences; empty when nothing was found
    """
    # a file that cannot be read or parsed is a finding of its own
    try:
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=path.name)
    except (OSError, UnicodeDecodeError):
        return [f"{path.name} cannot be read"]
    except SyntaxError as error:
        return [f"{path.name} is not valid Python (line {error.lineno}): fix it before adding it"]

    # walk every node once, and file each finding under its kind
    found: dict[str, list[int]] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            name = _call_name(node)
            last = name.rsplit(".", 1)[-1]
            shell = any(
                keyword.arg == "shell" and not (isinstance(keyword.value, ast.Constant) and not keyword.value.value)
                for keyword in node.keywords
            )
            if shell or name in SHELL_CALLS:
                found.setdefault("shell", []).append(node.lineno)
            if name in CODE_CALLS:
                found.setdefault("code", []).append(node.lineno)
            if name in PICKLE_CALLS:
                found.setdefault("pickle", []).append(node.lineno)
            if name in WRITE_CALLS or (name.count(".") and last in WRITE_METHODS and not name.startswith("os.path")):
                found.setdefault("write", []).append(node.lineno)
            opens = name in ("open", "io.open") or (name.endswith(".open") and name not in ("shelve.open", "os.open"))
            if opens and _opens_for_writing(node):
                found.setdefault("write", []).append(node.lineno)
            if name == "print" and not any(keyword.arg == "file" for keyword in node.keywords):
                found.setdefault("print", []).append(node.lineno)

        # a key in the code: a known shape anywhere, or a long text given to a name that sounds like a secret
        if isinstance(node, ast.Constant) and isinstance(node.value, str) and KEY_SHAPES.search(node.value):
            found.setdefault("secret", []).append(node.lineno)
        if isinstance(node, ast.Assign | ast.AnnAssign) and isinstance(node.value, ast.Constant):
            value = node.value.value
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            names = [target.id for target in targets if isinstance(target, ast.Name)]
            if (
                isinstance(value, str)
                and len(value) >= MIN_SECRET_CHARS
                and " " not in value
                and "/" not in value
                and any(SECRET_NAMES.search(name) for name in names)
            ):
                found.setdefault("secret", []).append(node.lineno)

    # one sentence per kind, in order of danger
    sentences = {
        "shell": "runs a shell: a text from the model could become a command",
        "code": "runs code or imports a module chosen while it runs",
        "pickle": "loads pickled data, which can run code",
        "secret": "has a key or a password in the code: keep it in a hidden file such as service.key",
        "write": "writes, moves or deletes files: the action that does it must ask first",
        "print": "prints to the output that carries the protocol: return the text from the action instead",
    }
    return [f"{_lines(found[kind])}: {text}" for kind, text in sentences.items() if kind in found]
