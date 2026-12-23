"""Tests for the configuration loading."""

import stat

import pytest

from ombria.config.files import (
    DEFAULT_MODEL,
    api_key_source,
    is_key_variable,
    key_path,
    load_api_key,
    load_model,
    make_private_dir,
    migrate_legacy_key,
    remove_api_key,
    save_api_key,
    without_key_variables,
    write_private_file,
)


def test_key_from_environment_wins(tmp_path):
    """The environment variable is used before the file."""
    # a file and a variable both exist
    secrets = tmp_path / "secrets"
    secrets.write_text("file-key")
    secrets.chmod(0o600)

    # the variable wins
    assert load_api_key(secrets, {"OPENROUTER_API_KEY": " env-key "}) == "env-key"


def test_key_from_file(tmp_path):
    """The key is read from the secrets file when there is no variable."""
    # a private file with a key and a trailing newline
    secrets = tmp_path / "secrets"
    secrets.write_text("file-key\n")
    secrets.chmod(0o600)

    # the key is read without the newline
    assert load_api_key(secrets, {}) == "file-key"


def test_key_from_python_file(tmp_path):
    """The key is read from a Python file selected by API_KEY_PATH."""
    # create a private Python key module
    key_module = tmp_path / "fictional_key.py"
    key_module.write_text('OPENROUTER_API_KEY = "python-key"\n')
    key_module.chmod(0o600)

    # the configured Python module supplies the key
    assert load_api_key(tmp_path / "secrets", {"API_KEY_PATH": str(key_module)}) == "python-key"


def test_missing_key_explains_what_to_do(tmp_path):
    """Without a key the error says where to put it, and never shows a key."""
    # no variable and no file
    with pytest.raises(FileNotFoundError, match="OPENROUTER_API_KEY"):
        load_api_key(tmp_path / "secrets", {})


def test_empty_file_is_an_error(tmp_path):
    """An empty secrets file is not a valid key."""
    # create an empty private file
    secrets = tmp_path / "secrets"
    secrets.write_text("\n")
    secrets.chmod(0o600)

    # reading it fails
    with pytest.raises(FileNotFoundError, match="empty"):
        load_api_key(secrets, {})


def test_file_readable_by_others_is_refused(tmp_path):
    """A key file that other users can read is refused, without printing the key."""
    # create a file readable by the group
    secrets = tmp_path / "secrets"
    secrets.write_text("super-secret")
    secrets.chmod(0o640)

    # reading it fails, and the message does not contain the key
    with pytest.raises(PermissionError) as error:
        load_api_key(secrets, {})
    assert "super-secret" not in str(error.value)


def test_model_from_environment_or_default():
    """The model comes from the environment, or from the built-in default."""
    # variable set and variable missing
    assert load_model({"OMBRIA_MODEL": "vendor/model"}) == "vendor/model"
    assert load_model({}) == DEFAULT_MODEL


FAKE_KEY = "sk-or-v1-" + "a1b2c3d4" * 4


def test_saved_key_is_private_and_can_be_read_back(tmp_path):
    """A key saved by the window is written for this user only, in a private folder, and the loader reads it."""
    # save into a folder that does not exist yet
    secrets = tmp_path / ".ombria" / "secrets"
    save_api_key(f"  {FAKE_KEY}\n", secrets)

    # the file and its folder are private, and no temporary copy is left
    assert stat.S_IMODE(secrets.stat().st_mode) == 0o600
    assert stat.S_IMODE(secrets.parent.stat().st_mode) == 0o700
    assert [item.name for item in secrets.parent.iterdir()] == ["secrets"]
    assert load_api_key(secrets, {}) == FAKE_KEY


def test_a_link_left_with_the_name_of_the_file_aside_never_receives_the_key(tmp_path):
    """A link named like the file aside is removed, and the key never reaches the file it points to."""
    # a link with the name of the file aside points to a file outside the folder
    outside = tmp_path / "outside.txt"
    outside.write_text("untouched\n")
    secrets = tmp_path / ".ombria" / "secrets"
    secrets.parent.mkdir()
    secrets.with_name("secrets.new").symlink_to(outside)

    # the key lands in the private file only, and nothing is left aside
    save_api_key(FAKE_KEY, secrets)
    assert outside.read_text() == "untouched\n"
    assert stat.S_IMODE(secrets.stat().st_mode) == 0o600
    assert [item.name for item in secrets.parent.iterdir()] == ["secrets"]
    assert load_api_key(secrets, {}) == FAKE_KEY


