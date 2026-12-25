"""Tests for the saved chats of the app: their titles, their order and the search."""

import time

import pytest

from ombria.app.chats import MAX_TITLE_CHARS, ChatStore


def conversation(*pairs):
    """
    Build a history from pairs of a question and an answer, with a tool result in between the first pair.

    :param pairs: ``(question, answer)`` pairs, in clear text
    :return: the history as the gateway keeps it
    """
    # one user message and one answer per pair; the first has a tool result that the search must not read
    history = []
    for index, (question, answer) in enumerate(pairs):
        history.append({"role": "user", "content": question})
        if index == 0:
            history.append({"role": "tool", "content": "ledger total: 4242", "tool_call_id": "call_1"})
        history.append({"role": "assistant", "content": answer})
    return history


@pytest.fixture
def store(tmp_path):
    """
    Create a store with two chats, the older one first.

    :param tmp_path: temporary folder
    :return: the store
    """
    # two chats about different things, saved a moment apart so their order is known
    chats = ChatStore(tmp_path / "chats")
    chats.save("20261201-100000", conversation(("Plan the trip to Lisbon", "Book the train first.")), [])
    time.sleep(0.01)
    chats.save("20261202-100000", conversation(("Fix the invoice template", "Use a table.")), [])
    return chats


def test_rename_sets_a_clean_title_and_keeps_the_order(store):
    """A new title is one line, as short as a title can be, and does not move the chat in the list."""
    # the older chat is renamed with blanks and newlines, and still comes second
    order = [chat["id"] for chat in store.summaries()]
    store.rename("20261201-100000", "  Holiday \n plan  ")
    assert store.load("20261201-100000")["title"] == "Holiday plan"
    assert [chat["id"] for chat in store.summaries()] == order

    # a long title is cut, and an empty one is refused
    store.rename("20261201-100000", "x" * 200)
    assert len(store.load("20261201-100000")["title"]) == MAX_TITLE_CHARS
    with pytest.raises(ValueError):
        store.rename("20261201-100000", "   ")
