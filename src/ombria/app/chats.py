"""
Saved conversations of the app: one JSON file per chat, on this computer only.

A chat holds the history in clear text (the real values), so it can be resumed with the right names, and the events the
window drew, so it can be shown again. The files are private to the user (mode 0600) and live under ``~/.ombria``,
next to the settings; nothing here is ever sent anywhere.
"""

import hashlib
import json
import os
import re
import tempfile
import time
from pathlib import Path
from typing import Any

from ombria.config.files import make_private_dir

CHATS_DIR = Path.home() / ".ombria" / "chats"
ID_PATTERN = re.compile(r"^\d{8}-\d{6}(-\d+)?$")
MAX_TITLE_CHARS = 60


def project_folder(root: Path, base: Path = CHATS_DIR) -> Path:
    """
    Find the folder of the chats of one project.

    :param root: the working folder of the project
    :param base: where all the chats live
    :return: a folder named after a hash of the project path, so two projects never share chats
    """
    # a short hash keeps the name safe and stable
    return base / hashlib.sha256(str(root).encode("utf-8")).hexdigest()[:16]


def _contains(data: dict[str, Any], query: str) -> bool:
    """
    Tell whether a saved chat has a text in its title or in a message of the user or of the model.

    :param data: the saved chat
    :param query: the text, in any case; empty matches every chat
    :return: True if the text is found
    """
    # tool results are not searched: they are long, and the answers already say what they found
    needle = query.strip().casefold()
    if not needle:
        return True
    texts = [data["title"]] + [str(item.get("content") or "") for item in data["history"] if item.get("role") != "tool"]
    return any(needle in text.casefold() for text in texts)


class ChatStore:
    """
    The chats of one project, one file each.

    :ivar folder: where the files are
    """

    def __init__(self, folder: Path) -> None:
        """
        Use a folder; it is created when the first chat is saved.

        :param folder: the folder of the project's chats
        :return: nothing
        """
        # nothing is written yet
        self.folder = folder

    def new_id(self) -> str:
        """
        Make the id of a new chat from the clock.

        :return: an id such as ``20261219-203000``, unique in the folder
        """
        # add a counter when two chats start in the same second
        base = time.strftime("%Y%m%d-%H%M%S")
        chat_id, count = base, 1
        while self._path(chat_id).exists():
            chat_id, count = f"{base}-{count}", count + 1
        return chat_id

    def save(
        self,
        chat_id: str,
        history: list[dict[str, Any]],
        events: list[dict[str, Any]],
        archived: bool = False,
        title: str | None = None,
    ) -> None:
        """
        Write a chat, keeping its title and creation time when it already exists.

        :param chat_id: the chat
        :param history: the conversation in clear text, as the gateway holds it
        :param events: what the window drew, to draw it again
        :param archived: whether the chat is archived
        :param title: the title, or None to keep the saved one or take it from the first message
        :return: nothing
        """
        # the title comes from the first message of the user, once
        old = self._read(chat_id) or {}
        first = next((item["content"] for item in history if item.get("role") == "user"), "")
        chosen = title or old.get("title") or " ".join(str(first).split())[:MAX_TITLE_CHARS] or "New chat"
        data = {
            "id": chat_id,
            "title": chosen,
            "created": old.get("created", time.time()),
            "updated": time.time(),
            "archived": archived,
            "history": history,
            "events": events,
        }

        # write to a temporary file and rename it, so a crash never leaves half a chat
        make_private_dir(self.folder)
        handle, temporary = tempfile.mkstemp(dir=self.folder, suffix=".tmp")
        with os.fdopen(handle, "w", encoding="utf-8") as stream:
            json.dump(data, stream, ensure_ascii=False)
        os.chmod(temporary, 0o600)
        os.replace(temporary, self._path(chat_id))

    def summaries(self, query: str = "") -> list[dict[str, Any]]:
        """
        List the saved chats, the most recent first.

        :param query: a text to look for, in the title and in the messages, ignoring case; empty lists every chat
        :return: ``id``, ``title``, ``updated``, ``archived`` and ``messages`` of each chat
        """
        # read each file once; a broken one is skipped, and a search keeps only the chats that contain the text
        chats = []
        for path in sorted(self.folder.glob("*.json")) if self.folder.is_dir() else []:
            data = self._read(path.stem)
            if data and _contains(data, query):
                chats.append(
                    {
                        "id": data["id"],
                        "title": data["title"],
                        "updated": data["updated"],
                        "archived": data.get("archived", False),
                        "messages": sum(1 for item in data["history"] if item.get("role") == "user"),
                    }
                )
        return sorted(chats, key=lambda chat: chat["updated"], reverse=True)

    def load(self, chat_id: str) -> dict[str, Any]:
        """
        Read a chat.

        :param chat_id: the chat
        :return: the saved data, with ``history`` and ``events``
        :raises ValueError: if there is no such chat
        """
        # an id that is not one of ours never reaches the file system
        data = self._read(chat_id)
        if data is None:
            raise ValueError("this chat does not exist any more")
        return data

    def set_archived(self, chat_id: str, archived: bool) -> None:
        """
        Archive or restore a chat.

        :param chat_id: the chat
        :param archived: true to archive
        :return: nothing
        :raises ValueError: if there is no such chat
        """
        # rewrite the file with the new flag, keeping the date of the last message
        data = self.load(chat_id)
        updated = data["updated"]
        self.save(chat_id, data["history"], data["events"], archived)
        self._touch(chat_id, updated)

    def rename(self, chat_id: str, title: str) -> None:
        """
        Give a chat a new title.

        :param chat_id: the chat
        :param title: the new title; blanks are squeezed and it is cut to ``MAX_TITLE_CHARS``
        :return: nothing
        :raises ValueError: if the title is empty or there is no such chat
        """
        # a title is one line; the chat keeps the date of its last message
        title = " ".join(title.split())[:MAX_TITLE_CHARS]
        if not title:
            raise ValueError("a chat needs a title")
        data = self.load(chat_id)
        updated = data["updated"]
        self.save(chat_id, data["history"], data["events"], data.get("archived", False), title)
        self._touch(chat_id, updated)

    def delete(self, chat_id: str) -> None:
        """
        Delete a chat file for good.

        :param chat_id: the chat
        :return: nothing
        :raises ValueError: if the id is not valid
        """
        # a missing file is already deleted
        self._path(chat_id).unlink(missing_ok=True)

    def _path(self, chat_id: str) -> Path:
        """
        Build the path of a chat, refusing ids that could point elsewhere.

        :param chat_id: the chat
        :return: the file
        :raises ValueError: if the id is not one we create
        """
        # only our own ids: digits and dashes
        if not ID_PATTERN.match(chat_id):
            raise ValueError("not a chat id")
        return self.folder / f"{chat_id}.json"

    def _read(self, chat_id: str) -> dict[str, Any] | None:
        """
        Read one file, or nothing if it is missing or broken.

        :param chat_id: the chat
        :return: the data, or None
        """
        # a broken file is ignored, never an error for the whole list
        try:
            data = json.loads(self._path(chat_id).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        return (
            data if isinstance(data, dict) and {"id", "title", "history", "events", "updated"} <= data.keys() else None
        )

    def _touch(self, chat_id: str, updated: float) -> None:
        """
        Put back the date of the last message after a change that is not a message.

        :param chat_id: the chat
        :param updated: the date to keep
        :return: nothing
        """
        # archiving must not move a chat to the top of the list
        data = self.load(chat_id)
        data["updated"] = updated
        self._path(chat_id).write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        os.chmod(self._path(chat_id), 0o600)
