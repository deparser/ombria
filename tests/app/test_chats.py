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


def test_rename_keeps_the_archive_flag_and_the_messages(store):
    """Renaming changes nothing but the title."""
    # archive first, then rename: the chat stays archived with its history
    store.set_archived("20261201-100000", True)
    store.rename("20261201-100000", "Holiday")
    data = store.load("20261201-100000")
    assert data["archived"] is True and data["title"] == "Holiday"
    assert [item["role"] for item in data["history"]] == ["user", "tool", "assistant"]


def test_a_missing_chat_cannot_be_renamed(store):
    """There is nothing to rename when the chat does not exist or the id is not one of ours."""
    with pytest.raises(ValueError):
        store.rename("20250101-000000", "Title")
    with pytest.raises(ValueError):
        store.rename("../outside", "Title")


def test_search_finds_titles_and_messages_ignoring_case(store):
    """A search looks at the title and at what the user and the model wrote."""
    # a word of a question, a word of an answer, and a word of a title that was renamed
    assert [chat["title"] for chat in store.summaries("LISBON")] == ["Plan the trip to Lisbon"]
    assert [chat["title"] for chat in store.summaries("use a table")] == ["Fix the invoice template"]
    store.rename("20261201-100000", "Holiday")
    assert [chat["title"] for chat in store.summaries("holiday")] == ["Holiday"]


def test_search_ignores_tool_results_and_an_empty_search_lists_everything(store):
    """The results of tools are not searched, and no text means no filter."""
    # the number only appears in a tool result
    assert store.summaries("4242") == []
    assert len(store.summaries("")) == len(store.summaries("   ")) == 2
    assert store.summaries("nothing like this") == []
