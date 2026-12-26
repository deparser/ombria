"""Load the configuration and the API key. The key never leaves this module except as a return value."""

import ast
import os
import shutil
import stat
from collections.abc import Mapping, Sequence
from pathlib import Path

CONFIG_DIR = Path.home() / ".ombria"

# One key file per provider, named after it. The single key file of earlier versions held the OpenRouter key.
KEYS_DIR = CONFIG_DIR / "keys"
SECRETS_PATH = CONFIG_DIR / "secrets"
USER_CONFIG_PATH = CONFIG_DIR / "config.toml"
API_KEY_ENV = "OPENROUTER_API_KEY"
MODEL_ENV = "OMBRIA_MODEL"
DEFAULT_MODEL = "anthropic/claude-sonnet-5.5"
API_KEY_PATH_ENV = "API_KEY_PATH"


def _read_private_file(path: Path, variable: str = API_KEY_ENV) -> str:
    """
    Read a private key file after verifying its permissions.

    :param path: path of the file
    :param variable: the environment variable that can hold the key instead, named when the file is missing
    :return: stripped file contents
    :raises PermissionError: if the file is readable by group or others
    :raises FileNotFoundError: if the file is missing or empty
    """
    # refuse to read missing or overly permissive key files
    if not path.exists():
        hint = f", or set {variable}" if variable else ""
        raise FileNotFoundError(f"No API key found: add it in Settings{hint}")
    if stat.S_IMODE(path.stat().st_mode) & 0o077:
        raise PermissionError(f"{path} is readable by other users: run chmod 600 on it")

    # read the contents and reject an empty file
    contents = path.read_text(encoding="utf-8").strip()
    if not contents:
        raise FileNotFoundError(f"{path} is empty")
    return contents


def _assigned_string(path: Path, variable_name: str) -> str:
    """
    Read a string assignment without executing a Python file.

    :param path: Python file to inspect
    :param variable_name: assigned variable to retrieve
    :return: assigned string value
    :raises FileNotFoundError: if the file or assignment is missing
    :raises ValueError: if the assignment is not a string
    """
    # read the private module and parse it as Python
    _read_private_file(path)
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))

    # find a top-level assignment for the requested variable
    for node in tree.body:
        targets = (
            node.targets if isinstance(node, ast.Assign) else [node.target] if isinstance(node, ast.AnnAssign) else []
        )
        if any(isinstance(target, ast.Name) and target.id == variable_name for target in targets):
            value_node = node.value
            if isinstance(value_node, ast.Constant) and isinstance(value_node.value, str):
                return value_node.value.strip()
            raise ValueError(f"{path} sets {variable_name} to a non-string value")
    raise FileNotFoundError(f"{path} does not define {variable_name}")


def _default_api_key_path(env: Mapping[str, str]) -> Path | None:
    """
    Resolve the configured API key path.

    :param env: environment variables
    :return: configured path, or None when no path is configured
    """
    # only the environment names a key file; there is no file inside the project that is read by default
    if env.get(API_KEY_PATH_ENV):
        return Path(env[API_KEY_PATH_ENV]).expanduser()
    return None


def move_to_trash(entry: Path) -> Path:
    """
    Move a file or a folder to the Trash of the user, so it can still be recovered.

    :param entry: the file or folder
    :return: where it is now
    """
    # moved, never removed; a name already in the Trash gets a number, so nothing there is replaced
    trash = Path.home() / ".Trash"
    trash.mkdir(exist_ok=True)
    target = trash / entry.name
    counter = 1
    while target.exists() or target.is_symlink():
        target = trash / f"{entry.stem} {counter}{entry.suffix}"
        counter += 1
    shutil.move(str(entry), str(target))
    return target


def private_paths(env: Mapping[str, str] | None = None) -> list[Path]:
    """
    List the paths of this program that the model must never read, even inside an open folder: the user folder of
    Ombria (key, settings, logs) and the key file named by ``API_KEY_PATH``.

    :param env: environment variables, or None to use the real environment
    :return: the paths, resolved
    """
    # the user folder always, and the configured key file when there is one
    env = os.environ if env is None else env
    paths = [CONFIG_DIR]
    configured = _default_api_key_path(env)
    if configured is not None:
        paths.append(configured)
    return [path.resolve() for path in paths]


