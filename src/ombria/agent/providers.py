"""The services that answer as a model, and how each one wants its requests shaped.

A *provider* says where requests go (a name and an address). Its *preset* says how that service behaves: which extra
parameters it understands, what the answer length is called, and how its errors are put into words. The gateway masks
every message first and asks the preset to shape the request after: shaping adds parameters, never content.

Some providers are built in; the user can add others (a company gateway, a local server) by address. The key of a
provider is sent only to the address of that provider.
"""

import ipaddress
import re
import time
import urllib.parse
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import openai
from openai import OpenAI

from ombria.config.files import API_KEY_ENV, KEYS_DIR, api_key_source, key_path, load_api_key

OPENROUTER_BASE_URL = "https://openrouter.ai/api/v1"

# The reasoning efforts OpenRouter accepts, and those OpenAI accepts.
OPENROUTER_EFFORTS = ("none", "low", "medium", "high", "xhigh", "max")
OPENAI_EFFORTS = ("low", "medium", "high")

# A local server ignores the key, but the client needs one: this stands in for it.
LOCAL_KEY = "no-key"

# Hosts that are this computer: the only ones that may be reached over plain http.
LOOPBACK_NAMES = ("localhost",)

# What the user may call a provider they add, and the identifiers that are taken.
PROVIDER_ID_PATTERN = re.compile(r"^[a-z0-9][a-z0-9-]{0,31}$")

# The provider described by the environment for one run (``OMBRIA_BASE_URL``), and the variables it reads.
ENV_PROVIDER_ID = "env"
BASE_URL_ENV = "OMBRIA_BASE_URL"
ENV_KEY_ENV = "OMBRIA_API_KEY"

# Ask OpenRouter to route only to providers with zero data retention, and never to providers that collect data.
PRIVACY_PREFERENCES: dict[str, Any] = {"zdr": True, "data_collection": "deny"}

# How long one call may take before it fails, and how many times a failed call is tried again.
REQUEST_TIMEOUT_SECONDS = 180
MAX_RETRIES = 1

# What the user reads when a provider answers with an error, by HTTP status; ``{name}`` is the name of the provider.
# The server's own words follow, when it gave some; a refused key never repeats them, because they may quote the key.
STATUS_MESSAGES: dict[int, str] = {
    400: "{name} refused the request",
    401: "{name} refused the API key: check it in Settings",
    402: "Your {name} account has no credits left",
    403: "{name} blocked the request",
    404: "{name} does not know this model: choose another model in the settings",
    408: "{name} took too long to answer: try again",
    413: "The conversation is too long for this model: summarize it with /compact or start a new chat",
    429: "Too many requests to {name}: wait a minute and try again",
}

# Above this status the fault is on the side of the provider.
SERVER_ERROR_STATUS = 500

# The words of the server are cut to this length in a message.
MAX_SERVER_TEXT_CHARS = 300


@dataclass(frozen=True)
class Preset:
    """
    How one kind of service behaves.

    :ivar routing: whether requests carry the OpenRouter ``provider`` preferences (zero data retention, order)
    :ivar effort_style: how the reasoning effort is sent: ``reasoning`` (an object in the body, as OpenRouter wants),
        ``reasoning_effort`` (a top-level argument, as OpenAI wants), or None when it is not sent
    :ivar max_tokens_field: the name of the argument that limits the length of the answer
    :ivar status_messages: sentences that replace those of ``STATUS_MESSAGES`` for this kind of service
    :ivar server_error: the sentence for an error status of 500 and above, with ``{name}`` and ``{status}``
    :ivar efforts: the reasoning efforts this kind of service accepts; empty when it takes none
    """

    routing: bool = False
    effort_style: str | None = None
    efforts: tuple[str, ...] = ()
    max_tokens_field: str = "max_tokens"
    status_messages: dict[int, str] = field(default_factory=dict)
    server_error: str = "{name} failed ({status}): try again in a moment"


