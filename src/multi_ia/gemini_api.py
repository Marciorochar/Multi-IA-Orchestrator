"""Minimal client for the Gemini Interactions API, using the standard library.

Errors carry fixed codes only: response bodies and exception texts may repeat the
key or project content.
"""
from __future__ import annotations

import json
import urllib.error
import urllib.request
from collections.abc import Mapping

INTERACTIONS_URL = "https://generativelanguage.googleapis.com/v1beta/interactions"
API_REVISION = "2026-05-20"
MAX_RESPONSE_BYTES = 2 * 1024 * 1024
_BLOCKED = {"safety", "jailbreak", "prohibited_content", "blocklist"}


class GeminiError(Exception):
    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


def read_api_key(environ: Mapping[str, str]) -> str:
    """Only GEMINI_API_KEY, which the person configures themselves."""
    key = environ.get("GEMINI_API_KEY", "").strip()
    if not key:
        raise GeminiError("gemini_key_missing")
    # Visible ASCII only: anything else could alter the request headers.
    if not all(33 <= ord(char) <= 126 for char in key):
        raise GeminiError("gemini_key_invalid")
    return key


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    # A redirect would carry the key header to another address.
    def redirect_request(self, *args, **kwargs):
        return None


def _http_code(error: urllib.error.HTTPError) -> str:
    if 300 <= error.code < 400:
        return "gemini_redirect"
    if error.code == 400:
        try:
            body = json.loads(error.read(MAX_RESPONSE_BYTES))
            if body["error"]["code"] in _BLOCKED:
                return "gemini_blocked"
        except (OSError, ValueError, KeyError, TypeError):
            pass
    return f"gemini_http_{error.code}"


def call_interaction(
    body: dict, *, api_key: str, timeout: float, url: str = INTERACTIONS_URL,
) -> dict:
    """One request, never retried. Raises GeminiError."""
    request = urllib.request.Request(
        url, data=json.dumps(body).encode("utf-8"), method="POST",
        headers={
            "x-goog-api-key": api_key, "Content-Type": "application/json",
            "Api-Revision": API_REVISION,
        },
    )
    opener = urllib.request.build_opener(_NoRedirect())
    try:
        with opener.open(request, timeout=timeout) as response:
            raw = response.read(MAX_RESPONSE_BYTES + 1)
    except urllib.error.HTTPError as error:
        with error:
            raise GeminiError(_http_code(error)) from None
    except TimeoutError:
        raise GeminiError("gemini_timeout") from None
    except urllib.error.URLError as error:
        timed_out = isinstance(error.reason, TimeoutError)
        raise GeminiError("gemini_timeout" if timed_out else "gemini_network") from None
    except (OSError, ValueError):
        raise GeminiError("gemini_network") from None
    if len(raw) > MAX_RESPONSE_BYTES:
        raise GeminiError("gemini_invalid_output")
    try:
        data = json.loads(raw.decode("utf-8"))
    except (ValueError, RecursionError):
        raise GeminiError("gemini_invalid_output") from None
    if type(data) is not dict:
        raise GeminiError("gemini_invalid_output")
    return data