def _load_configured_key(path: Path) -> str:
    """
    Load a key from a text or Python file.

    :param path: key file path
    :return: configured API key
    :raises FileNotFoundError: if a Python key assignment is missing
    """
    # Python files expose OPENROUTER_API_KEY; other files contain only the key
    if path.suffix == ".py":
        key = _assigned_string(path, API_KEY_ENV)
        if not key:
            raise FileNotFoundError(f"{path} does not contain {API_KEY_ENV}")
        return key
    return _read_private_file(path)


def key_path(provider_id: str, keys_dir: Path = KEYS_DIR) -> Path:
    """
    Return the key file of a provider.

    :param provider_id: the identifier of the provider, which is also the name of the file
    :param keys_dir: the folder of the key files
    :return: the path of its key file, which may not exist
    """
    # one file per provider, in a folder only this user can open
    return keys_dir / provider_id


def migrate_legacy_key(secrets_path: Path = SECRETS_PATH, keys_dir: Path = KEYS_DIR) -> None:
    """
    Move the single key file of earlier versions to the key file of OpenRouter, the only provider they knew.

    :param secrets_path: the old key file
    :param keys_dir: the folder of the key files
    :return: nothing
    """
    # move it only when there is an old file and no new one, so a key saved since is never replaced
    target = key_path("openrouter", keys_dir)
    if secrets_path.is_file() and not target.exists():
        make_private_dir(keys_dir, keys_dir.parent)
        os.replace(secrets_path, target)


def _environment_key(env: Mapping[str, str], key_env: Sequence[str]) -> str:
    """
    Find the key of a provider in its environment variables.

    :param env: environment variables
    :param key_env: the variables of the provider, in order
    :return: the first one set, stripped, or an empty text
    """
    # the first variable that holds something
    for name in key_env:
        if env.get(name, "").strip():
            return env[name].strip()
    return ""


def load_api_key(
    secrets_path: Path = SECRETS_PATH, env: Mapping[str, str] | None = None, key_env: Sequence[str] = (API_KEY_ENV,)
) -> str:
    """
    Read the API key of a provider from its environment variables, or from its key file.

    The key file must contain only the key and must not be readable by other users. The file named by
    ``API_KEY_PATH`` holds an OpenRouter key, so it is read only for a provider that reads ``OPENROUTER_API_KEY``.

    :param secrets_path: the key file of the provider
    :param env: environment variables, or None to use the real environment
    :param key_env: the environment variables that may hold the key of the provider
    :return: the API key
    :raises FileNotFoundError: if no key is configured
    :raises PermissionError: if the key file is readable by group or others
    """
    # prefer the environment variables of the provider
    env = os.environ if env is None else env
    key = _environment_key(env, key_env)
    if key:
        return key

    # use a configured Python or text key file, which holds an OpenRouter key
    configured_path = _default_api_key_path(env)
    if configured_path is not None and API_KEY_ENV in key_env:
        return _load_configured_key(configured_path)

    # fall back to the key file of the provider
    return _read_private_file(secrets_path, key_env[0] if key_env else "")


# A key is one token: no blanks, and a length that rules out a typo.
MIN_API_KEY_CHARS = 8
MAX_API_KEY_CHARS = 500


