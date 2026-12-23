"""The model settings chosen by the user: which provider and model, how it reasons and how requests are routed.

They are saved in ``~/.ombria/settings.json`` and shared by the app and the command line. The file never holds an
API key. On OpenRouter the privacy preferences (zero data retention, no data collection) are not settings: they are
always on. A provider that cannot promise them is used only after the user confirmed it once.
"""

import json
import os
from dataclasses import asdict, dataclass, field, fields
from pathlib import Path
from typing import Any

from ombria.agent.catalog import cached_context
from ombria.agent.gateway import COMPACT_AT_TOKENS, MAX_TOOL_ITERATIONS, Gateway
from ombria.agent.providers import (
    BASE_URL_ENV,
    BUILTIN_PROVIDERS,
    DEFAULT_PROVIDER,
    ENV_PROVIDER_ID,
    OPENROUTER_EFFORTS,
    PRESETS,
    Provider,
    ProviderError,
    SetupError,
    custom_provider,
    find_provider,
    privacy_kind,
)
from ombria.config.files import CONFIG_DIR, DEFAULT_MODEL, MODEL_ENV, write_private_file

SETTINGS_PATH = CONFIG_DIR / "settings.json"

# The variable that chooses the provider for one run, by identifier.
PROVIDER_ENV = "OMBRIA_PROVIDER"

# The accepted values: every effort a provider knows, and the orders in which OpenRouter tries its providers.
EFFORTS = OPENROUTER_EFFORTS
SORTS = ("price", "throughput", "latency")

# Bounds of the numbers, so a typo cannot make a call very long or very expensive.
MAX_TOKENS_RANGE = (256, 200_000)
TEMPERATURE_RANGE = (0.0, 2.0)
TOOL_ITERATIONS_RANGE = (1, 50)
COMPACT_AT_RANGE = (10_000, 1_000_000)


class SettingsError(SetupError):
    """A setting is not valid. The message says which one and why."""


@dataclass(frozen=True)
class Settings:
    """
    What the user chose for the model.

    :ivar model: the model of the active provider, as it writes it, for example ``anthropic/claude-haiku-5.5`` on
        OpenRouter; empty when none was chosen yet
    :ivar effort: the reasoning effort, or None for the model default
    :ivar temperature: the sampling temperature, or None for the model default
    :ivar max_tokens: the longest answer, or None for the model default
    :ivar sort: the order in which allowed providers are tried: ``price``, ``throughput`` or ``latency``
    :ivar max_tool_iterations: how many rounds of tool calls one message may use
    :ivar compact_at: the size of the conversation, in prompt tokens, past which the older messages are summarized
    :ivar persistent_cache: whether the findings of the masking are kept on disk between sessions, in the ``.ombria``
        folder of this computer (positions and kinds only, under a key that stays there); on unless the user turns
        it off
    :ivar provider: the identifier of the active provider
    :ivar models: the last model chosen for each provider, so switching back does not lose it
    :ivar providers: the providers the user added: ``id``, ``name`` and ``base_url``
    :ivar privacy_confirmed: the providers the user agreed to use although Ombria cannot check what they keep
    """

    model: str = DEFAULT_MODEL
    effort: str | None = None
    temperature: float | None = None
    max_tokens: int | None = None
    sort: str = "price"
    max_tool_iterations: int = MAX_TOOL_ITERATIONS
    compact_at: int = COMPACT_AT_TOKENS
    persistent_cache: bool = True
    provider: str = DEFAULT_PROVIDER.id
    models: dict[str, str] = field(default_factory=lambda: {DEFAULT_PROVIDER.id: DEFAULT_MODEL})
    providers: list[dict[str, str]] = field(default_factory=list)
    privacy_confirmed: list[str] = field(default_factory=list)

    def active_provider(self, env: dict[str, str] | None = None) -> Provider:
        """
        Find the provider these settings use.

        :param env: environment variables, or None to use the real environment
        :return: the provider
        :raises SettingsError: if it is unknown or its address is no longer allowed
        """
        # the environment describes the provider of one run
        env = os.environ if env is None else env
        try:
            return find_provider(self.provider, self.providers, env)
        except ProviderError as error:
            raise SettingsError(str(error)) from None

    def check_ready(self, provider: Provider) -> None:
        """
        Make sure a session can start with a provider: a model is chosen, and its privacy was confirmed if needed.

        :param provider: the active provider
        :return: nothing
        :raises SettingsError: if no model is chosen, or the user has not confirmed a provider that cannot promise
            zero data retention
        """
        # a provider other than OpenRouter has no default model
        if not self.model:
            raise SettingsError(f"choose a model for {provider.name} in the settings")

        # what such a provider keeps depends on the account with it, so the user agrees once
        if privacy_kind(provider) == "unverified" and provider.id not in self.privacy_confirmed:
            raise SettingsError(
                f"Ombria cannot check what {provider.name} keeps of your requests: confirm it once in the settings, "
                "or with --confirm-provider on the command line"
            )

    def request_options(self) -> dict[str, Any]:
        """
        Build the sampling arguments sent with every call.

        :return: only the options that were chosen
        """
        # unset options are left to the model
        options: dict[str, Any] = {}
        if self.temperature is not None:
            options["temperature"] = self.temperature
        if self.max_tokens is not None:
            options["max_tokens"] = self.max_tokens
        return options

    def apply(self, gateway: Gateway) -> None:
        """
        Use these settings in a gateway, also in the middle of a conversation.

        :param gateway: the gateway
        :return: nothing
        """
        # the next call uses the new model and options
        gateway.model = self.model
        gateway.effort = self.effort
        gateway.request_options = self.request_options()
        gateway.sort = self.sort
        gateway.max_tool_iterations = self.max_tool_iterations
        gateway.compact_at = self.compact_at

        # the catalog of OpenRouter knows how much each of its models takes; other providers do not say
        gateway.context_limit = cached_context(self.model) if PRESETS[gateway.provider.preset].routing else None


