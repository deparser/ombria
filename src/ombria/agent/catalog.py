"""The models that Ombria can use: the rich OpenRouter catalog, or the plain list any other provider gives.

For OpenRouter, the catalog also says what the user's OpenRouter account allows.

The models support tools and have at least one endpoint on the zero data retention list of OpenRouter. That list also
holds endpoints with *safety retention*: the provider may keep prompts that its safety filters flag. They are counted
apart, because whether they are used depends on the account, not on the request.

The catalog comes from two public addresses and its requests carry no API key and nothing of the user. Only
``key_policy`` sends the key, to OpenRouter, to read the data policy of the account; it never returns the key.
Other providers are asked with ``provider_models``, which sends their key to their own address only, never follows a
redirect, and reads the model names alone.
"""

import json
import time
import urllib.error
import urllib.request
from typing import Any

MODELS_URL = "https://openrouter.ai/api/v1/models"
ZDR_ENDPOINTS_URL = "https://openrouter.ai/api/v1/endpoints/zdr"
KEY_URL = "https://openrouter.ai/api/v1/key"

# The groups of providers for which an OpenRouter account can require zero data retention, as the key reports them.
LABS = ("anthropic", "openai", "google", "xai", "other")
TIMEOUT_SECONDS = 15
CACHE_SECONDS = 600
PER_MILLION = 1_000_000

# The last list fetched, with the time it was fetched; the lists of other providers by address.
_CACHE: dict[str, Any] = {"time": 0.0, "models": []}
_PROVIDER_CACHE: dict[str, tuple[float, list[dict[str, Any]]]] = {}

# The longest list of models kept from another provider.
MAX_PROVIDER_MODELS = 2000


class CatalogError(Exception):
    """The catalog could not be fetched or read. The message says why, in a few words."""


def _fetch(url: str) -> Any:
    """
    Download a public JSON document.

    :param url: one of the catalog addresses
    :return: the parsed document
    :raises CatalogError: if the network fails or the answer is not JSON
    """
    # a plain request, with a generic client name and no credentials
    request = urllib.request.Request(url, headers={"User-Agent": "ombria-app", "Accept": "application/json"})
    try:
        with urllib.request.urlopen(request, timeout=TIMEOUT_SECONDS) as response:
            return json.load(response)
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as error:
        raise CatalogError("the OpenRouter catalog could not be read; check the connection") from error


def _price(value: Any) -> float | None:
    """
    Turn a price per token into a price per million tokens.

    :param value: the price as OpenRouter writes it, a string of dollars per token
    :return: dollars per million tokens, or None when unknown
    """
    # the catalog uses strings, sometimes missing
    try:
        return round(float(value) * PER_MILLION, 4)
    except (TypeError, ValueError):
        return None


