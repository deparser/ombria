"""Tests for the providers: how each kind of service gets its requests shaped. Nothing goes on the network."""

import json

import httpx
import openai
import pytest

from ombria.agent.providers import (
    DEFAULT_PROVIDER,
    LOCAL_KEY,
    PRESETS,
    TEST_MESSAGE,
    Provider,
    ProviderError,
    build_client,
    check_base_url,
    check_connection,
    custom_provider,
    describe_error,
    find_provider,
    load_provider_key,
    privacy_kind,
    routing_preferences,
    shape_request,
)

IBAN = "IT60X0542811101000000123456"


def provider_of(preset):
    """
    Build a provider of a given kind, at an address that does not exist.

    :param preset: the key of the preset
    :return: the provider
    """
    # a fictional service, so nothing could ever be reached
    return Provider("test", "Test Service", preset, "https://models.example.invalid/v1")


def status_error(status, body, kind=openai.APIStatusError):
    """
    Build the error the OpenAI client raises for an answer with an error status.

    :param status: the HTTP status
    :param body: the parsed body of the answer
    :param kind: the class of the error, such as ``openai.BadRequestError``
    :return: the exception
    """
    # the same shape the client builds from a real answer
    request = httpx.Request("POST", "https://models.example.invalid/v1/chat/completions")
    return kind(f"Error code: {status}", response=httpx.Response(status, request=request), body=body)


def test_privacy_preferences_are_always_on():
    """Whatever the order chosen, zero data retention and no data collection stay in every OpenRouter request."""
    # every order, and no order at all
    for sort in ("price", "throughput", "latency"):
        preferences = routing_preferences(sort)
        assert preferences["zdr"] is True and preferences["data_collection"] == "deny" and preferences["sort"] == sort
    assert routing_preferences(None) == {"zdr": True, "data_collection": "deny"}


def test_openrouter_gets_routing_and_reasoning_in_the_body():
    """OpenRouter receives the privacy preferences, the order and the effort in the extra body."""
    # the default provider is OpenRouter
    arguments = shape_request(DEFAULT_PROVIDER, "high", "price", {"temperature": 0.2, "max_tokens": 500})

    # the options stay as they are, the rest goes in the body
    assert arguments["temperature"] == 0.2 and arguments["max_tokens"] == 500
    assert arguments["extra_body"]["provider"]["zdr"] is True and arguments["extra_body"]["provider"]["sort"] == "price"
    assert arguments["extra_body"]["reasoning"] == {"effort": "high"}


def test_openai_gets_its_own_names_and_no_routing():
    """OpenAI receives the effort as an argument and the length limit under its own name, with no extra body."""
    # the same choices as for OpenRouter
    options = {"max_tokens": 500}
    arguments = shape_request(provider_of("openai"), "low", "price", options)

    # its own names, and nothing that only OpenRouter understands
    assert arguments == {"reasoning_effort": "low", "max_completion_tokens": 500}
    assert options == {"max_tokens": 500}


@pytest.mark.parametrize("preset", ["openai-compatible", "local"])
def test_generic_services_get_only_the_options(preset):
    """A generic or local service receives the sampling options and nothing else."""
    # an effort and an order are chosen, but these services do not understand them
    arguments = shape_request(provider_of(preset), "high", "latency", {"temperature": 0.5})
    assert arguments == {"temperature": 0.5}


@pytest.mark.parametrize("preset", sorted(PRESETS))
def test_nothing_sensitive_reaches_any_provider(preset, make_gateway):
    """Whatever the provider, no original value is anywhere in the arguments given to the client."""
    # a message with private values, sent with every option set
    gateway, client = make_gateway(
        ["ok"], provider=provider_of(preset), effort="high", sort="price", request_options={"max_tokens": 300}
    )
    gateway.send(f"Mi chiamo Mario Rossi, il mio IBAN è {IBAN}.")

    # the whole request, not only the messages, holds placeholders and no original value
    sent = json.dumps(client.requests[0], ensure_ascii=False)
    assert "Mario Rossi" not in sent and IBAN not in sent
    assert "<PERSON_1>" in sent and "<IBAN_1>" in sent


def test_client_goes_only_to_the_provider_without_redirects():
    """The client is pointed at the address of the provider and never follows a redirect elsewhere."""
    # a fictional key of the right length
    client = build_client(provider_of("openai-compatible"), "fictional-key-" + "0" * 20)
    assert str(client.base_url).startswith("https://models.example.invalid/v1")
    assert client._client.follow_redirects is False


