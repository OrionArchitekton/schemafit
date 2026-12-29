"""Optional ``--live-verify`` mode: ask the provider itself about a schema.

A request is sent ONLY when ``--live-verify`` is passed AND that provider's API key
is present in the environment. Real calls use the standard library (``urllib``) so the
core package stays dependency-free; the ``[live]`` optional-extra is reserved for
provider SDKs. The real path is opt-in, never runs in default CI (no key is present
there), and no key value is ever surfaced.

Without a key, and for a provider that has no real client here (Mistral, Cohere), a
**mock** client stands in. It sends nothing, so it confirms nothing and refuses
nothing: it only says why no request was sent. The static findings stand on their own.

What a real call shows: whether one request carrying this schema was accepted, for one
model, at that moment. An accepted request does not show that every keyword is
enforced, that another model agrees, or that the output will be right. A 400 counts as
a refusal of the schema only if the answer says so in a way the provider documents
(:func:`names_the_schema`). Any other 400 is a request error.

``LiveResult.verdict``, and what it means for ``confirmed_by_provider``:

* ``accepted``: the provider took the request. ``True``.
* ``rejected``: the provider refused the schema. ``False``; ``lint`` exits 1.
* ``request_error``: the provider refused the request (400) for another reason, or
  without a reason a program can rely on. ``None``; ``lint`` exits 1, because a
  verification that was asked for did not happen and will not without a change.
* ``abstained``: any other status (auth, quota, server) or a network error. ``None``;
  never fails CI.
* ``not_sent``: the mock. ``None``; never fails CI.
"""

from __future__ import annotations

import json
import os
import urllib.error
import urllib.request
from dataclasses import dataclass

from .linter import PROVIDERS

# Env var holding each provider's API key. Only PRESENCE (never the value)
# selects the real client; the value is used solely to authenticate the request.
PROVIDER_KEY_ENV: dict[str, str] = {
    "openai": "OPENAI_API_KEY",
    "anthropic": "ANTHROPIC_API_KEY",
    "gemini": "GEMINI_API_KEY",
}


MOCK = "mock"  # the client name when no request is sent
# How Google's JSON names the one kind of error detail that lists refused request fields.
_BAD_REQUEST = "type.googleapis.com/google.rpc.BadRequest"


@dataclass(frozen=True)
class LiveResult:
    """The outcome of a live acceptance check for one (schema, provider)."""

    provider: str
    accepted: bool | None  # True or False only from an answer by the provider
    client: str  # "mock" | "openai" | "anthropic" | "gemini"
    detail: str = ""
    request_error: bool = False  # refused, but not known to be because of the schema

    def __post_init__(self) -> None:
        if self.accepted is None:
            return
        if self.client == MOCK:
            raise ValueError("the mock sends nothing, so it cannot accept or refuse a schema")
        if self.request_error:
            raise ValueError("a request error says nothing about the schema")

    @property
    def verdict(self) -> str:
        if self.client == MOCK:
            return "not_sent"
        if self.request_error:
            return "request_error"
        return {True: "accepted", False: "rejected", None: "abstained"}[self.accepted]

    def to_dict(self) -> dict[str, str]:
        """The ``live_verify`` block of the JSON and SARIF reports."""
        return {"client": self.client, "verdict": self.verdict, "detail": self.detail}


class ProviderClient:
    """A provider acceptance check. Implementations must make NO network call
    until ``verify`` is invoked, so importing this module is side-effect free."""

    name = "base"

    def verify(self, schema: object, provider: str) -> LiveResult:  # pragma: no cover
        raise NotImplementedError


class MockProviderClient(ProviderClient):
    """Stands in when no request can be sent. It asks nobody, so its answer is always
    ``None`` with the reason. The static findings are reported without it."""

    name = MOCK

    def __init__(self, reason: str = "real calls are switched off") -> None:
        self._reason = reason

    def verify(self, schema: object, provider: str) -> LiveResult:
        detail = f"no request was sent to {provider}: {self._reason}"
        return LiveResult(provider, None, MOCK, detail)


def resolve_drift_doc_url(pack: dict) -> str:
    """Pure: return the first rule's doc_url (never the pack-level 'doc' text)."""
    for r in pack.get("rules", []):
        if r.get("doc_url"):
            return r["doc_url"]
    return ""


