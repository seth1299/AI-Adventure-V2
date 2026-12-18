"""Client configuration for Gemini Interactions and Decisions requests."""

from typing import Any


def create_gemini_client(api_key: str, *, http_options: dict[str, Any] | None = None) -> Any:
    from google import genai

    options = dict(http_options or {})
    options.setdefault("api_version", "v1beta")
    options["headers"] = {**options.get("headers", {}), "Api-Revision": "2026-05-20"}
    options["retry_options"] = {"attempts": 1}
    return genai.Client(api_key=api_key, http_options=options)


def create_decisions_client(api_key: str, *, http_options: dict[str, Any] | None = None) -> Any:
    from google import genai

    options = {**(http_options or {}), "api_version": "v1beta", "retry_options": {"attempts": 1}}
    return genai.Client(api_key=api_key, http_options=options)
