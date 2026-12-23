"""Tests for the model settings and the catalog of usable models."""

import io
import json
import stat
import urllib.error
from dataclasses import asdict

import pytest

from ombria.agent import catalog
from ombria.agent.catalog import CatalogError, build_catalog, key_policy, provider_models
from ombria.agent.gateway import COMPACT_AT_TOKENS, Gateway
from ombria.agent.providers import find_provider
from ombria.agent.settings import Settings, SettingsError, load_settings, save_settings, validate
from tests.conftest import FakeClient


def test_validate_keeps_good_values_and_defaults():
    """Valid values are kept, empty ones mean the model default."""
    # a full choice and an almost empty one
    chosen = validate(
        {
            "model": "openai/gpt-oss-20b",
            "effort": "low",
            "temperature": "0.3",
            "max_tokens": 4000,
            "sort": "latency",
            "max_tool_iterations": 8,
        }
    )
    assert chosen == Settings(
        "openai/gpt-oss-20b", "low", 0.3, 4000, "latency", 8, models={"openrouter": "openai/gpt-oss-20b"}
    )
    empty = validate({"model": "a/b", "temperature": "", "max_tokens": None})
    assert empty.temperature is None and empty.max_tokens is None and empty.request_options() == {}


@pytest.mark.parametrize(
    "data",
    [
        {"model": "no-slash"},
        {"model": "a/b c"},
        {"effort": "huge"},
        {"sort": "random"},
        {"temperature": 3},
        {"max_tokens": 10},
        {"max_tokens": 1.5},
        {"max_tool_iterations": 0},
        {"temperature": "warm"},
        {"max_tokens": True},
        {"api_key": "x"},
    ],
)
def test_validate_rejects_bad_values(data):
    """Unknown names, bad words and numbers out of bounds are refused."""
    with pytest.raises(SettingsError):
        validate({"model": "a/b", **data})


def test_save_and_load_round_trip_with_private_file(tmp_path):
    """The file is readable only by the user, and the environment still wins for the model."""
    # save, then load with and without the variable
    path = tmp_path / "settings.json"
    save_settings(Settings("mistralai/mistral-nemo", temperature=0.2), path)
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert load_settings(path, env={}).model == "mistralai/mistral-nemo"
    assert load_settings(path, env={"OMBRIA_MODEL": "x/y"}).model == "x/y"
    assert load_settings(tmp_path / "missing.json", env={}) == Settings()

    # a broken file is reported
    path.write_text("{")
    with pytest.raises(SettingsError):
        load_settings(path, env={})


def test_apply_changes_the_next_call():
    """Settings applied to a gateway are used in its next request."""
    # a gateway without masker or tools is enough to build the request options
    gateway = Gateway(masker=None, client=FakeClient([]), model="old/model")
    validate(
        {"model": "new/model", "effort": "high", "max_tokens": 1000, "max_tool_iterations": 3, "sort": "latency"}
    ).apply(gateway)
    assert gateway.model == "new/model" and gateway.effort == "high" and gateway.max_tool_iterations == 3
    assert gateway.request_options == {"max_tokens": 1000} and gateway.sort == "latency"


def test_catalog_keeps_models_with_tools_and_zero_retention():
    """Models without tools or without a zero-retention provider are left out; the cheapest comes first."""
    # three models, one per case
    models = [
        {
            "id": "a/costly",
            "name": "Costly",
            "supported_parameters": ["tools"],
            "pricing": {"prompt": "0.000002", "completion": "0.00001"},
            "context_length": 200000,
            "reasoning": {"supported_efforts": ["low", "high"]},
        },
        {
            "id": "b/cheap",
            "name": "Cheap",
            "supported_parameters": ["tools", "temperature"],
            "pricing": {"prompt": "0.0000001", "completion": "0.0000005"},
        },
        {"id": "c/notools", "name": "No tools", "supported_parameters": ["temperature"], "pricing": {}},
        {"id": "d/nozdr", "name": "No ZDR", "supported_parameters": ["tools"], "pricing": {}},
    ]
    endpoints = [
        {"model_id": "a/costly", "provider_name": "P1"},
        {"model_id": "a/costly", "provider_name": "P2"},
        {"model_id": "b/cheap", "provider_name": "P1"},
        {"model_id": "c/notools", "provider_name": "P1"},
    ]

    # two usable models, cheapest first, with prices per million tokens
    usable = build_catalog(models, endpoints)
    assert [item["id"] for item in usable] == ["b/cheap", "a/costly"]
    assert usable[0]["prompt"] == 0.1 and usable[0]["completion"] == 0.5 and usable[0]["efforts"] == []
    assert usable[1]["zdr_providers"] == 2 and usable[1]["efforts"] == ["low", "high"]


