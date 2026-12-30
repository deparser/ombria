"""Tests for the gateway. The client is a fake, so nothing goes on the network."""

import json
from types import SimpleNamespace

import httpx
import openai
import pytest

from ombria.agent.providers import SetupError
from ombria.agent.tools import ToolBox
from tests.conftest import FakeClient, tool_call

IBAN = "IT60X0542811101000000123456"


def sent_text(client, call=0):
    """
    Join the content of all messages sent in one call.

    :param client: the fake client
    :param call: index of the call
    :return: the text that left the computer in that call
    """
    # concatenate every message of the request
    return "\n".join(message["content"] for message in client.requests[call]["messages"])


def test_nothing_sensitive_is_sent(make_gateway):
    """No original value is in any message that reaches the client."""
    # ask a question that contains private values
    gateway, client = make_gateway(["ok"])
    gateway.send(f"Mi chiamo Mario Rossi, il mio IBAN è {IBAN}.")

    # the request contains placeholders and no original value
    sent = sent_text(client)
    assert "Mario Rossi" not in sent
    assert IBAN not in sent
    assert "<PERSON_1>" in sent and "<IBAN_1>" in sent


def test_history_is_remasked_identically_each_turn(make_gateway):
    """The second call sends the whole history, masked in the same way."""
    # two turns, the second one mentions the same person
    gateway, client = make_gateway(["Ciao <PERSON_1>!", "Va bene."])
    gateway.send("Mi chiamo Mario Rossi.")
    gateway.send("Ricordi come mi chiamo?")

    # the second request carries the first turn, still masked, and nothing in clear
    second = client.requests[1]["messages"]
    assert [message["role"] for message in second] == ["system", "user", "assistant", "user"]
    assert second[2]["content"] == "Ciao <PERSON_1>!"
    assert "Mario Rossi" not in sent_text(client, 1)
    assert client.requests[1]["messages"][1] == client.requests[0]["messages"][1]


def test_privacy_preferences_are_always_sent(make_gateway):
    """Every request asks for zero data retention and no data collection."""
    # send one message
    gateway, client = make_gateway(["ok"])
    gateway.send("Ciao")

    # the routing preferences are in the request body
    provider = client.requests[0]["extra_body"]["provider"]
    assert provider["zdr"] is True
    assert provider["data_collection"] == "deny"


def test_failed_call_leaves_history_unchanged(make_gateway):
    """If the call fails the message is removed, so the user can try again."""
    # the first call fails
    gateway, _ = make_gateway([RuntimeError("network down"), "ok"])
    with pytest.raises(RuntimeError):
        gateway.send("Ciao")
    assert gateway.history == []

    # a retry works and the history has one exchange only
    assert gateway.send("Ciao") == "ok"
    assert len(gateway.history) == 2


def test_tool_descriptions_are_masked_but_names_stay(make_gateway):
    """A tool of the user may describe itself with private values: the description is masked, the name is not."""
    # a fake set of tools: one of the user whose description holds an IBAN, as a docstring might, and a built-in one
    schema = {
        "type": "function",
        "function": {
            "name": "bank_lookup",
            "description": f"Look up movements of the account {IBAN}.",
            "parameters": {"type": "object", "properties": {"q": {"type": "string", "description": f"text, {IBAN}"}}},
        },
    }
    builtin = {"type": "function", "function": {"name": "read", "description": "Read a Word file.", "parameters": {}}}
    tools = SimpleNamespace(
        schemas=[schema, builtin],
        user_tools={"bank_lookup": "scripts/bank_lookup.py"},
        cancel=None,
        table_guidance=lambda: "",
        skill_guidance=lambda: "",
        instruction_passages=list,
        visible_paths=list,
    )
    gateway, client = make_gateway(["ok"], tools=tools)
    gateway.send("hello")

    # nothing of the IBAN leaves; the name and the types of the tool are untouched
    sent = client.requests[0]["tools"][0]["function"]
    assert IBAN not in str(sent)
    assert sent["name"] == "bank_lookup" and "<IBAN_1>" in sent["description"]
    assert sent["parameters"]["properties"]["q"]["type"] == "string"

    # the fixed descriptions of the built-in tools are sent as written
    assert client.requests[0]["tools"][1] == builtin


def test_refused_key_and_network_errors_never_repeat_the_server(make_gateway):
    """A refused key does not repeat the server's words, which may quote the key; no network says so plainly."""
    import httpx
    import openai

    from ombria.agent.providers import describe_error

    # a 401 whose body quotes a fake key, and a connection that never opened
    request = httpx.Request("POST", "https://openrouter.ai/api/v1/chat/completions")
    refused = openai.AuthenticationError(
        "Error code: 401", response=httpx.Response(401, request=request), body={"message": "key sk-or-v1-fake1234"}
    )
    assert "sk-or" not in describe_error(refused) and "API key" in describe_error(refused)
    assert "internet connection" in describe_error(openai.APIConnectionError(request=request))
    assert "did not answer" in describe_error(openai.APITimeoutError(request=request))


def test_stats_carry_the_cost_of_every_call_of_the_turn(make_gateway):
    """A turn that needs two calls reports what both cost, and the next turn starts from zero."""

    # a client whose answers report a price, as OpenRouter does
    class PricedClient(FakeClient):
        """A fake client whose every answer costs one cent."""

        def create(self, **kwargs):
            response = super().create(**kwargs)
            response.usage = SimpleNamespace(prompt_tokens=10, completion_tokens=5, cost=0.01)
            return response

    # the first answer is empty, so the gateway asks a second time within the same turn
    gateway, _ = make_gateway([])
    gateway.client = PricedClient([None, "Final answer.", "Second turn."])
    assert gateway.send("Hello") == "Final answer."
    assert gateway.last_stats["cost"] == 0.01 and gateway.last_stats["turn_cost"] == pytest.approx(0.02)
    gateway.send("Again")
    assert gateway.last_stats["turn_cost"] == pytest.approx(0.01)