# The kinds of service Ombria knows. A local server and any other OpenAI-compatible service take no extra parameters.
PRESETS: dict[str, Preset] = {
    "openrouter": Preset(
        routing=True,
        effort_style="reasoning",
        efforts=OPENROUTER_EFFORTS,
        status_messages={
            402: "Your {name} account has no credits left: add some at openrouter.ai/settings/credits",
            404: "This model is gone, or no provider serves it with tools and zero data retention: choose another "
            "model in the settings",
            429: "Too many requests to {name} or to the provider: wait a minute and try again",
        },
        server_error="{name} or the provider failed ({status}): try again in a moment",
    ),
    "openai": Preset(effort_style="reasoning_effort", max_tokens_field="max_completion_tokens", efforts=OPENAI_EFFORTS),
    "openai-compatible": Preset(),
    "local": Preset(),
}


@dataclass(frozen=True)
class Provider:
    """
    A service that answers as a model.

    :ivar id: a short identifier, such as ``openrouter``
    :ivar name: the name the user reads, in the window and in error messages
    :ivar preset: the key of its behaviour in ``PRESETS``
    :ivar base_url: the address of its OpenAI-compatible API
    :ivar key_env: the environment variables that may hold its key, tried in order
    :ivar needs_key: False for a server that answers without a key, such as a local one
    :ivar key_url: where the user gets a key, or empty
    :ivar custom: True for a provider the user added
    """

    id: str
    name: str
    preset: str
    base_url: str
    key_env: tuple[str, ...] = ()
    needs_key: bool = True
    key_url: str = ""
    custom: bool = False

    @property
    def host(self) -> str:
        """
        Return the host requests go to, for the user to see.

        :return: the host name of the address, with its port when there is one
        """
        # the network location of the address
        return urllib.parse.urlsplit(self.base_url).netloc


# The provider used until the user chooses another one.
DEFAULT_PROVIDER = Provider(
    "openrouter", "OpenRouter", "openrouter", OPENROUTER_BASE_URL, (API_KEY_ENV,), key_url="openrouter.ai/keys"
)

# The providers Ombria knows by name. The services other than OpenRouter and OpenAI are reached through their
# OpenAI-compatible addresses; the local servers are expected at their usual ports.
BUILTIN_PROVIDERS: tuple[Provider, ...] = (
    DEFAULT_PROVIDER,
    Provider(
        "openai",
        "OpenAI",
        "openai",
        "https://api.openai.com/v1",
        ("OPENAI_API_KEY",),
        key_url="platform.openai.com/api-keys",
    ),
    Provider(
        "anthropic",
        "Anthropic",
        "openai-compatible",
        "https://api.anthropic.com/v1",
        ("ANTHROPIC_API_KEY",),
        key_url="console.anthropic.com/settings/keys",
    ),
    Provider(
        "gemini",
        "Google Gemini",
        "openai-compatible",
        "https://generativelanguage.googleapis.com/v1beta/openai",
        ("GEMINI_API_KEY",),
        key_url="aistudio.google.com/apikey",
    ),
    Provider(
        "mistral",
        "Mistral",
        "openai-compatible",
        "https://api.mistral.ai/v1",
        ("MISTRAL_API_KEY",),
        key_url="console.mistral.ai/api-keys",
    ),
    Provider("ollama", "Ollama (local)", "local", "http://localhost:11434/v1", needs_key=False),
    Provider("lmstudio", "LM Studio (local)", "local", "http://localhost:1234/v1", needs_key=False),
)


class SetupError(ValueError):
    """Something must be set before a model can be called. The message tells the user what to do."""


class ProviderError(SetupError):
    """A provider is unknown or its address is not allowed. The message says why."""


