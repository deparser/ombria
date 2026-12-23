"""Tests for the gateway. The client is a fake, so nothing goes on the network."""

from types import SimpleNamespace

import pytest

from ombria.agent.gateway import COMPACT_AT_FRACTION, Gateway
from ombria.masking.masker import Masker
from ombria.masking.session import SessionStore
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


def test_answer_is_unmasked(make_gateway):
    """Placeholders in the answer are replaced by the original values."""
    # the model answers using a placeholder
    gateway, _ = make_gateway(["Ciao <PERSON_1>!"])
    answer = gateway.send("Mi chiamo Mario Rossi.")

    # the user sees the real name
    assert answer == "Ciao Mario Rossi!"
    assert gateway.last_response == "Ciao <PERSON_1>!"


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


def test_system_prompt_explains_placeholders(make_gateway):
    """The model is told how to treat placeholders."""
    # send one message
    gateway, client = make_gateway(["ok"])
    gateway.send("Ciao")

    # the first message is the system prompt
    assert client.requests[0]["messages"][0]["role"] == "system"
    assert "placeholders" in client.requests[0]["messages"][0]["content"]


def test_disabled_masking_sends_text_as_is(analyzer):
    """With masking off the text is sent unchanged and no system prompt is added."""
    # a gateway on a disabled masker
    from ombria.agent.gateway import Gateway
    from tests.conftest import FakeClient

    client = FakeClient(["ok"])
    gateway = Gateway(Masker(analyzer, SessionStore("t"), enabled=False), client, "test/model")
    gateway.send("Mi chiamo Mario Rossi.")

    # the request is the plain text only
    assert client.requests[0]["messages"] == [{"role": "user", "content": "Mi chiamo Mario Rossi."}]


def test_privacy_preferences_are_always_sent(make_gateway):
    """Every request asks for zero data retention and no data collection."""
    # send one message
    gateway, client = make_gateway(["ok"])
    gateway.send("Ciao")

    # the routing preferences are in the request body
    provider = client.requests[0]["extra_body"]["provider"]
    assert provider["zdr"] is True
    assert provider["data_collection"] == "deny"


def test_effort_is_sent_only_when_chosen(make_gateway):
    """Reasoning effort is added to the request only when it was set."""
    # one gateway with effort and one without
    with_effort, client_with = make_gateway(["ok"], effort="high")
    without_effort, client_without = make_gateway(["ok"])
    with_effort.send("Ciao")
    without_effort.send("Ciao")

    # only the first one carries it
    assert client_with.requests[0]["extra_body"]["reasoning"] == {"effort": "high"}
    assert "reasoning" not in client_without.requests[0]["extra_body"]


def test_request_options_are_sent_with_every_call(make_gateway):
    """Sampling options chosen for the gateway reach every request, and are absent when not chosen."""
    # one gateway with options and one without
    with_options, client_with = make_gateway(["ok"], request_options={"temperature": 0.2, "max_tokens": 500})
    without_options, client_without = make_gateway(["ok"])
    with_options.send("Ciao")
    without_options.send("Ciao")

    # only the first one carries them
    assert client_with.requests[0]["temperature"] == 0.2
    assert client_with.requests[0]["max_tokens"] == 500
    assert "temperature" not in client_without.requests[0]


def test_unknown_placeholders_are_reported(make_gateway):
    """A placeholder invented by the model is listed and left in the answer."""
    # the model invents a placeholder
    gateway, _ = make_gateway(["Scrivi a <PERSON_9>."])
    answer = gateway.send("Mi chiamo Mario Rossi.")

    # it stays in the answer and is reported
    assert answer == "Scrivi a <PERSON_9>."
    assert gateway.last_unknown == ["<PERSON_9>"]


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


def test_empty_response_is_an_empty_answer(make_gateway):
    """A model that stays silent even when asked again gives an empty answer, not an error or a loop."""
    # the model answers with nothing twice: it is asked once, then the empty answer is returned
    gateway, client = make_gateway([None, None])
    assert gateway.send("Ciao") == "" and len(client.requests) == 2


def test_tool_descriptions_are_masked_but_names_stay(make_gateway):
    """A connector may describe its tools with private values: the descriptions are masked, the names are not."""
    # a fake set of tools: a connector whose description holds an IBAN, as a server might write it, and a built-in one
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
        external_tools={"bank_lookup"},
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


@pytest.mark.parametrize(
    ("status", "words"),
    [
        (400, "refused the request. OpenRouter says: bad"),
        (402, "no credits left"),
        (404, "choose another model"),
        (429, "wait a minute"),
        (500, "failed (500): try again"),
        (503, "failed (503): try again"),
        (418, "answered with an error (418)"),
    ],
)
def test_errors_of_openrouter_are_described_in_words(status, words, make_gateway):
    """An error status reaches the user as a sentence, with the words of the server, and the turn leaves no trace."""
    import httpx
    import openai

    from ombria.agent.providers import describe_error

    # the client fails as the OpenAI client does on an error status
    request = httpx.Request("POST", "https://openrouter.ai/api/v1/chat/completions")
    body = {"message": "bad", "code": status}
    error = openai.APIStatusError(f"Error code: {status}", response=httpx.Response(status, request=request), body=body)
    gateway, _ = make_gateway([error])
    with pytest.raises(openai.APIStatusError) as raised:
        gateway.send("Ciao")

    # the description is a sentence, never the raw exception, and the failed turn is not kept
    text = describe_error(raised.value)
    assert words in text and "{" not in text and "APIStatusError" not in text
    assert gateway.history == []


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


def test_compaction_point_is_lowered_by_a_small_context():
    """The conversation is summarized at the user's point, or sooner when the model could not take that much."""
    # without a known limit the setting is the point; switched off, there is none
    gateway = Gateway(masker=None, client=FakeClient([]), model="test/model", compact_at=60_000)
    assert gateway.compaction_threshold() == 60_000
    gateway.compact_at = None
    assert gateway.compaction_threshold() is None

    # with a limit, a fraction of it wins when it is smaller; a larger limit changes nothing
    gateway.compact_at = 60_000
    gateway.context_limit = 32_000
    assert gateway.compaction_threshold() == int(32_000 * COMPACT_AT_FRACTION)
    gateway.context_limit = 1_000_000
    assert gateway.compaction_threshold() == 60_000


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


def test_stats_without_a_price_have_no_turn_cost(make_gateway):
    """A provider that reports no cost leaves the turn cost empty instead of zero."""
    gateway, _ = make_gateway(["Plain."])
    gateway.send("Hello")
    assert gateway.last_stats["cost"] is None and gateway.last_stats["turn_cost"] is None