def test_catalog_counts_safety_retention_apart():
    """Endpoints that may keep what safety filters flag are counted apart, and a model with only those is marked."""
    # one model with a strict endpoint and a safety one, one with only a safety endpoint
    models = [
        {"id": "a/mixed", "name": "Mixed", "supported_parameters": ["tools"], "pricing": {}},
        {"id": "b/safety", "name": "Safety", "supported_parameters": ["tools"], "pricing": {}},
    ]
    endpoints = [
        {"model_id": "a/mixed", "provider_name": "P1"},
        {"model_id": "a/mixed", "provider_name": "P2", "safety_retention": True},
        {"model_id": "b/safety", "provider_name": "P2", "safety_retention": True},
    ]

    # the counts tell the two kinds apart
    usable = {item["id"]: item for item in build_catalog(models, endpoints)}
    assert (usable["a/mixed"]["zdr_providers"], usable["a/mixed"]["safety_providers"]) == (1, 1)
    assert (usable["b/safety"]["zdr_providers"], usable["b/safety"]["safety_providers"]) == (0, 1)


class _Answer(io.BytesIO):
    """A fake HTTP answer usable as a context manager, as urlopen returns it."""

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return False


def test_key_policy_reports_the_account_and_never_the_key(monkeypatch):
    """The policy of the account is read with the key, and the answer holds neither the key nor its label."""
    # OpenRouter answers with a policy, a masked label and a limit
    key = "sk-or-v1-" + "4e5f6a7b" * 4
    sent = []
    document = {
        "data": {
            "label": "sk-or-v1-4e5...a7b",
            "limit": 5,
            "expires_at": None,
            "data_policy": {
                "zdr_required": {"anthropic": True, "openai": True, "google": False, "xai": True, "other": True},
                "paid_model_training_disabled": True,
                "free_model_training_disabled": False,
            },
        }
    }

    def fake_urlopen(request, timeout):
        sent.append(request)
        return _Answer(json.dumps(document).encode())

    monkeypatch.setattr("urllib.request.urlopen", fake_urlopen)
    policy = key_policy(key)

    # the key went only in the header of the request to OpenRouter, and the result holds the policy only
    assert sent[0].full_url == "https://openrouter.ai/api/v1/key"
    assert sent[0].get_header("Authorization") == f"Bearer {key}"
    assert policy["zdr_required"]["google"] is False and policy["zdr_required"]["anthropic"] is True
    assert policy["paid_training_off"] is True and policy["free_training_off"] is False
    assert policy["credit_limit"] is True and policy["expires_at"] is None
    assert "sk-or" not in json.dumps(policy)


def test_key_policy_says_when_the_key_is_refused(monkeypatch):
    """A 401 becomes a short message, without the key."""
    # OpenRouter refuses the key
    key = "sk-or-v1-" + "8c9d0e1f" * 4

    def refuse(request, timeout):
        raise urllib.error.HTTPError(request.full_url, 401, "Unauthorized", {}, None)

    monkeypatch.setattr("urllib.request.urlopen", refuse)
    with pytest.raises(CatalogError, match="refused this key") as caught:
        key_policy(key)
    assert key not in str(caught.value) and caught.value.__cause__ is None


def test_providers_and_their_models_are_kept():
    """A provider other than OpenRouter takes any model name, and the model of each provider is remembered."""
    # Ollama with a name without a slash, after OpenRouter
    chosen = validate({"provider": "ollama", "model": "qwen3:8b", "models": {"openrouter": "a/b"}})
    assert chosen.provider == "ollama" and chosen.models == {"openrouter": "a/b", "ollama": "qwen3:8b"}
    assert chosen.active_provider({}).base_url == "http://localhost:11434/v1"

    # an added provider is checked and kept without a trailing slash
    added = validate(
        {"provider": "work", "providers": [{"id": "work", "name": "Work", "base_url": "https://llm.example.invalid/"}]}
    )
    assert added.providers == [{"id": "work", "name": "Work", "base_url": "https://llm.example.invalid"}]


@pytest.mark.parametrize(
    "data",
    [
        {"provider": "nobody"},
        {"providers": [{"id": "work", "name": "Work", "base_url": "http://llm.example.invalid"}]},
        {"providers": [{"id": "env", "name": "Env", "base_url": "https://llm.example.invalid"}]},
        {"provider": "ollama", "model": "two words"},
        {"privacy_confirmed": "openai"},
    ],
)
def test_bad_providers_are_refused(data):
    """Unknown providers, plain http to another computer, a reserved name and bad values are refused."""
    with pytest.raises(SettingsError):
        validate(data)