def api_key_source(
    secrets_path: Path = SECRETS_PATH, env: Mapping[str, str] | None = None, key_env: Sequence[str] = (API_KEY_ENV,)
) -> str:
    """
    Tell where the API key of a provider comes from, without returning it.

    The sources are tried in the order ``load_api_key`` uses.

    :param secrets_path: the key file of the provider
    :param env: environment variables, or None to use the real environment
    :param key_env: the environment variables that may hold the key of the provider
    :return: ``environment``, ``key file`` (the file named by ``API_KEY_PATH``), ``secrets`` or ``none``
    """
    # the same order as the loader: the environment, a configured file, then the key file of the provider
    env = os.environ if env is None else env
    if _environment_key(env, key_env):
        return "environment"
    configured_path = _default_api_key_path(env)
    if configured_path is not None and API_KEY_ENV in key_env:
        return "key file" if configured_path.is_file() else "none"
    return "secrets" if secrets_path.is_file() and secrets_path.stat().st_size > 0 else "none"


def is_key_variable(name: str) -> bool:
    """
    Tell whether an environment variable holds an API key, by its name.

    :param name: the name of the variable
    :return: True for ``API_KEY`` and every name that ends in ``_API_KEY``
    """
    # the names every provider uses for its key
    upper = name.upper()
    return upper == "API_KEY" or upper.endswith("_API_KEY")


def without_key_variables(env: Mapping[str, str]) -> dict[str, str]:
    """
    Copy an environment without the variables that hold API keys, for a program started by the user or by Ombria.

    :param env: the environment
    :return: a copy without them
    """
    # keep every other variable as it is
    return {name: value for name, value in env.items() if not is_key_variable(name)}


def make_private_dir(folder: Path, root: Path = CONFIG_DIR) -> Path:
    """
    Create a folder that only this user can open, and close it if it exists already.

    ``Path.mkdir`` gives the parents it creates the default permissions, so the parents inside ``root`` are closed one
    by one, ``root`` included; the folders above it are not touched.

    :param folder: the folder to create or close
    :param root: the user folder of Ombria
    :return: the folder
    """
    # create what is missing, then close the folder and each of its parents up to the user folder of Ombria
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    closing = [folder]
    if root in folder.parents:
        closing += [parent for parent in folder.parents if parent == root or root in parent.parents]
    for item in closing:
        os.chmod(item, 0o700)
    return folder


def write_private_file(path: Path, text: str) -> None:
    """
    Write a whole file that only this user can read: a new file aside, then moved in place.

    The file aside is always created new and never through a link, so a file or a link left with its name cannot
    receive the text, and a failure never leaves half a file.

    :param path: the file
    :param text: its whole content
    :return: nothing
    """
    # a private folder, and nothing left with the name of the file aside
    make_private_dir(path.parent)
    temporary = path.with_name(f"{path.name}.new")
    temporary.unlink(missing_ok=True)

    # created new with its final permissions before any byte is written; a link put there meanwhile is refused
    descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            handle.write(text)
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def save_api_key(key: str, secrets_path: Path = SECRETS_PATH) -> None:
    """
    Save the API key in the secrets file, readable only by this user.

    The file is written aside and moved in place, so a failure never leaves a half written key.

    :param key: the key the user typed or pasted
    :param secrets_path: path of the secrets file
    :return: nothing
    :raises ValueError: if the text does not look like a key
    """
    # one token of a sensible length: a pasted sentence or a key cut in half is caught here, not by a 401
    key = key.strip()
    if not MIN_API_KEY_CHARS <= len(key) <= MAX_API_KEY_CHARS or any(
        char.isspace() or not char.isprintable() for char in key
    ):
        raise ValueError("That does not look like an API key: paste the whole key, without spaces")

    # a private file in a private folder
    write_private_file(secrets_path, key + "\n")


def remove_api_key(secrets_path: Path = SECRETS_PATH) -> None:
    """
    Delete the secrets file, so the key saved by the window is gone.

    :param secrets_path: path of the secrets file
    :return: nothing
    """
    # nothing to do when there is no file
    secrets_path.unlink(missing_ok=True)


def load_model(env: Mapping[str, str] | None = None) -> str:
    """
    Return the default model name.

    :param env: environment variables, or None to use the real environment
    :return: the model name from ``OMBRIA_MODEL``, or the built-in default
    """
    # read the environment variable and fall back to the default
    env = os.environ if env is None else env
    return env.get(MODEL_ENV) or DEFAULT_MODEL
