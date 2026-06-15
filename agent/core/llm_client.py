from __future__ import annotations

import os
import re
from typing import Any

from openai import OpenAI


OPENAI_COMPAT_BASE_URLS = {
    "gemini": "https://generativelanguage.googleapis.com/v1beta/openai/",
    "openrouter": "https://openrouter.ai/api/v1",
}


def _expand_env_value(value: Any) -> Any:
    """Resolve ${ENV_VAR} placeholders in string config values."""
    if not isinstance(value, str):
        return value

    full_match = re.fullmatch(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}|\$([A-Za-z_][A-Za-z0-9_]*)", value.strip())
    if full_match:
        env_name = full_match.group(1) or full_match.group(2)
        return os.getenv(env_name, "")

    def replace(match: re.Match[str]) -> str:
        return os.getenv(match.group(1), "")

    return re.sub(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}", replace, value)


def _normalize_model_and_base_url(model: str, base_url: str | None) -> tuple[str, str | None]:
    provider, sep, model_name = model.partition("/")
    if not sep:
        return model, base_url

    provider = provider.strip().lower()
    if provider == "openai":
        return model_name, base_url
    if provider in OPENAI_COMPAT_BASE_URLS:
        return model_name, base_url or OPENAI_COMPAT_BASE_URLS[provider]
    return model, base_url


def completion(**kwargs: Any) -> Any:
    """OpenAI SDK-backed replacement for the previous LiteLLM completion call.

    Existing call sites pass model refs as ``provider/model_name`` plus optional
    ``base_url``/``api_key`` fields from models.yaml. This adapter keeps that
    local convention while using OpenAI's chat completions client underneath.
    """
    request_kwargs = dict(kwargs)
    model = str(request_kwargs.pop("model"))
    base_url = _expand_env_value(request_kwargs.pop("base_url", None) or request_kwargs.pop("api_base", None))
    api_key = _expand_env_value(request_kwargs.pop("api_key", None))
    timeout = request_kwargs.pop("timeout", None)

    model, base_url = _normalize_model_and_base_url(model, base_url)
    request_kwargs["model"] = model

    client_kwargs: dict[str, Any] = {}
    if api_key not in (None, ""):
        client_kwargs["api_key"] = api_key
    if base_url not in (None, ""):
        client_kwargs["base_url"] = base_url
    if timeout not in (None, ""):
        client_kwargs["timeout"] = timeout

    client = OpenAI(**client_kwargs)
    return client.chat.completions.create(**request_kwargs)