def test_errors_name_the_provider():
    """A generic service is named in its errors, without the advice that only fits OpenRouter."""
    # an empty account, an unknown model and a failure of the server
    service = provider_of("openai-compatible")
    credits = describe_error(status_error(402, {"message": "pay"}), service)
    missing = describe_error(status_error(404, {}), service)
    failed = describe_error(status_error(503, {}), service)

    # the name of the service everywhere, and no OpenRouter page or zero retention advice
    assert credits == "Your Test Service account has no credits left. Test Service says: pay"
    assert "Test Service does not know this model" in missing and "zero data retention" not in missing
    assert failed == "Test Service failed (503): try again in a moment"


def test_openrouter_errors_keep_their_advice():
    """OpenRouter errors still point to the credits page and to zero data retention."""
    # the default provider is OpenRouter
    assert "openrouter.ai/settings/credits" in describe_error(status_error(402, {}))
    assert "zero data retention" in describe_error(status_error(404, {}))
    assert describe_error(status_error(502, {})) == "OpenRouter or the provider failed (502): try again in a moment"


@pytest.mark.parametrize(
    "url",
    [
        "http://models.example.invalid/v1",
        "ftp://models.example.invalid",
        "https://user:secret@models.example.invalid/v1",
        "https://models.example.invalid/v1?key=x",
        "models.example.invalid/v1",
    ],
)
def test_addresses_that_hide_or_expose_requests_are_refused(url):
    """Plain http to another computer, credentials, queries and addresses without a scheme are refused."""
    with pytest.raises(ProviderError):
        check_base_url(url)


def test_a_server_on_this_computer_is_local_and_needs_no_key():
    """An address on this computer may use http, is local, and needs no key; a remote one is unverified."""
    # the same kind of profile, on this computer and on the network
    local = custom_provider("mine", "My server", "http://127.0.0.1:8000/v1/")
    remote = custom_provider("work", "Work gateway", "https://llm.example.invalid/v1")
    assert local.base_url == "http://127.0.0.1:8000/v1" and local.preset == "local" and not local.needs_key
    assert privacy_kind(local) == "local" and privacy_kind(remote) == "unverified" and remote.needs_key
    assert privacy_kind(DEFAULT_PROVIDER) == "zdr"

    # a built-in identifier cannot be taken
    with pytest.raises(ProviderError):
        custom_provider("openai", "Fake", "https://llm.example.invalid/v1")


def test_providers_are_found_by_identifier():
    """Built-in providers, added ones and the one of OMBRIA_BASE_URL are found; an unknown one is an error."""
    profiles = [{"id": "work", "name": "Work", "base_url": "https://llm.example.invalid/v1"}]
    assert find_provider("ollama", profiles).base_url == "http://localhost:11434/v1"
    assert find_provider("work", profiles).host == "llm.example.invalid"
    from_env = find_provider("env", [], {"OMBRIA_BASE_URL": "https://llm.example.invalid/v1"})
    assert from_env.key_env == ("OMBRIA_API_KEY",) and from_env.host == "llm.example.invalid"
    with pytest.raises(ProviderError):
        find_provider("env", [], {})


def test_a_local_provider_without_a_key_gets_a_stand_in(tmp_path):
    """A provider that needs no key works without one; one that needs a key reports it missing."""
    ollama = find_provider("ollama", [])
    assert load_provider_key(ollama, tmp_path, {}) == LOCAL_KEY
    with pytest.raises(FileNotFoundError, match="OPENAI_API_KEY"):
        load_provider_key(find_provider("openai", []), tmp_path, {})


def test_an_effort_the_service_does_not_accept_is_left_out():
    """OpenAI does not get an effort it does not know."""
    assert shape_request(provider_of("openai"), "xhigh", None, {}) == {}


def test_connection_check_sends_only_fixed_words():
    """The check sends fixed text with a tool; a refused tool is tried again without it; a failure is a sentence."""
    from tests.conftest import FakeClient

    # a model that accepts the tool
    client = FakeClient(["ok"])
    result = check_connection(provider_of("local"), client, "fictional-model")
    assert result["ok"] and result["tools"]
    assert client.requests[0]["messages"] == [{"role": "user", "content": TEST_MESSAGE}]

    # a model that refuses tools, and a server that refuses the key
    refused = status_error(400, {"message": "tools not supported"}, openai.BadRequestError)
    assert check_connection(provider_of("local"), FakeClient([refused, "ok"]), "m")["tools"] is False
    request = httpx.Request("POST", "http://localhost:11434/v1/chat/completions")
    unreachable = check_connection(
        find_provider("ollama", []), FakeClient([openai.APIConnectionError(request=request)]), "m"
    )
    assert "check that the server is running" in unreachable["error"] and "localhost:11434" in unreachable["error"]
    failed = check_connection(provider_of("local"), FakeClient([status_error(401, {})]), "m")
    assert failed == {"ok": False, "error": "Test Service refused the API key: check it in Settings"}
