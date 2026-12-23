"""Tests for the session store."""

import os
import stat
import time

import pytest

from ombria.masking.session import SessionStore, purge_stale


def test_next_placeholder_counts_per_label():
    """Placeholders are numbered separately for each label."""
    # register two values with different labels
    store = SessionStore("s1")
    store.add("PERSON|a", "<PERSON_1>", "Anna Verdi")
    store.add("IBAN|b", "<IBAN_1>", "IT00")

    # the next number depends on the label
    assert store.next_placeholder("PERSON") == "<PERSON_2>"
    assert store.next_placeholder("IBAN") == "<IBAN_2>"
    assert store.next_placeholder("EMAIL") == "<EMAIL_1>"


def test_save_and_load_round_trip(tmp_path):
    """A saved session can be loaded again by id."""
    # save a mapping
    store = SessionStore("s1", tmp_path)
    store.add("PERSON|anna verdi", "<PERSON_1>", "Anna Verdi")
    store.save()

    # load it with a new store
    loaded = SessionStore("s1", tmp_path)
    assert loaded.placeholders == {"<PERSON_1>": "Anna Verdi"}
    assert loaded.keys == {"PERSON|anna verdi": "<PERSON_1>"}


def test_file_is_private_to_the_owner(tmp_path):
    """The session file and its folder are not readable by other users."""
    # save a session in a new folder
    folder = tmp_path / "temp"
    store = SessionStore("s1", folder)
    store.save()

    # check the permissions
    assert stat.S_IMODE(os.stat(store.path).st_mode) == 0o600
    assert stat.S_IMODE(os.stat(folder).st_mode) == 0o700


def test_delete_removes_file_and_memory(tmp_path):
    """Deleting a session clears the memory and the file."""
    # save then delete
    store = SessionStore("s1", tmp_path)
    store.add("PERSON|x", "<PERSON_1>", "X")
    store.save()
    store.delete()

    # nothing is left
    assert not store.path.exists()
    assert store.placeholders == {}


@pytest.mark.parametrize("session_id", ["../evil", "a/b", "", "a b"])
def test_unsafe_session_id_is_rejected(session_id, tmp_path):
    """Session ids that could escape the folder are refused."""
    # building the store must fail
    with pytest.raises(ValueError):
        SessionStore(session_id, tmp_path)


def test_in_memory_store_writes_nothing(tmp_path):
    """A store without a folder never touches the disk."""
    # save an in-memory store
    store = SessionStore("s1")
    store.add("PERSON|x", "<PERSON_1>", "X")
    store.save()

    # there is no path and nothing was written
    assert store.path is None
    assert list(tmp_path.iterdir()) == []


def test_purge_stale_removes_only_old_files(tmp_path):
    """Only files older than the limit are removed."""
    # create an old file and a new file
    old = SessionStore("old", tmp_path)
    old.save()
    SessionStore("new", tmp_path).save()
    long_ago = time.time() - 10_000
    os.utime(old.path, (long_ago, long_ago))

    # purge the files older than one hour
    assert purge_stale(tmp_path, 3600) == 1
    assert not old.path.exists()
    assert (tmp_path / "new.json").exists()


def test_purge_stale_ignores_missing_folder(tmp_path):
    """A missing folder is not an error."""
    # nothing to purge
    assert purge_stale(tmp_path / "missing", 3600) == 0