def _number(value: Any, name: str, kind: type, bounds: tuple[float, float]) -> Any:
    """
    Check an optional number.

    :param value: the value, None or empty for the model default
    :param name: the setting, for the message
    :param kind: ``int`` or ``float``
    :param bounds: the smallest and largest value allowed
    :return: the number, or None
    :raises SettingsError: if it is not a number of that kind or is out of bounds
    """
    # empty means "model default"; booleans are not numbers here
    if value is None or value == "":
        return None
    try:
        number = kind(value)
    except (TypeError, ValueError) as error:
        raise SettingsError(f"{name} must be a number") from error
    if isinstance(value, bool) or (kind is int and float(value) != number):
        raise SettingsError(f"{name} must be a whole number")
    if not bounds[0] <= number <= bounds[1]:
        raise SettingsError(f"{name} must be between {bounds[0]} and {bounds[1]}")
    return number


def _flag(value: Any, name: str, default: bool = False) -> bool:
    """
    Check a true or false setting.

    :param value: the value, or None when missing
    :param name: the name of the setting, for the message
    :param default: what a missing value means
    :return: the value; ``default`` when missing
    :raises SettingsError: if the value is not a boolean
    """
    # only real booleans: a text like "false" would be true
    if value is None:
        return default
    if not isinstance(value, bool):
        raise SettingsError(f"{name} must be true or false")
    return value


def validate(data: dict[str, Any]) -> Settings:
    """
    Turn what the window or the file gives into settings, checking every value.

    :param data: the values by name; missing names keep their default
    :return: the settings
    :raises SettingsError: if a name is unknown or a value is not valid
    """
    # only the known names
    unknown = set(data) - {item.name for item in fields(Settings)}
    if unknown:
        raise SettingsError(f"unknown settings: {sorted(unknown)}")
    defaults = Settings()

    # the providers the user added, then the active one
    profiles = _profiles(data.get("providers"))
    provider = str(data.get("provider") or defaults.provider).strip()
    known = {item.id for item in BUILTIN_PROVIDERS} | {item["id"] for item in profiles} | {ENV_PROVIDER_ID}
    if provider not in known:
        raise SettingsError(f"there is no provider {provider!r}: choose one in the settings")

    # the model has no blanks; on OpenRouter it is an id like "vendor/name" and has a default
    model = str(data.get("model") or "").strip()
    if provider == DEFAULT_PROVIDER.id:
        model = model or DEFAULT_MODEL
        if "/" not in model:
            raise SettingsError("model must be an OpenRouter id such as anthropic/claude-haiku-5.5")
    if any(char.isspace() for char in model):
        raise SettingsError("model must not contain blanks")

    # the model of each provider, the active one included, and the providers the user confirmed
    models = _texts(data.get("models") or {}, "models")
    if model:
        models[provider] = model
    confirmed = data.get("privacy_confirmed") or []
    if not isinstance(confirmed, list) or not all(isinstance(item, str) for item in confirmed):
        raise SettingsError("privacy_confirmed must be a list of provider names")

    # the effort and the order are words from a list
    effort = data.get("effort") or None
    if effort is not None and effort not in EFFORTS:
        raise SettingsError(f"effort must be one of {', '.join(EFFORTS)}")
    sort = data.get("sort") or defaults.sort
    if sort not in SORTS:
        raise SettingsError(f"sort must be one of {', '.join(SORTS)}")

    # the numbers, within their bounds
    iterations = _number(data.get("max_tool_iterations"), "max_tool_iterations", int, TOOL_ITERATIONS_RANGE)
    compact_at = _number(data.get("compact_at"), "compact_at", int, COMPACT_AT_RANGE)
    return Settings(
        model=model,
        effort=effort,
        sort=sort,
        temperature=_number(data.get("temperature"), "temperature", float, TEMPERATURE_RANGE),
        max_tokens=_number(data.get("max_tokens"), "max_tokens", int, MAX_TOKENS_RANGE),
        max_tool_iterations=defaults.max_tool_iterations if iterations is None else iterations,
        compact_at=defaults.compact_at if compact_at is None else compact_at,
        persistent_cache=_flag(data.get("persistent_cache"), "persistent_cache", defaults.persistent_cache),
        provider=provider,
        models=models,
        providers=profiles,
        privacy_confirmed=sorted(set(confirmed)),
    )