def is_loopback(host: str) -> bool:
    """
    Tell whether a host is this computer.

    :param host: a host name or address, without port
    :return: True for ``localhost`` and the loopback addresses
    """
    # a name, or an address of the loopback range
    if host.lower() in LOOPBACK_NAMES:
        return True
    try:
        return ipaddress.ip_address(host.strip("[]")).is_loopback
    except ValueError:
        return False


def check_base_url(url: str) -> str:
    """
    Check the address of a provider the user added.

    Only https is allowed, except on this computer, so the key and the masked messages never travel in clear on a
    network. Credentials, queries and fragments are refused, because they would hide where requests really go.

    :param url: the address as the user typed it
    :return: the address without a trailing slash
    :raises ProviderError: if the address is not allowed
    """
    # read the parts of the address
    url = url.strip()
    parts = urllib.parse.urlsplit(url)
    host = parts.hostname or ""
    if parts.scheme not in ("https", "http") or not host:
        raise ProviderError("the address must start with https:// and name a host")

    # plain http only on this computer, and nothing that hides the destination
    if parts.scheme == "http" and not is_loopback(host):
        raise ProviderError("the address must use https://, unless the server runs on this computer")
    if parts.username or parts.password or parts.query or parts.fragment:
        raise ProviderError("the address must not hold a user name, a password, a query or a fragment")
    return url.rstrip("/")


def custom_provider(identifier: str, name: str, base_url: str, key_env: tuple[str, ...] = ()) -> Provider:
    """
    Build a provider the user added. A server on this computer is treated as local and needs no key.

    :param identifier: its identifier, also the name of its key file
    :param name: the name the user reads
    :param base_url: its OpenAI-compatible address
    :param key_env: environment variables that may hold its key
    :return: the provider
    :raises ProviderError: if the identifier is taken or not allowed, the name is empty, or the address is not allowed
    """
    # a short identifier that is not one of the built-in ones, and a name
    if not PROVIDER_ID_PATTERN.match(identifier) or identifier in {item.id for item in BUILTIN_PROVIDERS}:
        raise ProviderError(f"{identifier!r} cannot name a provider: use lowercase letters, digits and dashes")
    if not name.strip():
        raise ProviderError("a provider needs a name")

    # the address decides whether it is local
    address = check_base_url(base_url)
    local = is_loopback(urllib.parse.urlsplit(address).hostname or "")
    return Provider(
        identifier,
        name.strip(),
        "local" if local else "openai-compatible",
        address,
        key_env,
        needs_key=not local,
        custom=True,
    )


def find_provider(identifier: str, profiles: list[dict[str, str]], env: Mapping[str, str] | None = None) -> Provider:
    """
    Find a provider by identifier: a built-in one, one the user added, or the one of the environment.

    :param identifier: the identifier
    :param profiles: the providers the user added, as saved: ``id``, ``name`` and ``base_url``
    :param env: environment variables, for the provider of ``OMBRIA_BASE_URL``; None or empty for none
    :return: the provider
    :raises ProviderError: if no provider has that identifier, or its saved address is no longer allowed
    """
    # the provider of the environment exists only while the variable is set
    env = env or {}
    if identifier == ENV_PROVIDER_ID and env.get(BASE_URL_ENV):
        name = f"{urllib.parse.urlsplit(env[BASE_URL_ENV].strip()).netloc} ({BASE_URL_ENV})"
        return custom_provider(ENV_PROVIDER_ID, name, env[BASE_URL_ENV], (ENV_KEY_ENV,))

    # the built-in providers first, then those the user added
    for provider in BUILTIN_PROVIDERS:
        if provider.id == identifier:
            return provider
    for profile in profiles:
        if profile.get("id") == identifier:
            return custom_provider(identifier, str(profile.get("name", "")), str(profile.get("base_url", "")))
    raise ProviderError(f"there is no provider {identifier!r}: choose one in the settings")


