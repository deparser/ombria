"""Talk to a model provider. Everything sent is masked first, and everything received is unmasked."""

import functools
import itertools
import json
import logging
import threading
import time
import uuid
from collections.abc import Callable
from datetime import datetime
from typing import Any

import openai

from ombria.agent.providers import DEFAULT_PROVIDER, Provider, SetupError, shape_request
from ombria.agent.tools import ToolBox, parse_arguments
from ombria.masking.masker import Masker, missing_detectors_message

# The model does not know it is talking about masked data, so we tell it. The example avoids a real placeholder.
SYSTEM_PROMPT = (
    "Some private values in the conversation are replaced by placeholders written in angle brackets, made of a "
    "label and a number. Treat each placeholder as the value it stands for, and write it exactly as given, "
    "including the brackets, whenever you refer to that value. Never invent new placeholders."
)

# The model does not know the date, and many tasks need it. Only the day is told, never the time, so the system prompt
# stays the same all day and the provider can keep it in its cache. The names are fixed, not those of the locale.
WEEKDAYS = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")

# how the instructions of the project are introduced; they are written by the user for this folder
INSTRUCTIONS_HEADER = "Instructions of this project, written by the user. Follow them when they apply to the request:"

MAX_TOOL_ITERATIONS = 10

# how many times the user can allow another batch of tool rounds for one message
MAX_EXTENSIONS = 4

# a conversation bigger than this many prompt tokens is summarized before the next message
COMPACT_AT_TOKENS = 60_000

# when the model's context limit is known, the conversation is summarized before it uses this part of it
COMPACT_AT_FRACTION = 0.7

# the last user turns that are kept word for word when the older ones are summarized
KEEP_RECENT_TURNS = 2

# a long result of a tool is cut to this many characters in the text that is summarized
SUMMARY_TOOL_CHARS = 1500

# the request for the summary; the placeholders must be kept as they are
SUMMARY_REQUEST = (
    "Summarize the conversation below so it can continue from the summary alone. Keep: what the user wants, what "
    "was found and done, the files involved, decisions, and anything still open. Keep placeholders such as "
    "<PERSON_1> exactly as written. Write plain text, at most 400 words, with no preamble."
)

# how the summary is introduced when it replaces the older messages
SUMMARY_HEADER = "Summary of the earlier part of this conversation:\n\n"
REPEAT_LIMIT = 2
EMPTY_ANSWER_NUDGE = "Your last reply was empty. Answer the user now, in plain text, with what you know."

# History key that marks a tool result made of level 4 files: only secrets are masked in it. Never sent.
SECRETS_ONLY_KEY = "secrets_only"

# History key that ties a tool result to its pictures. They stay in memory: a saved chat does not have them.
PICTURE_KEY = "picture"

# a tool result can only be a text for most services, so its pictures come right after it, with these words
PICTURES_NOTE = "The pictures of the tool results above, in the same order."
PICTURE_REFUSED_NOTE = "\n[the pictures were not sent: this model cannot see them]"
PICTURE_GONE_NOTE = "\n[the pictures are no longer here: read the file again to see them]"

# how a service says that a model takes no pictures, or not this one
PICTURE_REFUSALS = frozenset({400, 404, 413, 415, 422})
TOO_LARGE = 413

# how many characters of pictures a request may carry: services refuse one of about 30 millions
MAX_PICTURE_CHARS = 20_000_000


# Logger of the gateway: events and durations only, never a message.
log = logging.getLogger(__name__)


def _wire_messages(messages: list[dict[str, Any]], pictures: bool) -> list[dict[str, Any]]:
    """
    Write the messages in the form every service takes: the pictures of the tool results follow them, in one message.

    :param messages: the masked messages, with the pictures beside their results
    :param pictures: false to leave the pictures out and say so to the model
    :return: the messages to send
    """
    wire: list[dict[str, Any]] = []
    waiting: list[dict[str, Any]] = []
    for message in [*messages, None]:
        # the results of one round stay together, right after the calls
        if waiting and (message is None or message["role"] != "tool"):
            wire.append({"role": "user", "content": [{"type": "text", "text": PICTURES_NOTE}, *waiting]})
            waiting = []
        if message is None:
            break
        plain = {key: value for key, value in message.items() if key != PICTURE_KEY}
        if PICTURE_KEY in message and pictures:
            waiting += [{"type": "image_url", "image_url": {"url": picture}} for picture in message[PICTURE_KEY]]
        elif PICTURE_KEY in message:
            plain["content"] += PICTURE_REFUSED_NOTE
        wire.append(plain)
    return wire


