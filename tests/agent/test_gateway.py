"""Tests for the gateway. The client is a fake, so nothing goes on the network."""

from types import SimpleNamespace

import pytest

from ombria.agent.providers import SetupError
from tests.conftest import FakeClient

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