def privacy_kind(provider: Provider) -> str:
    """
    Tell what Ombria can promise about what the provider keeps.

    :param provider: the provider
    :return: ``zdr`` (every request asks for zero data retention, as on OpenRouter), ``local`` (the server is this
        computer) or ``unverified`` (retention depends on the account with the provider, which Ombria cannot check)
    """
    # only OpenRouter takes the preference per request; a local server keeps everything on this computer
    if PRESETS[provider.preset].routing:
        return "zdr"
    if is_loopback(urllib.parse.urlsplit(provider.base_url).hostname or ""):
        return "local"
    return "unverified"


def load_provider_key(provider: Provider, keys_dir: Path = KEYS_DIR, env: Mapping[str, str] | None = None) -> str:
    """
    Read the key of a provider: from its environment variables, or from its own key file.

    :param provider: the provider
    :param keys_dir: the folder of the key files
    :param env: environment variables, or None to use the real environment
    :return: the key; a stand-in for a provider that needs none and has none
    :raises FileNotFoundError: if the provider needs a key and none is set
    :raises PermissionError: if its key file is readable by other users
    """
    # a provider that needs no key still uses one when the user set it
    try:
        return load_api_key(key_path(provider.id, keys_dir), env, provider.key_env)
    except FileNotFoundError:
        if provider.needs_key:
            raise
        return LOCAL_KEY


def provider_key_source(provider: Provider, keys_dir: Path = KEYS_DIR, env: Mapping[str, str] | None = None) -> str:
    """
    Tell where the key of a provider comes from, without reading it.

    :param provider: the provider
    :param keys_dir: the folder of the key files
    :param env: environment variables, or None to use the real environment
    :return: ``environment``, ``key file``, ``secrets`` (saved by the window) or ``none``
    """
    # the same order as the loader
    return api_key_source(key_path(provider.id, keys_dir), env, provider.key_env)


def build_client(provider: Provider, api_key: str) -> OpenAI:
    """
    Create the client that talks to a provider.

    Redirects are not followed, so a request and its key never go to an address other than the provider's.

    :param provider: the provider
    :param api_key: the API key of the provider
    :return: an OpenAI-compatible client pointed at the provider
    """
    # point the client to the provider, with a limit on how long a call may hang and no redirects
    return OpenAI(
        base_url=provider.base_url,
        api_key=api_key,
        timeout=REQUEST_TIMEOUT_SECONDS,
        max_retries=MAX_RETRIES,
        http_client=openai.DefaultHttpxClient(follow_redirects=False),
    )


def routing_preferences(sort: str | None) -> dict[str, Any]:
    """
    Build the OpenRouter routing preferences: the fixed privacy ones, plus the chosen order when there is one.

    :param sort: the order in which allowed providers are tried (``price``, ``throughput``, ``latency``), or None
    :return: the ``provider`` object of an OpenRouter request
    """
    # privacy first, then the order among the providers that respect it
    if sort is None:
        return dict(PRIVACY_PREFERENCES)
    return {**PRIVACY_PREFERENCES, "allow_fallbacks": True, "sort": sort}


def shape_request(provider: Provider, effort: str | None, sort: str | None, options: dict[str, Any]) -> dict[str, Any]:
    """
    Turn the chosen settings into the arguments a provider understands. Only parameters are added, never content.

    :param provider: the provider the request goes to
    :param effort: the reasoning effort, or None for the model default; dropped when this service does not accept it
    :param sort: the OpenRouter order of providers, or None for the default; ignored by other services
    :param options: the chosen sampling options, such as ``temperature`` and ``max_tokens``
    :return: the keyword arguments to add to the call
    """
    # the sampling options, with the length limit under the name this service uses
    preset = PRESETS[provider.preset]
    arguments = dict(options)
    if "max_tokens" in arguments and preset.max_tokens_field != "max_tokens":
        arguments[preset.max_tokens_field] = arguments.pop("max_tokens")

    # the routing preferences and the effort, each where this service expects it
    extra_body: dict[str, Any] = {}
    if preset.routing:
        extra_body["provider"] = routing_preferences(sort)
    effort = effort if effort in preset.efforts else None
    if effort and preset.effort_style == "reasoning":
        extra_body["reasoning"] = {"effort": effort}
    if effort and preset.effort_style == "reasoning_effort":
        arguments["reasoning_effort"] = effort

    # a service that takes nothing extra gets no extra body at all
    if extra_body:
        arguments["extra_body"] = extra_body
    return arguments