def date_line(now: datetime) -> str:
    """
    Tell the model which day it is, with the offset of the time zone.

    :param now: the current time, with its time zone
    :return: for example ``Today is Wednesday 2026-12-23 (time zone UTC+01:00).``
    """
    # the offset is written with a colon, as people read it
    offset = now.strftime("%z")
    return f"Today is {WEEKDAYS[now.weekday()]} {now:%Y-%m-%d} (time zone UTC{offset[:3]}:{offset[3:]})."


# how often a model call checks whether the user pressed Stop
CANCEL_POLL_SECONDS = 0.05


class TurnCancelled(Exception):
    """The user stopped the turn."""


class Gateway:
    """
    Keep a conversation with a model, masking everything that leaves and unmasking everything that comes back.

    The history is kept in clear text in memory, and masked again at every turn. Masking is deterministic inside a
    session, so each turn sends the same masked history.

    :ivar masker: the masker of the session
    :ivar client: an OpenAI-compatible client
    :ivar provider: the service the requests go to; its preset shapes them
    :ivar model: the model name, as the provider writes it
    :ivar effort: reasoning effort (low, medium, high), or None for the model default
    :ivar sort: the OpenRouter order of providers, or None for the default; other services ignore it
    :ivar tools: the tools the model may call, or None for a plain chat
    :ivar max_tool_iterations: how many rounds of tool calls are allowed for one user message
    :ivar history: the conversation in clear text, without the system prompt
    :ivar context_limit: how many tokens the model takes in one request, when known; it lowers the point at which
        the conversation is summarized
    :ivar last_request: the masked messages sent in the last call, exactly as they left the computer
    :ivar last_response: the text received in the last call, before unmasking
    :ivar last_unknown: placeholders in the last response that do not exist in the session
    :ivar last_restored: where the values put back are in the last answer, as start and end positions
    """

    def __init__(
        self,
        masker: Masker,
        client: Any,
        model: str,
        effort: str | None = None,
        provider: Provider = DEFAULT_PROVIDER,
        sort: str | None = None,
        tools: ToolBox | None = None,
        max_tool_iterations: int = MAX_TOOL_ITERATIONS,
        request_options: dict[str, Any] | None = None,
        ask_continue: Callable[[int], bool] | None = None,
        compact_at: int | None = COMPACT_AT_TOKENS,
    ) -> None:
        """
        Create a gateway for one conversation.

        :param masker: the masker of the session
        :param client: an OpenAI-compatible client, see ``build_client``
        :param model: the model name, as the provider writes it
        :param effort: reasoning effort (low, medium, high), or None for the model default
        :param provider: the service the client talks to, whose preset shapes every request
        :param sort: the OpenRouter order of providers, or None for the default; other services ignore it
        :param tools: the tools the model may call, or None for a plain chat
        :param max_tool_iterations: how many rounds of tool calls are allowed for one user message
        :param request_options: extra sampling arguments for every call (for example ``temperature``,
            ``max_tokens``, ``top_p``), or None for the model defaults
        :param ask_continue: asked with the rounds used when the tool rounds run out; true allows another batch
        :param compact_at: summarize the older messages when the prompt passes this many tokens, or None to never
        :return: nothing
        """
        # keep the collaborators and the settings
        self.masker = masker
        self.client = client
        self.model = model
        self.effort = effort
        self.provider = provider
        self.sort = sort
        self.tools = tools
        self.max_tool_iterations = max_tool_iterations
        self.request_options = dict(request_options or {})
        self.ask_continue = ask_continue
        self.compact_at = compact_at
        self.context_limit: int | None = None
        self._turn_cost: float | None = None
        # told how many messages were replaced by a summary
        self.on_compact: Callable[[int], None] | None = None
        self.on_flow: Callable[[dict[str, Any]], None] | None = None

        # asked, with the reason, before anything is sent while names cannot be detected; without it nothing is sent
        self.ask_unmasked: Callable[[str], bool] | None = None
        self._unmasked_allowed = False

        # start with an empty conversation and nothing sent yet
        self.history: list[dict[str, Any]] = []
        self.last_request: list[dict[str, Any]] = []
        self.last_response = ""
        self.last_unknown: list[str] = []
        self.last_restored: list[tuple[int, int]] = []

        # the instruction files of the last request with their level, and the ones the flow view was last told of
        self.last_instruction_files: list[dict[str, Any]] = []
        self._reported_files: list[dict[str, Any]] | None = None

        # the pictures of the tool results by their key in the history, and the models that turned out not to take any
        self._pictures: dict[str, list[str]] = {}
        self._blind_models: set[tuple[str, str]] = set()

        # how the last call went, for the window: seconds, provider, finish reason and token counts
        self.last_stats: dict[str, Any] = {}

        # set by another thread to stop the turn at the next step
        self.cancel = threading.Event()
        if self.tools is not None:
            self.tools.cancel = self.cancel

        # the masked schemas of the tools, and the schemas they were made from
        self._schemas: list[dict[str, Any]] = []
        self._schemas_key = ""

        # the masked instructions of the project, and the files they were made from
        self._instructions_key: tuple[tuple[str, bool], ...] = ()
        self._instructions = ""

    def send(self, text: str) -> str:
        """
        Add a user message to the conversation and return the final answer of the model, unmasked.

        When the model asks for tools they are run locally, and their results go back to the model masked, until
        the model answers or ``max_tool_iterations`` rounds are used.

        :param text: the user message in clear text
        :return: the answer in clear text
        :raises SetupError: if a detector of names is missing and the user did not accept to go on
        :raises Exception: any error of the client, after the whole turn is removed from the history
        """
        # nothing leaves while names cannot be detected, unless the user accepts it
        self.cancel.clear()
        self._require_detectors()

        # a conversation that grew too much is summarized first, so the new turn is not removed with it on failure
        self._turn_cost = None
        self._compact_if_needed()

        # add the message to the history, remembering where the turn starts
        turn_start = len(self.history)
        self.history.append({"role": "user", "content": text})

        # keep calling the model while it asks for tools, and forget the turn if anything fails
        repeats: dict[tuple[str, str], int] = {}
        nudge: dict[str, Any] | None = None
        answer = ""
        limit = self.max_tool_iterations
        extensions = 0
        flow_from = turn_start
        log.info("turn started: model %s, %d messages in history", self.model, turn_start)
        try:
            for iteration in itertools.count():
                if iteration > limit:
                    break
                if self.cancel.is_set():
                    raise TurnCancelled

                # the rounds are used up: the user can allow another batch, otherwise the last call has no tools
                if (
                    self.tools is not None
                    and iteration == limit
                    and self.ask_continue is not None
                    and extensions < MAX_EXTENSIONS
                    and self.ask_continue(iteration)
                ):
                    limit += self.max_tool_iterations
                    extensions += 1
                    log.info("the user allowed %d more rounds", self.max_tool_iterations)
                use_tools = self.tools is not None and iteration < limit
                self.last_request = self._masked_messages()
                self._report_sent(flow_from)
                message = self._call(self.last_request, use_tools)
                self.last_response = message.content or ""

                # restore the private values and keep the answer in clear text
                answer, self.last_restored = self.masker.unmask_spans(self.last_response)
                self.last_unknown = self.masker.find_unknown_placeholders(self.last_response)
                entry: dict[str, Any] = {"role": "assistant", "content": answer}
                tool_calls = (message.tool_calls or []) if use_tools else []
                if tool_calls:
                    entry["tool_calls"] = [self._unmask_tool_call(call) for call in tool_calls]
                self.history.append(entry)
                self._report_received(message, entry, tool_calls)
                flow_from = len(self.history)

                # an empty answer is not an answer: ask once more, in plain text, and keep the nudge out of the history
                if not tool_calls and not answer.strip() and nudge is None:
                    log.warning("the model answered with nothing, asking again")
                    self.history.pop()
                    nudge = {"role": "user", "content": EMPTY_ANSWER_NUDGE}
                    self.history.append(nudge)
                    continue

                # without tool calls the turn is over
                if not tool_calls:
                    if nudge is not None:
                        self.history.remove(nudge)
                    log.info("turn finished after %d calls, answer of %d characters", iteration + 1, len(answer))
                    return answer

                # run each requested tool locally and keep its result in clear text
                for call in entry["tool_calls"]:
                    if self.cancel.is_set():
                        raise TurnCancelled

                    # the view follows the tools one by one, while they run
                    name = call["function"]["name"]
                    if self.on_flow is not None:
                        self.on_flow({"step": "running", "tool": name, "place": self.tools.place(name)})
                    output = self.tools.execute(name, parse_arguments(call["function"]["arguments"]))

                    # a model that gets the same result again is stuck: tell it so, once the loop is clear
                    seen = (call["function"]["name"], output)
                    repeats[seen] = repeats.get(seen, 0) + 1
                    if repeats[seen] >= REPEAT_LIMIT:
                        output += (
                            "\nnote: this is the same result as before. Do not repeat the call: answer the "
                            "user with what you have, and say what you could not see."
                        )
                    result = {
                        "role": "tool",
                        "tool_call_id": call["id"],
                        "content": output,
                        SECRETS_ONLY_KEY: self.tools.last_secrets_only,
                    }
                    if self.tools.last_pictures:
                        result[PICTURE_KEY] = uuid.uuid4().hex
                        self._pictures[result[PICTURE_KEY]] = self.tools.last_pictures
                    self.history.append(result)
        except TurnCancelled:
            log.info("turn stopped by the user")
            del self.history[turn_start:]
            raise
        except Exception as error:
            log.warning("turn failed: %s", type(error).__name__)
            del self.history[turn_start:]
            raise

        # the last round never has tool calls, so the answer of the last call is the result
        return answer

    def _require_detectors(self) -> None:
        """
        Stop before sending when a detector of names is missing, unless the user accepts it for this conversation.

        :return: nothing
        :raises SetupError: if a detector is missing and the user did not accept to go on
        """
        # with every detector in place, or masking turned off on purpose, there is nothing to ask
        warning = missing_detectors_message(self.masker.analyzer) if self.masker.enabled else ""
        if not warning or self._unmasked_allowed:
            return

        # the answer holds for the conversation, a refusal only for this message
        if self.ask_unmasked is None or not self.ask_unmasked(warning):
            raise SetupError(f"Nothing was sent. {warning}")
        self._unmasked_allowed = True

    def _names_unchecked(self) -> bool:
        """
        Tell whether texts leave without a full search for names, so the views never say that nothing was there.

        :return: true when masking is off or a detector of names is missing
        """
        # the same test that asks the user before the first message
        return not self.masker.enabled or bool(missing_detectors_message(self.masker.analyzer))

    def _report_sent(self, start: int) -> None:
        """
        Tell the flow view what this request adds: each new message in clear text next to what was sent.

        :param start: the index of the first history message not reported yet
        :return: nothing
        """
        # the request starts with the system prompt when masking is on, then follows the history one to one
        if self.on_flow is None:
            return

        # the instructions go with every request: the view is told when they start, and again when they change
        if self.masker.enabled and self.last_instruction_files != self._reported_files:
            self._reported_files = list(self.last_instruction_files)
            self.on_flow(
                {
                    "step": "instructions",
                    "files": self._reported_files,
                    "sent": self._instructions,
                    "names_unchecked": self._names_unchecked(),
                    "swaps": self.masker.swaps(self._instructions),
                }
            )

        # each new message beside what was sent, with the values the masker replaced
        offset = len(self.last_request) - len(self.history)
        for index in range(start, len(self.history)):
            item = self.history[index]
            if item["role"] not in {"user", "tool"}:
                continue
            name = self._tool_name(item.get("tool_call_id")) if item["role"] == "tool" else ""
            sent = self.last_request[index + offset]["content"]
            self.on_flow(
                {
                    "step": "sent",
                    "role": item["role"],
                    "tool": name,
                    "place": self.tools.place(name) if name and self.tools is not None else "",
                    "clear": item["content"],
                    "sent": sent,
                    "secrets_only": bool(item.get(SECRETS_ONLY_KEY)),
                    "picture": PICTURE_KEY in self.last_request[index + offset] and self._sees_pictures(),
                    "names_unchecked": self._names_unchecked(),
                    "swaps": self.masker.swaps(sent, item["content"]),
                }
            )

    def _report_received(self, message: Any, entry: dict[str, Any], tool_calls: list[Any]) -> None:
        """
        Tell the flow view what the model answered, as received and as restored for the user.

        :param message: the response of the model, with placeholders
        :param entry: the history entry, in clear text
        :param tool_calls: the tool calls kept for this round, as received
        :return: nothing
        """
        # the tool calls come in the same order in both forms
        if self.on_flow is None:
            return
        calls = [
            {
                "tool": received.function.name,
                "place": self.tools.place(received.function.name) if self.tools is not None else "",
                "received": received.function.arguments,
                "clear": restored["function"]["arguments"],
            }
            for received, restored in zip(tool_calls, entry.get("tool_calls", []), strict=False)
        ]
        received = "\n".join([message.content or "", *(call["received"] for call in calls)])
        self.on_flow(
            {
                "step": "received",
                "role": "assistant",
                "received": message.content or "",
                "clear": entry["content"],
                "calls": calls,
                "swaps": self.masker.swaps(received),
            }
        )

    def _tool_name(self, call_id: str | None) -> str:
        """
        Find the name of the tool a result belongs to.

        :param call_id: the id of the tool call
        :return: the name, or an empty text when not found
        """
        # the call is in an earlier assistant message of the history
        for item in reversed(self.history):
            for call in item.get("tool_calls", []):
                if call["id"] == call_id:
                    return call["function"]["name"]
        return ""

    def _unmask_tool_call(self, call: Any) -> dict[str, Any]:
        """
        Turn a tool call received from the model into a clear text history entry.

        :param call: the tool call object of the response
        :return: the tool call as a dictionary, with the placeholders in its arguments restored
        """
        # restore the values inside the JSON arguments, so quotes and escapes stay valid
        arguments = _map_strings(parse_arguments(call.function.arguments), self.masker.unmask)
        return {
            "id": call.id,
            "type": "function",
            "function": {"name": call.function.name, "arguments": json.dumps(arguments)},
        }

    def _estimate_tokens(self) -> int:
        """
        Estimate how big the next prompt is: the count the provider gave for the last call, or a guess from the text.

        :return: a number of tokens
        """
        # the provider's count is exact; without it, about one token for every 3 characters
        reported = self.last_stats.get("prompt_tokens")
        if reported:
            return int(reported)
        return sum(len(str(item.get("content", ""))) for item in self.history) // 3

    def compaction_threshold(self) -> int | None:
        """
        Tell how many prompt tokens make the conversation be summarized: the setting, lowered to a fraction of the
        context of the model when that is known and smaller.

        :return: the number of tokens, or None when summarizing is switched off
        """
        # the user's setting, unless the model could not take that much
        if self.compact_at is None:
            return None
        if self.context_limit:
            return min(self.compact_at, int(self.context_limit * COMPACT_AT_FRACTION))
        return self.compact_at

    def _compact_if_needed(self) -> None:
        """
        Summarize the older messages when the conversation is too big. A failure is logged and ignored.

        :return: nothing
        """
        # nothing to do for short conversations, or when it is switched off
        threshold = self.compaction_threshold()
        if threshold is None or self._estimate_tokens() < threshold:
            return
        try:
            self.compact()
        except TurnCancelled:
            raise
        except Exception as error:  # noqa: BLE001
            log.warning("compaction failed: %s", type(error).__name__)

    def compact(self, keep_turns: int = KEEP_RECENT_TURNS) -> int:
        """
        Replace the older messages with a summary written by the model, keeping the latest turns word for word.

        The text to summarize is masked like every other message, and the summary is unmasked when it comes back.

        :param keep_turns: how many of the last user turns stay as they are
        :return: how many messages were replaced, 0 when there was nothing to summarize
        """
        # cut at the start of a user turn, so a tool call is never separated from its result
        starts = [index for index, item in enumerate(self.history) if item["role"] == "user"]
        if len(starts) <= keep_turns:
            return 0
        cut = starts[-keep_turns] if keep_turns else len(self.history)
        old = self.history[:cut]

        # the older messages as plain text, masked with the same rules as in a normal turn
        self._refresh_paths()
        lines = []
        for item in old:
            only = ("SECRET",) if item.get(SECRETS_ONLY_KEY) else None
            content = str(item.get("content") or "")
            if item["role"] == "tool":
                content = content[:SUMMARY_TOOL_CHARS]
            lines.append(f"{item['role']}: {self.masker.mask(content, only)}")
            for call in item.get("tool_calls", []):
                masked = self._mask_tool_call(call)["function"]
                lines.append(f"assistant called {masked['name']}({masked['arguments']})")
        messages = [{"role": "system", "content": self._system_prompt()}] if self.masker.enabled else []
        messages.append({"role": "user", "content": f"{SUMMARY_REQUEST}\n\n" + "\n".join(lines)})

        # ask for the summary, then put it in the place of the old messages
        message = self._call(messages, False)
        summary = self.masker.unmask(message.content or "").strip()
        if not summary:
            return 0
        self.history[:cut] = [
            {"role": "user", "content": SUMMARY_HEADER + summary},
            {"role": "assistant", "content": "Understood. I will continue from this summary."},
        ]
        self.last_stats = {}
        log.info("compacted %d messages into a summary of %d characters", len(old), len(summary))
        if self.on_compact is not None:
            self.on_compact(len(old))
        return len(old)

    def _masked_messages(self) -> list[dict[str, Any]]:
        """
        Build the messages to send: the system prompt, when masking is on, and the masked history.

        The content of every message, including tool results, and the arguments of every tool call are masked. The
        pictures of a level 4 file stay beside its result, and ``_wire_messages`` puts them in the form services take.

        :return: the masked messages
        """
        # the names of the project files stay in clear, so read the tree as it is now
        self._refresh_paths()

        # explain the placeholders to the model only when there are some
        messages = [{"role": "system", "content": self._system_prompt()}] if self.masker.enabled else []

        # forget the pictures of the messages that are gone
        kept = [item[PICTURE_KEY] for item in self.history if item.get(PICTURE_KEY) in self._pictures]
        self._pictures = {key: self._pictures[key] for key in kept}

        # the newest ones go, as many as fit; the model can read an older file again
        going, size = set(), 0
        for key in reversed(kept):
            size += sum(map(len, self._pictures[key]))
            if going and size > MAX_PICTURE_CHARS:
                break
            going.add(key)

        # mask every message of the history
        for item in self.history:
            only = ("SECRET",) if item.get(SECRETS_ONLY_KEY) else None
            masked = {key: value for key, value in item.items() if key not in (SECRETS_ONLY_KEY, PICTURE_KEY)}
            masked["content"] = self.masker.mask(item["content"], only)
            if item.get(PICTURE_KEY) in going:
                masked[PICTURE_KEY] = self._pictures[item[PICTURE_KEY]]
            elif PICTURE_KEY in item:
                masked["content"] += PICTURE_GONE_NOTE
            if "tool_calls" in item:
                masked["tool_calls"] = [self._mask_tool_call(call) for call in item["tool_calls"]]
            messages.append(masked)
        return messages

    def _refresh_paths(self) -> None:
        """
        Tell the masker which project paths the model may see, so their names are not masked. Files come and go
        during a turn, so this runs before every request.

        :return: nothing
        """
        # without tools there is no project folder
        if self.tools is not None:
            self.masker.set_paths(self.tools.visible_paths())

    def _system_prompt(self) -> str:
        """
        Build the system prompt: the placeholder explanation, the date, the instructions of the project, and how to
        work with tables when they are hidden.

        :return: the text; the table guidance is added only when the tools say it applies
        """
        # the date is the same for every request of the day, and holds no private value
        parts = [SYSTEM_PROMPT, date_line(datetime.now().astimezone())]

        # the tools know whether the level is 3 and the folder has data files
        if self.tools is not None:
            parts.append(self._masked_instructions())
            parts.append(self.tools.table_guidance())

            # the skills come from files, so their text is masked like everything else that is sent
            parts.append(self.masker.mask(self.tools.skill_guidance()))
        return "\n\n".join(part for part in parts if part)

    def _masked_instructions(self) -> str:
        """
        Build the instructions of the project for the system prompt, each file masked as its level says.

        The files are read again at every request, so a change of the user is seen at once; the masked text is kept
        while the files stay the same, because masking a long text takes time.

        :return: the text with its header, or an empty text when the project has no instructions
        """
        # a level 3 file is masked in full; a level 4 file only for its secrets
        passages = self.tools.instruction_passages()
        files = [
            {"path": name, "level": 4 if passage.secrets_only else 3} for passage in passages for name in passage.files
        ]
        self.last_instruction_files = [file for index, file in enumerate(files) if file not in files[:index]]
        key = tuple((passage.text, passage.secrets_only) for passage in passages)
        if key != self._instructions_key:
            masked = [self.masker.mask(text, ("SECRET",) if secrets_only else None) for text, secrets_only in key]
            self._instructions = f"{INSTRUCTIONS_HEADER}\n\n" + "\n\n".join(masked) if masked else ""
            self._instructions_key = key
        return self._instructions

    def _mask_tool_call(self, call: dict[str, Any]) -> dict[str, Any]:
        """
        Mask the arguments of a tool call kept in clear text.

        :param call: the tool call from the history
        :return: a copy whose arguments no longer contain private values
        """
        # mask the values inside the JSON arguments, so quotes and escapes stay valid
        arguments = _map_strings(parse_arguments(call["function"]["arguments"]), self.masker.mask)
        return {**call, "function": {**call["function"], "arguments": json.dumps(arguments)}}

    def _masked_schemas(self) -> list[dict[str, Any]]:
        """
        Describe the tools to the model with every description masked.

        The descriptions of the user's own tools come from their scripts, which may hold names or paths, so they go
        through the masker like every other text. Names and types stay as they are. The descriptions of the built-in
        tools are fixed text of this program, so they are sent as they are.

        :return: the schemas of the tools, masked; computed once for each set of tools
        """
        # the schemas change only when the tools change, so the masked copy is kept
        key = json.dumps(self.tools.schemas, sort_keys=True)
        if self._schemas_key != key:
            self._schemas = [
                _map_descriptions(schema, self.masker.mask)
                if schema["function"]["name"] in self.tools.user_tools
                else schema
                for schema in self.tools.schemas
            ]
            self._schemas_key = key
        return self._schemas

    def _call(self, messages: list[dict[str, Any]], use_tools: bool = False) -> Any:
        """
        Call the model with already masked messages.

        :param messages: the masked messages
        :param use_tools: whether to offer the tools to the model
        :return: the message of the answer, as received
        :raises TurnCancelled: if the user stops the turn while the model is answering
        """
        # the provider's preset turns the chosen settings into its own parameters, then the tools when asked to
        options = shape_request(self.provider, self.effort, self.sort, self.request_options)
        if use_tools:
            options["tools"] = self._masked_schemas()

        # send the request and return the message, logging how long it took and what came back
        started = time.monotonic()
        log.info("model call: %s, %d messages, tools %s", self.model, len(messages), "on" if use_tools else "off")
        try:
            response = self._create(messages, options)
        except TurnCancelled:
            log.info("model call abandoned after %.1f s", time.monotonic() - started)
            raise
        except Exception as error:
            log.warning("model call failed after %.1f s: %s", time.monotonic() - started, type(error).__name__)
            raise
        message = response.choices[0].message
        usage = getattr(response, "usage", None)
        cost = getattr(usage, "cost", None)
        if cost is not None:
            self._turn_cost = (self._turn_cost or 0) + cost
        self.last_stats = {
            "seconds": round(time.monotonic() - started, 2),
            "provider": getattr(response, "provider", None),
            "finish": getattr(response.choices[0], "finish_reason", None),
            "prompt_tokens": getattr(usage, "prompt_tokens", None),
            "completion_tokens": getattr(usage, "completion_tokens", None),
            "cost": cost,
            "turn_cost": self._turn_cost,
            "model": self.model,
        }
        log.info(
            "model answered in %.1f s: finish %s, %d tool calls, provider %s",
            time.monotonic() - started,
            getattr(response.choices[0], "finish_reason", "?"),
            len(message.tool_calls or []),
            getattr(response, "provider", "?"),
        )
        return message

    def _sees_pictures(self) -> bool:
        """
        Tell whether the model in use takes pictures, as far as is known.

        :return: false once it refused one
        """
        return (self.provider.id, self.model) not in self._blind_models

    def _create(self, messages: list[dict[str, Any]], options: dict[str, Any]) -> Any:
        """
        Send a request, and send it again without its pictures when the model does not take them.

        :param messages: the masked messages, with the pictures beside their results
        :param options: the other arguments of the request
        :return: the response
        :raises TurnCancelled: if the user stops the turn while the model is answering
        :raises Exception: any error of the request
        """

        def create(pictures: bool) -> Any:
            """
            Send the request.

            :param pictures: whether the pictures go with it
            :return: the response
            """
            wire = _wire_messages(messages, pictures)
            return self._unless_cancelled(
                functools.partial(self.client.chat.completions.create, model=self.model, messages=wire, **options)
            )

        # the usual request
        if not self._sees_pictures() or not any(PICTURE_KEY in message for message in messages):
            return create(False)

        # the text found in the picture is enough to go on; only an answer without it shows that it was the reason
        try:
            return create(True)
        except openai.APIStatusError as error:
            if error.status_code not in PICTURE_REFUSALS:
                raise
            log.info("status %d with a picture, trying without", error.status_code)
            response = create(False)
            if error.status_code != TOO_LARGE:
                self._blind_models.add((self.provider.id, self.model))
            return response

    def _unless_cancelled(self, request: Callable[[], Any]) -> Any:
        """
        Run a request in its own thread and wait for it, leaving at once when the user stops the turn.

        A request already sent cannot be taken back: it ends by itself in the background and its answer is dropped.

        :param request: the request to run
        :return: what the request returned
        :raises TurnCancelled: if the user stops the turn first
        :raises Exception: any error of the request
        """
        outcome: dict[str, Any] = {}
        done = threading.Event()

        def run() -> None:
            try:
                outcome["response"] = request()
            except BaseException as error:  # noqa: BLE001
                outcome["error"] = error
            finally:
                done.set()

        # a daemon thread, so an abandoned request never keeps the app from closing
        threading.Thread(target=run, daemon=True, name="model-call").start()
        while not done.wait(CANCEL_POLL_SECONDS):
            if self.cancel.is_set():
                break
        if self.cancel.is_set():
            raise TurnCancelled
        if "error" in outcome:
            raise outcome["error"]
        return outcome["response"]


def _map_strings(value: Any, function: Callable[[str], str]) -> Any:
    """
    Apply a function to every string inside a JSON value.

    :param value: a parsed JSON value
    :param function: the function to apply to each string
    :return: a copy of the value with the strings transformed
    """
    # transform strings, and walk through lists and objects
    if isinstance(value, str):
        return function(value)
    if isinstance(value, list):
        return [_map_strings(item, function) for item in value]
    if isinstance(value, dict):
        return {key: _map_strings(item, function) for key, item in value.items()}
    return value


def _map_descriptions(value: Any, function: Callable[[str], str]) -> Any:
    """
    Apply a function to every ``description`` string inside a JSON value, leaving names, types and keys as they are.

    :param value: a parsed JSON value, such as the schema of a tool
    :param function: the function to apply to each description
    :return: a copy of the value with the descriptions transformed
    """
    # transform the descriptions, and walk through lists and objects
    if isinstance(value, list):
        return [_map_descriptions(item, function) for item in value]
    if isinstance(value, dict):
        return {
            key: function(item) if key == "description" and isinstance(item, str) else _map_descriptions(item, function)
            for key, item in value.items()
        }
    return value