def build_catalog(models: list[dict[str, Any]], zdr_endpoints: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """
    Keep the models that can work with Ombria and describe each in a few fields.

    :param models: the ``data`` of the models document
    :param zdr_endpoints: the ``data`` of the zero-retention endpoints document
    :return: one item per usable model, cheapest first: ``id``, ``name``, ``prompt`` and ``completion`` prices per
        million tokens, ``context``, ``zdr_providers`` (strict zero retention), ``safety_providers`` (zero retention
        but with safety retention) and the reasoning ``efforts``
    """
    # the providers of each model, strict ones apart from those that may keep what their filters flag
    providers: dict[str, set[str]] = {}
    safety: dict[str, set[str]] = {}
    for endpoint in zdr_endpoints:
        identifier, name = str(endpoint.get("model_id")), str(endpoint.get("provider_name"))
        target = safety if endpoint.get("safety_retention") else providers
        target.setdefault(identifier, set()).add(name)
        providers.setdefault(identifier, set())

    # a model must call tools and have a provider that keeps nothing
    catalog = []
    for model in models:
        identifier = model.get("id")
        if "tools" not in (model.get("supported_parameters") or []) or identifier not in providers:
            continue
        pricing = model.get("pricing") or {}
        reasoning = model.get("reasoning") or {}
        catalog.append(
            {
                "id": identifier,
                "name": model.get("name") or identifier,
                "prompt": _price(pricing.get("prompt")),
                "completion": _price(pricing.get("completion")),
                "context": model.get("context_length"),
                "zdr_providers": len(providers[identifier]),
                "safety_providers": len(safety.get(identifier, set()) - providers[identifier]),
                "efforts": list(reasoning.get("supported_efforts") or []),
            }
        )

    # cheapest first, unknown prices last
    return sorted(catalog, key=lambda item: (item["prompt"] is None, item["prompt"] or 0, item["id"]))


def usable_models(refresh: bool = False) -> list[dict[str, Any]]:
    """
    Return the usable models, fetching the catalog at most every ``CACHE_SECONDS``.

    :param refresh: fetch again even when the last list is recent
    :return: the models, see ``build_catalog``
    :raises CatalogError: if the catalog cannot be fetched
    """
    # reuse a recent list
    if not refresh and _CACHE["models"] and time.monotonic() - _CACHE["time"] < CACHE_SECONDS:
        return _CACHE["models"]

    # fetch both documents and combine them
    documents = [_fetch(MODELS_URL), _fetch(ZDR_ENDPOINTS_URL)]
    if not all(isinstance(document, dict) and isinstance(document.get("data"), list) for document in documents):
        raise CatalogError("the OpenRouter catalog has an unexpected shape")
    models, endpoints = (document["data"] for document in documents)
    _CACHE.update(time=time.monotonic(), models=build_catalog(models, endpoints))
    return _CACHE["models"]


def cached_context(model: str) -> int | None:
    """
    Tell how many tokens a model takes in one request, from the catalog already in memory.

    :param model: the model id, as OpenRouter writes it
    :return: the number of tokens, or None when the catalog was not fetched yet or does not know the model
    """
    # no request is made here: this runs when a conversation starts
    found = next((item for item in _CACHE["models"] or [] if item["id"] == model), None)
    return found["context"] if found else None


def key_policy(api_key: str) -> dict[str, Any]:
    """
    Read from OpenRouter what its account allows for this key. The key is sent only to OpenRouter and never returned.

    :param api_key: the OpenRouter API key
    :return: ``zdr_required`` (provider group to true or false, or None when the key cannot tell),
        ``paid_training_off`` and ``free_training_off`` (true, false or None), ``credit_limit`` (whether the key has
        one) and ``expires_at`` (a date or None)
    :raises CatalogError: if OpenRouter refuses the key or cannot be reached
    """
    # the key goes in the header of one request to OpenRouter; errors never carry it
    request = urllib.request.Request(
        KEY_URL,
        headers={"User-Agent": "ombria-app", "Accept": "application/json", "Authorization": f"Bearer {api_key}"},
    )
    try:
        with urllib.request.urlopen(request, timeout=TIMEOUT_SECONDS) as response:
            document = json.load(response)
    except urllib.error.HTTPError as error:
        message = "OpenRouter refused this key" if error.code == 401 else f"OpenRouter answered {error.code}"
        raise CatalogError(message) from None
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError):
        raise CatalogError("OpenRouter could not be reached to read the account; check the connection") from None

    # only the policy, the limit and the expiry: never the label, which holds part of the key
    data = document.get("data") if isinstance(document, dict) else None
    if not isinstance(data, dict):
        raise CatalogError("OpenRouter described the key in an unexpected shape")
    policy = data.get("data_policy") or {}
    required = policy.get("zdr_required")
    return {
        "zdr_required": {lab: bool(required.get(lab)) for lab in LABS} if isinstance(required, dict) else None,
        "paid_training_off": policy.get("paid_model_training_disabled"),
        "free_training_off": policy.get("free_model_training_disabled"),
        "credit_limit": data.get("limit") is not None,
        "expires_at": data.get("expires_at"),
    }


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Refuse every redirect, so a key is never sent to an address other than the one the user chose."""

    def redirect_request(self, req: Any, fp: Any, code: int, msg: str, headers: Any, newurl: str) -> None:
        """
        Refuse the redirect.

        :param req: the request
        :param fp: the answer
        :param code: the status
        :param msg: the reason
        :param headers: the headers of the answer
        :param newurl: where the server wanted to send the request
        :return: nothing
        :raises urllib.error.HTTPError: always
        """
        # the redirect becomes an error the caller reports
        raise urllib.error.HTTPError(req.full_url, code, "redirects are not followed", headers, fp)


def provider_models(name: str, base_url: str, api_key: str | None, refresh: bool = False) -> list[dict[str, Any]]:
    """
    List the models of a provider other than OpenRouter, from its ``/models`` address. Only their names are known.

    :param name: the name of the provider, for the messages
    :param base_url: its OpenAI-compatible address
    :param api_key: its key, or None for a server that needs none; sent to that address only
    :param refresh: fetch again even when the last list is recent
    :return: one item per model, in the shape of ``build_catalog`` with the unknown fields empty, sorted by name
    :raises CatalogError: if the provider refuses, cannot be reached or answers in another shape
    """
    # reuse a recent list of the same address
    cached = _PROVIDER_CACHE.get(base_url)
    if not refresh and cached and time.monotonic() - cached[0] < CACHE_SECONDS:
        return cached[1]

    # one request to the address of the provider, with its key, and no redirects
    headers = {"User-Agent": "ombria-app", "Accept": "application/json"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    request = urllib.request.Request(f"{base_url}/models", headers=headers)
    try:
        with urllib.request.build_opener(_NoRedirect).open(request, timeout=TIMEOUT_SECONDS) as response:
            document = json.load(response)
    except urllib.error.HTTPError as error:
        message = f"{name} refused the key" if error.code in (401, 403) else f"{name} answered {error.code}"
        raise CatalogError(f"{message}; type the model name instead") from None
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError, ValueError):
        raise CatalogError(f"{name} could not be reached to list its models; type the model name instead") from None

    # the OpenAI shape: a list of objects with an id
    data = document.get("data") if isinstance(document, dict) else None
    if not isinstance(data, list):
        raise CatalogError(f"{name} listed its models in an unexpected shape; type the model name instead")
    names = sorted({str(item["id"]) for item in data if isinstance(item, dict) and item.get("id")})
    models = [
        {
            "id": identifier,
            "name": identifier,
            "prompt": None,
            "completion": None,
            "context": None,
            "zdr_providers": None,
            "safety_providers": None,
            "efforts": [],
        }
        for identifier in names[:MAX_PROVIDER_MODELS]
    ]
    _PROVIDER_CACHE[base_url] = (time.monotonic(), models)
    return models