def describe_error(error: Exception, provider: Provider = DEFAULT_PROVIDER) -> str:
    """
    Describe a failed call to the model in words for the user, never repeating anything that could hold the API key.

    :param error: the exception raised by the client, or while reading the API key
    :param provider: the provider that was called
    :return: one sentence, followed by the words of the server when they help
    """
    # no network, or no answer in time: nothing came back from the server
    name = provider.name
    if isinstance(error, openai.APITimeoutError):
        return f"{name} did not answer within {REQUEST_TIMEOUT_SECONDS} seconds: try again, or choose a faster model"
    if isinstance(error, openai.APIConnectionError) and privacy_kind(provider) == "local":
        return f"Cannot reach {name} at {provider.host}, so nothing was sent: check that the server is running"
    if isinstance(error, openai.APIConnectionError):
        return f"Cannot reach {name}, so nothing was sent: check the internet connection and try again"

    # an answer with an error status: a known status has its own sentence, a server error says it is not your fault
    if isinstance(error, openai.APIStatusError):
        preset = PRESETS[provider.preset]
        messages = {**STATUS_MESSAGES, **preset.status_messages}
        if error.status_code == 401:
            return messages[401].format(name=name)
        if error.status_code >= SERVER_ERROR_STATUS:
            sentence = preset.server_error.format(name=name, status=error.status_code)
        else:
            sentence = messages.get(error.status_code, "{name} answered with an error ({status})").format(
                name=name, status=error.status_code
            )
        body = error.body if isinstance(error.body, dict) else {}
        detail = str(body.get("message") or "").strip()[:MAX_SERVER_TEXT_CHARS]
        return f"{sentence}. {name} says: {detail}" if detail else sentence

    # a missing or unreadable key, or a setting to fix, keep their own message, which says what to do
    if isinstance(error, (FileNotFoundError, PermissionError, SetupError)):
        return str(error)
    return f"{type(error).__name__}: {error}"


# The only text a connection test sends: fixed words of this program, never anything of the user.
TEST_MESSAGE = "Reply with the single word: ok"
TEST_TOOL: dict[str, Any] = {
    "type": "function",
    "function": {
        "name": "ping",
        "description": "Answer ping.",
        "parameters": {"type": "object", "properties": {}},
    },
}


def check_connection(provider: Provider, client: Any, model: str) -> dict[str, Any]:
    """
    Tell whether a provider answers with a model, and whether the model accepts tools, with one tiny request.

    The request holds only fixed text of this program, so nothing of the user or of the project leaves.

    :param provider: the provider
    :param client: a client of that provider, see ``build_client``
    :param model: the model to try
    :return: ``ok`` true with ``tools`` (whether tools were accepted) and ``seconds``, or ``ok`` false with ``error``
    """
    # first with a tool, as the agent needs; a refusal of the tool is tried again without it
    started = time.monotonic()
    messages = [{"role": "user", "content": TEST_MESSAGE}]
    arguments = shape_request(provider, None, None, {})
    try:
        try:
            client.chat.completions.create(model=model, messages=messages, tools=[TEST_TOOL], **arguments)
            tools = True
        except openai.BadRequestError:
            client.chat.completions.create(model=model, messages=messages, **arguments)
            tools = False
    except Exception as error:  # noqa: BLE001 - every failure becomes a sentence for the user
        return {"ok": False, "error": describe_error(error, provider)}

    # how it went
    return {"ok": True, "tools": tools, "seconds": round(time.monotonic() - started, 2)}