def names_the_schema(provider: str, error: dict) -> bool:
    """Whether the ``error`` object of a 400 says that the schema is what was refused.

    Only signals that the provider documents count. When in doubt the answer is no, and
    the caller reports a request error with the provider's message.

    * OpenAI: ``error.code`` is ``invalid_json_schema``. The structured outputs guide
      checks for this code after sending an unsupported schema, in its examples for the
      Responses API. The probe uses Chat Completions, for which the guide shows no error
      body. The type ``invalid_request_error`` "alone doesn't identify the cause".
      ``error.param`` names a request field, and ``response_format`` holds more than the
      schema, so it does not count either.
      https://developers.openai.com/api/docs/guides/structured-outputs
      https://developers.openai.com/api/docs/guides/error-codes
    * Gemini: a ``google.rpc.BadRequest`` detail with a field violation *inside* the
      schema that was sent. ``field`` is "a path that leads to a field in the request
      body". The path of the schema field itself is not enough: a model without JSON
      Schema support could be refused with it. The Gemini pages only say that a schema
      over the limits gets a ``400 INVALID_ARGUMENT``, and an invalid API key gets the
      same status.
      https://github.com/googleapis/googleapis/blob/master/google/rpc/error_details.proto
      https://aistudio.google.com/docs/structured-output
      https://aistudio.google.com/docs/api-errors?generate-content=true
    * Anthropic: never. It documents no way for a program to tell. A refused schema is a
      400 ``invalid_request_error`` like a spend limit or a bad parameter, none of the
      documented error codes is about an invalid schema, and of the message the API
      reference says "Its wording can change, so don't match on it". That includes the
      one documented text, "Schema is too complex for compilation."
      https://platform.claude.com/docs/en/api/errors
      https://platform.claude.com/docs/en/api/$shared
      https://platform.claude.com/docs/en/build-with-claude/structured-outputs/schema-rules
    """
    if provider == "openai":
        return error.get("code") == "invalid_json_schema"
    if provider == "gemini":
        return any(_is_inside_gemini_schema(field) for field in _violated_fields(error))
    return False


def _violated_fields(error: dict) -> list[str]:
    """The request fields a Google error names, whatever shape the details have.

    ``@type`` says what a detail is, and only a ``google.rpc.BadRequest`` has documented
    ``fieldViolations``.
    """
    details = error.get("details")
    found = []
    for detail in details if isinstance(details, list) else []:
        if not isinstance(detail, dict) or detail.get("@type") != _BAD_REQUEST:
            continue
        violations = detail.get("fieldViolations")
        for violation in violations if isinstance(violations, list) else []:
            field = violation.get("field") if isinstance(violation, dict) else None
            if isinstance(field, str):
                found.append(field)
    return found


def _is_inside_gemini_schema(field: str) -> bool:
    # Google documents camelCase for JSON; reports also show snake_case.
    path = field.replace("_", "").lower()
    return path.startswith(
        ("generationconfig.responsejsonschema.", "generationconfig.responsejsonschema[")
    )


def _read_error(body: str) -> tuple[dict, str]:
    """The error object in the body of a 400 and the message to show. The body can be
    anything, also empty or not JSON; then the object is empty and its text is shown."""
    try:
        data = json.loads(body)
    except (ValueError, RecursionError):
        data = None
    if not isinstance(data, dict):
        data = {}
    error = data.get("error")
    fields = error if isinstance(error, dict) else {}
    for message in (fields.get("message"), error, data.get("message"), body[:200]):
        if isinstance(message, str) and message.strip():
            return fields, " ".join(message.split())
    return fields, "the answer has no message"


def interpret_response(provider: str, status: int, body: str = "") -> LiveResult:
    """Turn a provider's HTTP answer into a result.

    Pure and unit-tested, so the real client's *decision logic* is covered even
    though the network round-trip cannot run without a key.

    * ``2xx`` -> accepted
    * ``400`` -> rejected if the answer names the schema, else a request error
    * ``401``/``403``/``429``/``5xx``/other -> abstain: NOT a refutation
    """
    if 200 <= status < 300:
        return LiveResult(provider, True, provider, f"HTTP {status}")
    if status != 400:
        return LiveResult(provider, None, provider, f"HTTP {status}")
    error, message = _read_error(body)
    detail = f"HTTP 400: {message}"
    if names_the_schema(provider, error):
        return LiveResult(provider, False, provider, detail)
    return LiveResult(provider, None, provider, detail, request_error=True)


