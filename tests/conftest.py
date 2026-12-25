"""Shared fixtures for the tests."""

import copy
import json
from types import SimpleNamespace

import pytest

from ombria.masking.masker import Masker, build_analyzer
from ombria.masking.session import SessionStore

# The default formats of tables, at any depth, for the tests that read them as masked text.
TABLE_FILES = ["**/*.csv", "**/*.tsv", "**/*.xlsx", "**/*.xls"]


def like(protection: int, **rest) -> dict:
    """
    Build a configuration layer that treats the files as the removed protection threshold did, for the older tests.

    :param protection: 3 keeps the defaults; 2 sends the tables as masked text; 1 sends every file in clear
    :param rest: other tables of the layer, for example ``paths`` or ``lists``; path lists are added up
    :return: the layer
    """
    # the threshold becomes path rules: tables masked, or everything clear
    paths = {2: {"masked": TABLE_FILES}, 1: {"clear": ["**"]}}.get(protection, {})
    layer = dict(rest)
    merged = {
        key: list(paths.get(key, [])) + list(rest.get("paths", {}).get(key, []))
        for key in {*paths, *rest.get("paths", {})}
    }
    if merged:
        layer["paths"] = merged
    return layer


@pytest.fixture(scope="session")
def analyzer():
    """
    Build the Presidio analyzer once for the whole test run, because building it is slow.

    :return: the shared analyzer
    """
    # the same detectors as the app, so the tests check what the user gets; they must be installed
    analyzer = build_analyzer()
    if analyzer.missing_detectors:
        pytest.exit("the detector models are needed: uv sync --extra models && uv run ombria-models --download")
    return analyzer


@pytest.fixture
def masker(analyzer):
    """
    Create a masker with an empty in-memory session.

    :param analyzer: the shared analyzer
    :return: a new masker
    """
    # every test starts from a clean session
    return Masker(analyzer, SessionStore("test"))


def build_pdf(page_texts: list[str]) -> bytes:
    """
    Build a minimal valid PDF whose pages contain the given texts.

    :param page_texts: one text per page; an empty string makes an empty page
    :return: the PDF bytes
    """
    # object 1 is the catalog, 2 the page tree, 3 the font, then a page and a stream per page
    page_ids = [4 + 2 * index for index in range(len(page_texts))]
    objects = {
        1: b"<< /Type /Catalog /Pages 2 0 R >>",
        2: (
            "<< /Type /Pages /Kids [" + " ".join(f"{i} 0 R" for i in page_ids) + f"] /Count {len(page_ids)} >>"
        ).encode(),
        3: b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    }
    for page_id, text in zip(page_ids, page_texts):
        stream = f"BT /F1 12 Tf 20 100 Td ({text}) Tj ET".encode() if text else b""
        objects[page_id] = (
            f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 200 200] /Contents {page_id + 1} 0 R "
            "/Resources << /Font << /F1 3 0 R >> >> >>"
        ).encode()
        objects[page_id + 1] = b"<< /Length %d >>\nstream\n" % len(stream) + stream + b"\nendstream"

    # serialize the objects and the cross-reference table
    output = b"%PDF-1.4\n"
    offsets = {}
    for number in sorted(objects):
        offsets[number] = len(output)
        output += b"%d 0 obj\n" % number + objects[number] + b"\nendobj\n"
    xref_offset = len(output)
    output += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objects) + 1)
    for number in sorted(objects):
        output += b"%010d 00000 n \n" % offsets[number]
    output += b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (len(objects) + 1, xref_offset)

    # return the finished file
    return output


def tool_call(name, arguments, call_id="call_1"):
    """
    Describe a tool call that the fake client should return.

    :param name: the name of the tool
    :param arguments: the arguments as a dictionary, sent as JSON like a real model does
    :param call_id: the identifier of the call
    :return: an object shaped like a tool call of a chat completion
    """
    # build an object with the same shape as a real tool call
    function = SimpleNamespace(name=name, arguments=json.dumps(arguments))
    return SimpleNamespace(id=call_id, type="function", function=function)


class FakeClient:
    """
    A stand-in for the OpenAI client that records every request and answers with prepared replies.

    A reply is a text, ``None`` for an empty answer, an exception to raise, or a list of ``tool_call`` objects.

    :ivar requests: the keyword arguments of every call, with the messages copied as they were sent
    :ivar answers: the replies, used in order
    """

    def __init__(self, answers):
        """
        Create the fake client.

        :param answers: the replies, one per call
        :return: nothing
        """
        # expose the same attribute path as the real client
        self.requests = []
        self.answers = list(answers)
        self.chat = self
        self.completions = self

    def create(self, **kwargs):
        """
        Record a request and return the next prepared reply.

        :param kwargs: the arguments of the call
        :return: an object shaped like a chat completion
        """
        # record the call with a copy of the messages, failing like a real client when a reply is an exception
        self.requests.append({**kwargs, "messages": copy.deepcopy(kwargs["messages"])})
        answer = self.answers.pop(0)
        if isinstance(answer, Exception):
            raise answer

        # a list is a set of tool calls, anything else is the text of the answer
        is_tool_calls = isinstance(answer, list)
        message = SimpleNamespace(
            content=None if is_tool_calls else answer, tool_calls=answer if is_tool_calls else None
        )
        return SimpleNamespace(choices=[SimpleNamespace(message=message)])


@pytest.fixture
def make_gateway(masker):
    """
    Return a function that builds a gateway on the test masker with a fake client.

    :param masker: the test masker
    :return: a function taking the prepared answers and returning ``(gateway, client)``
    """
    # imported here so the module stays importable without the gateway
    from ombria.agent.gateway import Gateway

    def build(answers, **kwargs):
        """
        Build a gateway and its fake client.

        :param answers: the texts the fake client answers with
        :param kwargs: extra arguments for the gateway
        :return: the gateway and the fake client
        """
        # connect the gateway to the fake client
        client = FakeClient(answers)
        return Gateway(masker, client, "test/model", **kwargs), client

    return build


@pytest.fixture(autouse=True)
def no_user_config(monkeypatch, tmp_path_factory):
    """
    Point the user configuration to a missing file, so no test reads the real ``~/.ombria``.

    :param monkeypatch: pytest monkeypatch
    :param tmp_path_factory: factory of temporary folders
    :return: nothing
    """
    # a path that does not exist means "no user configuration"
    monkeypatch.setattr("ombria.policy.rules.USER_CONFIG_PATH", tmp_path_factory.getbasetemp() / "missing.toml")
    monkeypatch.setattr("ombria.execution.git.TRUSTED_PATH", tmp_path_factory.mktemp("trust") / "trusted.json")
    monkeypatch.setenv("OMBRIA_TOOLS_CONFIG", str(tmp_path_factory.mktemp("tools") / "tools.json"))
