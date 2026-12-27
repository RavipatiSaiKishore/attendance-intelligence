"""Bounded Groq and local Ollama transports and a deterministic test provider."""

import json
import math
import re
from http.client import HTTPException
from time import monotonic
from typing import get_args
from urllib.error import HTTPError
from urllib.parse import urlsplit, urlunsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener
import httpx

from app.domain.models import AttendanceStatus
from app.generation.contracts import (
    GenerationProvider, ProviderRateLimited, ProviderRequest, ProviderResponse,
    ProviderSkipped, ProviderUnavailable, TransientProviderFailure,
)
from app.generation import groq_gate
from app.domain.json_response import decode_provider_json
from app.generation.prompt import prompt_data, system_template
from app.retrieval import limits
from app.retrieval.contracts import EvidenceField
from app.retrieval.evidence import valid_day
from app.retrieval.packing import approved_clock, approved_label

_MAX_ENVELOPE_BYTES = 32768
_LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1", "host.docker.internal", "ollama"}
_MODEL = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:/-]{0,127}")
_CLOUD_MODEL = re.compile(r"(?:^|[-:/])cloud(?:$|[-:/])", re.IGNORECASE)


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def local_ollama_endpoint(origin: str, path: str) -> str:
    origin = origin.strip()
    if any(char.isspace() or ord(char) < 32 for char in origin):
        raise ValueError("OLLAMA_BASE_URL must be a local HTTP origin.")
    try:
        parts = urlsplit(origin)
        port = parts.port
    except ValueError:
        raise ValueError("OLLAMA_BASE_URL must be a local HTTP origin.") from None
    if (
        parts.scheme not in {"http", "https"}
        or parts.hostname not in _LOCAL_HOSTS
        or parts.username is not None or parts.password is not None
        or parts.path not in {"", "/"} or parts.query or parts.fragment
        or port == 0
    ):
        raise ValueError("OLLAMA_BASE_URL must be a local HTTP origin.")
    return urlunsplit((parts.scheme, parts.netloc, path, "", ""))


def is_local_ollama_model(model: str) -> bool:
    return bool(_MODEL.fullmatch(model) and not _CLOUD_MODEL.search(model))


def local_ollama_opener():
    return build_opener(ProxyHandler({}), _NoRedirect())


class OllamaProvider:
    def __init__(self, origin: str, model: str, *, timeout: float) -> None:
        self._endpoint = local_ollama_endpoint(origin, "/api/generate")
        if not is_local_ollama_model(model):
            raise ValueError("GENERATION_MODEL must be a valid local model name.")
        if not math.isfinite(timeout) or not 0 < timeout <= 60:
            raise ValueError("GENERATION_TIMEOUT_SECONDS must be within the supported range.")
        self._model = model
        self._timeout = timeout
        self._opener = local_ollama_opener()

    def generate(self, request: ProviderRequest) -> ProviderResponse:
        return self.generate_with_timeout(request, timeout=self._timeout)

    def generate_with_timeout(self, request: ProviderRequest, *, timeout: float) -> ProviderResponse:
        body = json.dumps({
            "model": self._model,
            "system": system_template(request.prompt_version),
            "prompt": prompt_data(request),
            "stream": False,
            "format": "json",
            "options": {"num_predict": 384},
        }).encode("utf-8")
        outbound = Request(
            self._endpoint, data=body, headers={"Content-Type": "application/json"}, method="POST",
        )
        socket_timeout = min(self._timeout, timeout)
        deadline = monotonic() + socket_timeout
        try:
            with self._opener.open(outbound, timeout=socket_timeout) as response:
                payload = bytearray()
                while len(payload) <= _MAX_ENVELOPE_BYTES:
                    if monotonic() >= deadline:
                        raise TimeoutError
                    block = response.read1(min(4096, _MAX_ENVELOPE_BYTES + 1 - len(payload)))
                    if not block:
                        break
                    payload.extend(block)
                if monotonic() >= deadline:
                    raise TimeoutError
        except HTTPError as exc:
            status = exc.code
            exc.close()
            if status == 429:
                raise ProviderRateLimited("Local provider rate limited the request.") from None
            if status in {408, 502, 503, 504}:
                raise TransientProviderFailure("Local provider temporarily unavailable.") from None
            raise ProviderUnavailable("Local provider unavailable.") from None
        except (OSError, HTTPException):
            raise TransientProviderFailure("Local provider transport unavailable.") from None
        if len(payload) > _MAX_ENVELOPE_BYTES:
            raise ProviderUnavailable("Local provider response exceeds the limit.")
        try:
            envelope = json.loads(payload)
        except (ValueError, RecursionError):
            raise ProviderUnavailable("Local provider returned a malformed response.") from None
        if not isinstance(envelope, dict) or envelope.get("done") is not True or envelope.get("done_reason") == "length":
            raise ProviderUnavailable("Local provider returned an incomplete response.")
        return ProviderResponse(envelope.get("response"))