def test_nothing_is_sent_while_names_cannot_be_detected_unless_the_user_accepts(make_gateway, monkeypatch):
    """A missing detector stops the message before it leaves; an acceptance holds for the whole conversation."""
    # one detector is missing; without a way to ask, and after a refusal, nothing leaves and the history is unchanged
    gateway, client = make_gateway(["one", "two"])
    monkeypatch.setattr(gateway.masker.analyzer, "missing_detectors", [("gliner", "model not installed")])
    asked = []
    for ask in (None, lambda warning: asked.append(warning)):
        gateway.ask_unmasked = ask
        with pytest.raises(SetupError, match="Nothing was sent"):
            gateway.send("hello")
    assert not client.requests and not gateway.history

    # accepted once, it is not asked again
    gateway.ask_unmasked = lambda warning: asked.append(warning) or True
    steps = []
    gateway.on_flow = steps.append
    gateway.send("hello")
    gateway.send("again")
    assert len(client.requests) == 2 and len(asked) == 2

    # and the view of what was sent knows that names were not looked for
    assert all(step["names_unchecked"] for step in steps if step["step"] == "sent")


@pytest.fixture
def picture_box(tmp_path, monkeypatch):
    """
    Build tools for a folder with two level 4 pictures, whose text has a name.

    :return: the tools
    """
    from ombria.policy.rules import merge_layers

    # the pictures are never read by the system
    for name in ("a.png", "b.png"):
        (tmp_path / name).write_bytes(b"picture")
    monkeypatch.setattr("ombria.agent.tools.pictures_for_model", lambda path, start: ([f"data:{path.name}"], 1))
    monkeypatch.setattr("ombria.formats.extract.ocr_image", lambda path: "Mario Rossi")
    return ToolBox(tmp_path, merge_layers([{"paths": {"level4": ["*.png"]}}]))


def test_pictures_follow_the_results_of_their_round(make_gateway, picture_box):
    """The results stay together, the pictures come after them, and only memory holds them."""
    # two pictures in one round, then another message
    calls = [tool_call("read", {"path": "a.png"}, "c1"), tool_call("read", {"path": "b.png"}, "c2")]
    gateway, client = make_gateway([calls, "seen", "again"], tools=picture_box)
    steps = []
    gateway.on_flow = steps.append
    assert gateway.send("look") == "seen"
    messages = client.requests[1]["messages"]
    assert [message["role"] for message in messages][-4:] == ["assistant", "tool", "tool", "user"]
    urls = [part["image_url"]["url"] for part in messages[-1]["content"] if part["type"] == "image_url"]
    assert urls == ["data:a.png", "data:b.png"] and all("picture" not in message for message in messages)
    assert [step["picture"] for step in steps if step["step"] == "sent"] == [False, True, True]

    # the next message sends them again, in the same place
    gateway.send("and now?")
    assert client.requests[2]["messages"][: len(messages)] == messages

    # what is saved with the chat has no picture; a chat opened again tells the model so
    assert "data:" not in json.dumps(gateway.history)
    other, client = make_gateway(["ok"], tools=picture_box)
    other.history = json.loads(json.dumps(gateway.history))
    other.send("go on")
    assert "data:" not in str(client.requests[0]["messages"])
    assert str(client.requests[0]["messages"]).count("no longer here") == 2


def test_a_model_that_takes_no_pictures_gets_the_text(make_gateway, picture_box):
    """A refusal is tried again without the picture, once for each model; another error is not."""

    def refusal(status):
        """
        Build the error of a service.

        :param status: the HTTP status
        :return: the error
        """
        response = httpx.Response(status, request=httpx.Request("POST", "https://llm.example.invalid"))
        return openai.APIStatusError("no", response=response, body=None)

    # refused with the picture, accepted without, and not offered again
    call = [tool_call("read", {"path": "a.png"})]
    gateway, client = make_gateway([call, refusal(404), "text only", "fine"], tools=picture_box)
    assert gateway.send("look") == "text only"
    gateway.send("more")
    assert ["data:a.png" in str(request["messages"]) for request in client.requests] == [False, True, False, False]
    assert "cannot see them" in str(client.requests[3]["messages"])

    # a limit is not a refusal of the picture
    gateway, client = make_gateway([call, refusal(429)], tools=picture_box)
    with pytest.raises(openai.APIStatusError):
        gateway.send("look")
    assert len(client.requests) == 2


def test_too_many_pictures_leave_the_oldest_behind(make_gateway, picture_box, monkeypatch):
    """A request stays below the size a service takes, and one that is too large says nothing of the model."""
    # room for one picture only
    monkeypatch.setattr("ombria.agent.gateway.MAX_PICTURE_CHARS", 15)
    calls = [tool_call("read", {"path": "a.png"}, "c1"), tool_call("read", {"path": "b.png"}, "c2")]
    gateway, client = make_gateway([calls, "seen"], tools=picture_box)
    gateway.send("look")
    sent = client.requests[1]["messages"]
    assert "data:a.png" not in str(sent) and "data:b.png" in str(sent)
    assert "no longer here" in sent[-3]["content"] and "no longer here" not in sent[-2]["content"]

    # the next request tries again with the pictures
    response = httpx.Response(413, request=httpx.Request("POST", "https://llm.example.invalid"))
    large = openai.APIStatusError("no", response=response, body=None)
    gateway, client = make_gateway([calls[:1], large, "text only", "fine"], tools=picture_box)
    assert gateway.send("look") == "text only"
    gateway.send("more")
    assert "data:a.png" in str(client.requests[3]["messages"])