def test_private_folders_are_closed_up_to_the_user_folder_and_not_above(tmp_path):
    """Folders open to others are closed, from the new folder up to the user folder of Ombria, and no further."""
    # the user folder and the folder above it exist and are open to others
    above = tmp_path / "home"
    root = above / ".ombria"
    root.mkdir(parents=True)
    above.chmod(0o755)
    root.chmod(0o755)

    # every folder from the new one up to the user folder is private, the one above is left as it was
    folder = make_private_dir(root / "chats" / "abc", root=root)
    for item in (folder, folder.parent, root):
        assert stat.S_IMODE(item.stat().st_mode) == 0o700
    assert stat.S_IMODE(above.stat().st_mode) == 0o755


def test_a_private_file_replaces_an_open_one(tmp_path):
    """A file written again is private even if the old copy was readable by others."""
    # an old copy readable by everyone
    path = tmp_path / "recent.json"
    path.write_text("[]")
    path.chmod(0o644)

    # the new copy is private and holds the new text
    write_private_file(path, '["/fictional/project"]')
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert path.read_text() == '["/fictional/project"]'


@pytest.mark.parametrize("text", ["", "short", "two words " + FAKE_KEY, FAKE_KEY + "\x00", "x" * 600])
def test_text_that_is_not_a_key_is_refused_and_nothing_is_written(tmp_path, text):
    """An empty paste, a sentence or a control character is refused before anything reaches the disk."""
    # the file does not appear
    secrets = tmp_path / "secrets"
    with pytest.raises(ValueError, match="does not look like"):
        save_api_key(text, secrets)
    assert not secrets.exists()


def test_the_source_of_the_key_is_told_without_the_key(tmp_path):
    """The environment wins over the file, and a removed key leaves nothing."""
    # no key anywhere, then a saved one
    secrets = tmp_path / "secrets"
    assert api_key_source(secrets, {}) == "none"
    save_api_key(FAKE_KEY, secrets)
    assert api_key_source(secrets, {}) == "secrets"

    # the variable takes priority, and removing the file brings back "none"
    assert api_key_source(secrets, {"OPENROUTER_API_KEY": "x"}) == "environment"
    remove_api_key(secrets)
    assert api_key_source(secrets, {}) == "none"
    remove_api_key(secrets)


def test_each_provider_reads_only_its_own_key(tmp_path):
    """A provider reads its own variable and key file; the OpenRouter key file of API_KEY_PATH stays with OpenRouter."""
    # a key file for OpenAI, and variables of other providers
    keys = tmp_path / "keys"
    save_api_key("fictional-openai-0000", key_path("openai", keys))
    env = {"OPENROUTER_API_KEY": "fictional-or", "API_KEY_PATH": str(tmp_path / "missing.py")}
    assert load_api_key(key_path("openai", keys), env, ("OPENAI_API_KEY",)) == "fictional-openai-0000"
    assert load_api_key(key_path("openai", keys), {"OPENAI_API_KEY": " env "}, ("OPENAI_API_KEY",)) == "env"
    assert api_key_source(key_path("openai", keys), env, ("OPENAI_API_KEY",)) == "secrets"

    # a provider with no key anywhere names its variable in the message
    with pytest.raises(FileNotFoundError, match="MISTRAL_API_KEY"):
        load_api_key(key_path("mistral", keys), env, ("MISTRAL_API_KEY",))


def test_the_old_key_file_becomes_the_openrouter_key(tmp_path):
    """The single key file of earlier versions moves to the OpenRouter key file, and never over a newer key."""
    # an old file moves
    old, keys = tmp_path / "secrets", tmp_path / "keys"
    write_private_file(old, "fictional-old-key\n")
    migrate_legacy_key(old, keys)
    assert not old.exists() and load_api_key(key_path("openrouter", keys), {}) == "fictional-old-key"
    assert stat.S_IMODE(keys.stat().st_mode) == 0o700

    # a second old file does not replace the key saved since
    write_private_file(old, "fictional-older-key\n")
    migrate_legacy_key(old, keys)
    assert old.exists() and load_api_key(key_path("openrouter", keys), {}) == "fictional-old-key"


def test_key_variables_are_dropped_from_child_environments():
    """Every variable that holds an API key is left out; the others stay."""
    env = {"OPENROUTER_API_KEY": "a", "OPENAI_API_KEY": "b", "OMBRIA_API_KEY": "c", "api_key": "d", "PATH": "/bin"}
    assert without_key_variables(env) == {"PATH": "/bin"}
    assert is_key_variable("GEMINI_API_KEY") and not is_key_variable("API_KEY_PATH")