def test_the_environment_chooses_the_provider_of_a_run(tmp_path):
    """OMBRIA_PROVIDER brings the model last used with it; OMBRIA_BASE_URL wins and is never kept as saved."""
    # saved: OpenRouter, with a model remembered for Mistral
    path = tmp_path / "settings.json"
    save_settings(validate({"models": {"mistral": "mistral-small-latest"}}), path)
    chosen = load_settings(path, env={"OMBRIA_PROVIDER": "mistral"})
    assert chosen.provider == "mistral" and chosen.model == "mistral-small-latest"

    # an address for this run, and a saved "env" without it, which falls back to OpenRouter
    env = {"OMBRIA_BASE_URL": "http://localhost:9000/v1", "OMBRIA_MODEL": "tiny"}
    assert load_settings(path, env=env).active_provider(env).host == "localhost:9000"
    save_settings(validate({"provider": "env", "model": "tiny"}), path)
    assert load_settings(path, env={}).provider == "openrouter"


def test_a_session_needs_a_model_and_the_agreement_for_an_unverified_provider():
    """No model, or a provider that cannot promise zero data retention without the user's agreement, stop a session."""
    openai_settings = validate({"provider": "openai", "model": "fictional-model"})
    provider = openai_settings.active_provider({})
    with pytest.raises(SettingsError, match="confirm"):
        openai_settings.check_ready(provider)
    validate({**asdict(openai_settings), "privacy_confirmed": ["openai"]}).check_ready(provider)
    with pytest.raises(SettingsError, match="choose a model"):
        validate({"provider": "ollama"}).check_ready(find_provider("ollama", []))


def test_models_of_another_provider_are_read_without_redirects(monkeypatch):
    """The list of another provider holds only names, is read with its key at its own address, and errors are words."""
    sent = []

    class Opener:
        """A stand-in for the opener, recording the request."""

        def __init__(self, answer):
            self.answer = answer

        def open(self, request, timeout):
            sent.append(request)
            if isinstance(self.answer, Exception):
                raise self.answer
            return io.BytesIO(json.dumps(self.answer).encode())

    # a list in the OpenAI shape
    answer = {"data": [{"id": "b-model"}, {"id": "a-model"}, {"object": "no id"}]}
    monkeypatch.setattr("urllib.request.build_opener", lambda *handlers: Opener(answer))
    models = provider_models("Work", "https://llm.example.invalid/v1", "fictional-key", refresh=True)
    assert [item["id"] for item in models] == ["a-model", "b-model"] and models[0]["prompt"] is None
    assert sent[0].full_url == "https://llm.example.invalid/v1/models"
    assert sent[0].get_header("Authorization") == "Bearer fictional-key"

    # a refused key is a sentence, without the key
    refused = urllib.error.HTTPError("https://llm.example.invalid/v1/models", 401, "no", {}, None)
    monkeypatch.setattr("urllib.request.build_opener", lambda *handlers: Opener(refused))
    with pytest.raises(CatalogError, match="Work refused the key") as raised:
        provider_models("Work", "https://llm.example.invalid/v1", "fictional-key", refresh=True)
    assert "fictional-key" not in str(raised.value)


def test_the_findings_are_kept_on_disk_unless_the_user_turns_it_off(tmp_path):
    # a missing value means on; an explicit false is kept through a save and a load
    assert Settings().persistent_cache is True and validate({}).persistent_cache is True
    path = tmp_path / "settings.json"
    save_settings(validate({"persistent_cache": False}), path)
    assert load_settings(path, env={}).persistent_cache is False


def test_compaction_point_has_a_default_and_bounds():
    """The point at which a conversation is summarized defaults to the gateway's, and stays within its bounds."""
    # an empty value means the default; a number inside the bounds is kept
    assert validate({"model": "a/b"}).compact_at == COMPACT_AT_TOKENS
    assert validate({"model": "a/b", "compact_at": 30000}).compact_at == 30000

    # too small a number would summarize at every message, too large one would never protect the context
    for bad in (100, 5_000_000, "many"):
        with pytest.raises(SettingsError):
            validate({"model": "a/b", "compact_at": bad})


def test_apply_sets_the_compaction_point_and_the_context_of_the_model(monkeypatch):
    """The gateway gets the point chosen by the user and, on OpenRouter, the context limit of the catalog."""
    # the catalog in memory knows one model
    monkeypatch.setitem(catalog._CACHE, "models", [{"id": "a/known", "context": 32000}])
    gateway = Gateway(masker=None, client=FakeClient([]), model="old/model")
    validate({"model": "a/known", "compact_at": 20000}).apply(gateway)
    assert gateway.compact_at == 20000 and gateway.context_limit == 32000

    # a model the catalog does not know leaves the limit unknown
    validate({"model": "a/unknown"}).apply(gateway)
    assert gateway.context_limit is None