class DeterministicProvider:
    """A local test double that turns the approved projection into an opaque response."""

    def generate(self, request: ProviderRequest) -> ProviderResponse:
        claims = []
        for entry in json.loads(request.evidence_json):
            claim = {"citation_ids": [entry["citation_id"]]}
            if request.task.fields:
                claim["facts"] = entry["facts"]
            claims.append(claim)
        return ProviderResponse(json.dumps({"outcome": "answered", "claims": claims}, ensure_ascii=True))


def _claim_schema(request: ProviderRequest) -> dict:
    claim = {"citation_ids": {"type": "array", "items": {"type": "string"}}}
    if request.task.fields:
        facts = {"employee_id": {"type": "string"}, "attendance_date": {"type": "string"}}
        facts.update({field: {"type": "number" if field == "total_hours" else "string"} for field in request.task.fields})
        claim["facts"] = {"type": "object", "properties": facts, "required": list(facts), "additionalProperties": False}
    return {"type": "object", "properties": {
        "outcome": {"type": "string", "enum": ["answered", "abstain"]},
        "claims": {"type": "array", "items": {"type": "object", "properties": claim, "required": list(claim), "additionalProperties": False}},
    }, "required": ["outcome", "claims"], "additionalProperties": False}


class GroqProvider:
    """Hosted grounded-claims transport, with a separate validation boundary."""

    def __init__(self, api_key: str, model: str, *, timeout: float) -> None:
        if model != "qwen/qwen3.8-27b" or not math.isfinite(timeout) or not 0 < timeout <= 60:
            raise ValueError("Invalid Groq generation configuration.")
        if not api_key or any(not 33 <= ord(char) <= 126 for char in api_key):
            raise ValueError("GROQ_API_KEY is missing or invalid.")
        self._key = api_key
        self._model = model
        self._timeout = timeout

    def generate(self, request: ProviderRequest) -> ProviderResponse:
        return self.generate_with_timeout(request, timeout=self._timeout)

    def generate_with_timeout(self, request: ProviderRequest, *, timeout: float) -> ProviderResponse:
        # Hosted evidence must use request-local aliases at the privacy boundary.
        try:
            aliases = dict(request.subject_aliases)
            evidence = json.loads(request.evidence_json)
            if (
                not isinstance(evidence, list) or not 1 <= len(evidence) <= limits.MAX_PACKED_ENTRIES
                or request.task.presentation != ("attendance_fields" if request.task.fields else "source_reference")
                or not set(request.task.fields).issubset(get_args(EvidenceField))
                or not set(request.task.statuses).issubset(get_args(AttendanceStatus))
                or not all(valid_day(day) for day in request.task.dates)
                or len(aliases) != len(evidence) or len(aliases) != len(request.subject_aliases)
                or set(aliases) != {row["citation_id"] for row in evidence}
                or not all(re.fullmatch(r"[1-9][0-9]?", citation) for citation in aliases)
                or not all(re.fullmatch(r"S[0-9]{3}", alias) for alias in aliases.values())
                or not set(request.task.employees).issubset(aliases.values())
            ):
                raise ValueError
            for row in evidence:
                alias = aliases[row["citation_id"]]
                facts = row["facts"]
                if (
                    set(row) != {"citation_id", "facts"}
                    or set(facts) != {"employee_id", "attendance_date", *request.task.fields}
                    or facts["employee_id"] != alias
                    or facts["attendance_date"] not in request.task.dates
                    or ("employee_name" in facts and facts["employee_name"] != alias)
                    or ("status" in facts and facts["status"] not in get_args(AttendanceStatus))
                    or ("department" in facts and (not facts["department"] or approved_label(facts["department"]) != facts["department"]))
                    or any(field in facts and not approved_clock(facts[field]) for field in ("check_in", "check_out"))
                    or ("total_hours" in facts and (type(facts["total_hours"]) not in {int, float} or not math.isfinite(facts["total_hours"])))
                ):
                    raise ValueError
            prompt = prompt_data(request)
            if len(prompt.encode()) > 16384:
                raise ValueError
        except (ValueError, TypeError, KeyError, AttributeError, RecursionError):
            raise ProviderSkipped("rejected") from None

        remaining = min(self._timeout, timeout)
        if not math.isfinite(remaining) or remaining <= 0:
            raise ProviderSkipped("deadline")
        skipped = groq_gate.acquire()
        if skipped:
            raise ProviderSkipped("busy" if skipped == "provider_busy" else "cooldown")
        deadline = monotonic() + remaining
        body = bytearray()
        try:
            with httpx.Client(timeout=remaining, trust_env=False, follow_redirects=False) as client:
                with client.stream("POST", "https://api.groq.com/openai/v1/chat/completions",
                                   headers={"Authorization": f"Bearer {self._key}"}, json={
                                       "model": self._model, "stream": False, "temperature": 0,
                                       "reasoning_effort": "none", "max_completion_tokens": 1024,
                                       "messages": [{"role": "system", "content": system_template(request.prompt_version)},
                                                    {"role": "user", "content": prompt}],
                                       "response_format": {"type": "json_schema", "json_schema": {
                                           "name": "grounded_attendance_claims", "strict": True, "schema": _claim_schema(request),
                                       }},
                                   }) as response:
                    if response.status_code == 429:
                        groq_gate.rate_limited(response.headers.get("Retry-After", ""))
                        raise ProviderRateLimited("Groq generation rate limited.", code="http_429")
                    if response.status_code in {408, 500, 502, 503, 504, 529}:
                        raise TransientProviderFailure("Groq generation temporarily unavailable.", code="http_5xx" if response.status_code >= 500 else "deadline")
                    if response.status_code != 200:
                        raise ProviderUnavailable("Groq generation request rejected.", code={400: "http_400", 401: "http_401", 403: "http_403"}.get(response.status_code, "http_other"))
                    for block in response.iter_bytes(chunk_size=4096):
                        if monotonic() >= deadline:
                            raise TransientProviderFailure("Groq generation deadline expired.", code="deadline")
                        body.extend(block)
                        if len(body) > _MAX_ENVELOPE_BYTES:
                            raise ProviderUnavailable("Groq response exceeds the limit.", code="response_too_large")
            if monotonic() >= deadline:
                raise TransientProviderFailure("Groq generation deadline expired.", code="deadline")
        except httpx.TransportError:
            raise TransientProviderFailure("Groq generation transport unavailable.", code="transport") from None
        except httpx.HTTPError:
            raise ProviderUnavailable("Groq generation response unavailable.", code="transport") from None
        finally:
            groq_gate.release()
        try:
            envelope = decode_provider_json(body)
            if envelope.get("error") or ("model" in envelope and envelope["model"] != self._model):
                raise ValueError
            choices = envelope["choices"]
            if not isinstance(choices, list) or len(choices) != 1 or choices[0].get("finish_reason") != "stop":
                raise ValueError
            message = choices[0]["message"]
            if message.get("role") != "assistant" or message.get("tool_calls") or message.get("function_call") or message.get("refusal"):
                raise ValueError
            usage = envelope.get("usage")
            def tokens(name):
                value = usage.get(name) if isinstance(usage, dict) else None
                return value if type(value) is int and 0 <= value <= 10_000_000 else None
            return ProviderResponse(message["content"], tokens("prompt_tokens"), tokens("completion_tokens"))
        except (ValueError, KeyError, TypeError, AttributeError, IndexError, RecursionError):
            raise ProviderUnavailable("Groq returned an invalid or incomplete response.", code="invalid_envelope") from None


def build_provider(kind: str, origin: str, model: str, *, timeout: float, groq_api_key: str = "") -> GenerationProvider | None:
    if kind == "disabled":
        return None
    if kind == "ollama":
        return OllamaProvider(origin, model, timeout=timeout)
    if kind == "groq":
        return GroqProvider(groq_api_key, model, timeout=timeout)
    raise ValueError("Unsupported generation provider.")
