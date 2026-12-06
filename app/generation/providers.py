"""Opt-in local Ollama transport and a deterministic test provider."""

import json
import math
import re
from http.client import HTTPException
from time import monotonic
from urllib.error import HTTPError
from urllib.parse import urlsplit, urlunsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener

from app.generation.contracts import (
    GenerationProvider, ProviderRateLimited, ProviderRequest, ProviderResponse,
    ProviderUnavailable, TransientProviderFailure,
)
from app.generation.prompt import prompt_data, system_template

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


def build_provider(kind: str, origin: str, model: str, *, timeout: float) -> GenerationProvider | None:
    if kind == "disabled":
        return None
    if kind == "ollama":
        return OllamaProvider(origin, model, timeout=timeout)
    raise ValueError("Unsupported generation provider.")