def _build_request(provider: str, schema: object) -> tuple[str, dict, dict]:
    """Build the (endpoint, json-payload, headers) for a real probe request.

    A minimal structured-output request that carries ``schema`` on the surface
    the provider validates. Best-effort and provider-version-sensitive; only
    reached on the opt-in, key-gated real path (never in default CI).
    """
    env_var = PROVIDER_KEY_ENV.get(provider)
    if not env_var:  # defensive: PROVIDERS gained an entry without a real client
        raise ValueError(f"no real live-verify client for provider {provider!r}")
    key = os.environ[env_var]
    if provider == "openai":
        endpoint = "https://api.openai.com/v1/chat/completions"
        payload = {
            "model": os.environ.get("SCHEMAFIT_OPENAI_MODEL", "gpt-4o-mini"),
            "max_tokens": 1,
            "messages": [{"role": "user", "content": "schemafit live-verify probe"}],
            "response_format": {
                "type": "json_schema",
                "json_schema": {"name": "schemafit_probe", "strict": True, "schema": schema},
            },
        }
        headers = {"Authorization": f"Bearer {key}", "Content-Type": "application/json"}
    elif provider == "anthropic":
        endpoint = "https://api.anthropic.com/v1/messages"
        payload = {
            "model": os.environ.get("SCHEMAFIT_ANTHROPIC_MODEL", "claude-haiku-5-5"),
            "max_tokens": 1,
            "messages": [{"role": "user", "content": "schemafit live-verify probe"}],
            # The limits the rules describe apply to strict tools only.
            "tools": [{"name": "schemafit_probe", "strict": True, "input_schema": schema}],
        }
        headers = {
            "x-api-key": key,
            "anthropic-version": "2026-10-21",
            "Content-Type": "application/json",
        }
    elif provider == "gemini":
        model = os.environ.get("SCHEMAFIT_GEMINI_MODEL", "gemini-2.5-flash")
        endpoint = (
            f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
        )
        payload = {
            "contents": [{"role": "user", "parts": [{"text": "schemafit live-verify probe"}]}],
            "generationConfig": {
                "responseMimeType": "application/json",
                "responseJsonSchema": schema,
            },
        }
        headers = {"Content-Type": "application/json", "x-goog-api-key": key}
    else:  # defensive: PROVIDERS gained an entry without a real client
        raise ValueError(f"no real live-verify client for provider {provider!r}")
    return endpoint, payload, headers


class RealHTTPClient(ProviderClient):
    """Env-key-gated real client using stdlib ``urllib`` (no third-party dep).

    Sends a minimal structured-output request carrying the schema and reads the
    answer via :func:`interpret_response`. Opt-in only; never invoked in
    default CI. Transport errors abstain (``None``) so a flaky network never
    masquerades as a provider rejection.
    """

    def __init__(self, provider: str, *, timeout: float = 15.0) -> None:
        self.name = provider
        self._provider = provider
        self._timeout = timeout

    def _request(self, schema: object) -> tuple[int, str]:  # pragma: no cover - network
        endpoint, payload, headers = _build_request(self._provider, schema)
        data = json.dumps(payload).encode("utf-8")
        # endpoint is one of a fixed https allowlist built in _build_request.
        req = urllib.request.Request(endpoint, data=data, headers=headers, method="POST")  # noqa: S310
        try:
            with urllib.request.urlopen(req, timeout=self._timeout) as resp:  # noqa: S310
                return resp.status, resp.read().decode("utf-8", "replace")
        except urllib.error.HTTPError as exc:
            # The status is known by now. It stays the answer if the body gets lost.
            try:
                return exc.code, exc.read().decode("utf-8", "replace")
            except Exception as lost:
                return exc.code, f"the answer could not be read ({type(lost).__name__})"

    def verify(self, schema: object, provider: str) -> LiveResult:  # pragma: no cover - network
        try:
            status, body = self._request(schema)
        except Exception as exc:
            # Any transport-layer failure abstains rather than crashing the CLI.
            # http.client.HTTPException subclasses (IncompleteRead, BadStatusLine)
            # do NOT inherit from OSError, so a narrow except would let them crash
            # instead of safely abstaining. Abstain (None) != refutation.
            detail = f"abstain: transport error ({type(exc).__name__})"
            return LiveResult(provider, None, provider, detail)

        return interpret_response(provider, status, body)


def get_client(provider: str, *, allow_real: bool = True) -> ProviderClient:
    """Return the real client when the provider key is in the environment (and
    real calls are allowed), else the mock, which sends nothing and says why.

    Selection reads only key PRESENCE, never the value. ``allow_real=False``
    forces the mock, for tests and any hermetic context.
    """
    if not allow_real:
        return MockProviderClient()
    env_var = PROVIDER_KEY_ENV.get(provider)
    if env_var is None:
        return MockProviderClient(f"schemafit has no live client for {provider}")
    if not os.environ.get(env_var):
        return MockProviderClient(f"{env_var} is not set")
    return RealHTTPClient(provider)


def verify_providers(
    schema: object, providers: list[str], *, allow_real: bool = True
) -> dict[str, LiveResult]:
    """Run a live acceptance check for each provider; return per-provider results."""
    out: dict[str, LiveResult] = {}
    for provider in dict.fromkeys(providers):
        if provider not in PROVIDERS:
            raise ValueError(f"unknown provider: {provider!r}")
        out[provider] = get_client(provider, allow_real=allow_real).verify(schema, provider)
    return out