def _texts(value: Any, name: str) -> dict[str, str]:
    """
    Check a mapping of names to texts without blanks.

    :param value: the value from the file or the window
    :param name: the name of the setting, for the message
    :return: a copy of the mapping
    :raises SettingsError: if it is not such a mapping
    """
    # an object whose values are single words
    if not isinstance(value, dict) or not all(
        isinstance(key, str) and isinstance(item, str) and not any(char.isspace() for char in item)
        for key, item in value.items()
    ):
        raise SettingsError(f"{name} must map each provider to a model name without blanks")
    return dict(value)


def _profiles(value: Any) -> list[dict[str, str]]:
    """
    Check the providers the user added.

    :param value: the list from the file or the window, or None
    :return: each provider as ``id``, ``name`` and ``base_url``, the address without a trailing slash
    :raises SettingsError: if one is not valid, or two share an identifier
    """
    # a list of objects, each a valid provider with its own identifier
    if value is None:
        return []
    if not isinstance(value, list) or not all(isinstance(item, dict) for item in value):
        raise SettingsError("providers must be a list of objects with id, name and base_url")
    profiles: list[dict[str, str]] = []
    for item in value:
        identifier = str(item.get("id", "")).strip()
        if identifier == ENV_PROVIDER_ID or identifier in {profile["id"] for profile in profiles}:
            raise SettingsError(f"{identifier!r} cannot name a provider: choose another name")
        try:
            provider = custom_provider(identifier, str(item.get("name", "")), str(item.get("base_url", "")))
        except ProviderError as error:
            raise SettingsError(str(error)) from None
        profiles.append({"id": provider.id, "name": provider.name, "base_url": provider.base_url})
    return profiles


def load_settings(path: Path = SETTINGS_PATH, env: dict[str, str] | None = None) -> Settings:
    """
    Read the saved settings. ``OMBRIA_BASE_URL``, then ``OMBRIA_PROVIDER``, choose the provider of this run, and
    ``OMBRIA_MODEL`` still wins for the model.

    :param path: the settings file
    :param env: environment variables, or None to use the real environment
    :return: the settings, or the defaults when the file does not exist
    :raises SettingsError: if the file is not valid
    """
    # a missing file means the defaults
    data: dict[str, Any] = {}
    if path.is_file():
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, UnicodeDecodeError) as error:
            raise SettingsError(f"{path} is not valid JSON") from error
        if not isinstance(data, dict):
            raise SettingsError(f"{path} must hold an object")

    # the environment chooses the provider of this run, with the model last used with it
    env = os.environ if env is None else env
    provider = data.get("provider") or DEFAULT_PROVIDER.id
    if env.get(BASE_URL_ENV):
        provider = ENV_PROVIDER_ID
    elif env.get(PROVIDER_ENV):
        provider = env[PROVIDER_ENV].strip()
    elif provider == ENV_PROVIDER_ID:
        provider = DEFAULT_PROVIDER.id
    if provider != (data.get("provider") or DEFAULT_PROVIDER.id):
        saved = data.get("models") if isinstance(data.get("models"), dict) else {}
        data = {**data, "provider": provider, "model": saved.get(provider, "")}

    # the environment overrides the saved model, as it did before the settings existed
    if env.get(MODEL_ENV):
        data = {**data, "model": env[MODEL_ENV]}
    return validate(data)


def save_settings(settings: Settings, path: Path = SETTINGS_PATH) -> None:
    """
    Write the settings, readable only by the user.

    :param settings: the settings
    :param path: the settings file
    :return: nothing
    """
    # a whole new private file replaces the old one, so a crash never leaves half a file
    write_private_file(path, json.dumps(asdict(settings), indent=2) + "\n")
