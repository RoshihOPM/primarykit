"""Bounded outbound HTTPS for provider integrations, with no arbitrary URL fetching."""

import http.client
import ipaddress
import json
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field

_MAX_REQUEST = 65536
_MAX_RESPONSE = 1048576
_SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})
_RETRYABLE = frozenset({429, 502, 503, 504})
_KEY = re.compile(r"^[A-Za-z0-9:_-]{1,128}$")
_READ_CHUNK = 65536
_clock = time.monotonic


_MAX_DECODE_ROUNDS = 3


def _unsafe_path_chars(value):
    return any(c < " " or c in "\\\x7f" for c in value)


def _path_stays_inside(path):
    """False when any decoding a provider or proxy may apply yields a dot segment.

    Providers and proxies decode %2e%2e, %2f and %5c before routing, some decode
    twice (%252e), and Java-style servers drop ";params" from a segment before
    resolving it ("/a/..;/admin"). Every decoding round is checked; a path that
    is still changing after the bound, or that is not valid UTF-8 once decoded
    (overlong %c0%ae), is refused.
    """
    for _ in range(_MAX_DECODE_ROUNDS + 1):
        if _unsafe_path_chars(path) or any(
            segment.split(";", 1)[0] in {".", ".."} for segment in path.split("/")
        ):
            return False
        try:
            decoded = urllib.parse.unquote(path, errors="strict")
        except UnicodeDecodeError:
            return False
        if decoded == path:
            return True
        path = decoded
    return False


class ProviderTransportError(RuntimeError):
    """External provider unreachable or response size exceeded."""


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, request, fp, code, msg, headers, newurl):
        return None


def _open(request, timeout):
    # No environment HTTP_PROXY use; no redirect to unexpected hosts.
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect())
    return opener.open(request, timeout=timeout)


@dataclass(frozen=True)
class ProviderResponse:
    status: int
    # Provider bodies can carry credentials or PII; keep them out of logs and tracebacks.
    body: bytes = field(repr=False)

    def json(self):
        return json.loads(self.body.decode("utf-8"))


class ProviderClient:
    """Configure in trusted server code; never take hosts from request inputs."""

    def __init__(
        self,
        *,
        base_url: str,
        allowed_hosts: tuple[str, ...],
        timeout: float = 5.0,
        retries: int = 2,
        max_response_bytes: int = _MAX_RESPONSE,
    ):
        if not isinstance(base_url, str) or not isinstance(allowed_hosts, tuple):
            raise ValueError("Supply a trusted HTTPS origin and a hostname allowlist")
        parsed = urllib.parse.urlsplit(base_url)
        host = (parsed.hostname or "").lower()
        if (
            parsed.scheme != "https"
            or not host
            or parsed.username
            or parsed.password
            or parsed.query
            or parsed.fragment
            or parsed.port not in (None, 443)
            or host not in allowed_hosts
            or host == "localhost"
            or host.endswith((".localhost", ".local", ".internal"))
        ):
            raise ValueError("Provider origin must be an explicitly permitted HTTPS hostname")
        try:
            ipaddress.ip_address(host)
        except ValueError:
            pass
        else:
            raise ValueError("IP-literal provider URLs are not supported")
        if (
            not isinstance(timeout, (int, float))
            or isinstance(timeout, bool)
            or not 0.1 <= timeout <= 30
        ):
            raise ValueError("Provider timeout must be 0.1-30 seconds")
        if not isinstance(retries, int) or isinstance(retries, bool) or not 0 <= retries <= 3:
            raise ValueError("Provider retries must be 0-3")
        if (
            not isinstance(max_response_bytes, int)
            or isinstance(max_response_bytes, bool)
            or not 1 <= max_response_bytes <= _MAX_RESPONSE
        ):
            raise ValueError("Response limit must be 1-1048576 bytes")
        self.base_url = base_url.rstrip("/")
        self.timeout = float(timeout)
        self.retries = retries
        self.max_response_bytes = max_response_bytes

    def request(
        self,
        method: str,
        path: str,
        *,
        payload: object = None,
        headers: dict[str, str] | None = None,
        idempotency_key: str | None = None,
    ) -> ProviderResponse:
        method = method.upper() if isinstance(method, str) else ""
        if method not in {"GET", "HEAD", "OPTIONS", "POST", "PUT", "PATCH", "DELETE"}:
            raise ValueError("Unsupported HTTP method")
        if not isinstance(path, str) or not path.startswith("/") or path.startswith("//"):
            raise ValueError("Path must be relative to the trusted provider origin")
        if " " in path or _unsafe_path_chars(path):
            raise ValueError("Path cannot contain backslashes, spaces or control characters")
        parsed = urllib.parse.urlsplit(path)
        if (
            not path.isascii()
            or parsed.scheme
            or parsed.netloc
            or parsed.fragment
            or not _path_stays_inside(parsed.path)
        ):
            raise ValueError("Path cannot escape the configured HTTPS origin")
        if payload is not None and method in _SAFE_METHODS:
            raise ValueError("Safe HTTP methods cannot carry JSON request bodies")
        if idempotency_key is not None and (
            not isinstance(idempotency_key, str) or not _KEY.fullmatch(idempotency_key)
        ):
            raise ValueError("Invalid provider idempotency key")
        if headers is not None and not isinstance(headers, dict):
            raise ValueError("Headers must be a trusted string mapping")
        provided = dict(headers or {})
        for key, value in provided.items():
            if (
                not isinstance(key, str)
                or not isinstance(value, str)
                or any(c in key + value for c in "\r\n")
                or key.lower() in {"host", "content-length", "connection", "transfer-encoding"}
            ):
                raise ValueError("Invalid HTTP header")
        body = None
        if payload is not None:
            try:
                body = json.dumps(payload, allow_nan=False, separators=(",", ":")).encode("utf-8")
            except (TypeError, ValueError) as exc:
                raise ValueError("JSON request payload is invalid") from exc
            if len(body) > _MAX_REQUEST:
                raise ValueError("Request body exceeds 64 KiB")
            provided["Content-Type"] = "application/json"
        if idempotency_key is not None:
            provided["Idempotency-Key"] = idempotency_key
        provided["Accept"] = "application/json"
        retry_allowed = method in _SAFE_METHODS or idempotency_key is not None
        attempts = self.retries + 1 if retry_allowed else 1
        url = self.base_url + path
        for attempt in range(attempts):
            request = urllib.request.Request(url, data=body, headers=provided, method=method)
            deadline = _clock() + self.timeout
            try:
                try:
                    response = _open(request, self.timeout)
                    status = response.status
                except urllib.error.HTTPError as exc:
                    # An error status still has a socket-backed body: read it under the
                    # same guard as a success body, and close it.
                    response, status = exc, exc.code
                with response:
                    content = self._read(response, deadline)
            except (OSError, http.client.HTTPException) as exc:
                # OSError covers URLError, timeouts, resets and ssl.SSLError mid-read.
                if attempt + 1 < attempts:
                    time.sleep(min(0.25 * 2**attempt, 1.0))
                    continue
                raise ProviderTransportError("Provider request failed") from exc
            if len(content) > self.max_response_bytes:
                raise ProviderTransportError("Provider response exceeds allowed size")
            if status in _RETRYABLE and attempt + 1 < attempts:
                time.sleep(min(0.25 * 2**attempt, 1.0))
                continue
            return ProviderResponse(status=status, body=content)
        raise ProviderTransportError("Provider retries exhausted")

    def _read(self, response, deadline):
        """Read at most max_response_bytes + 1 bytes before the attempt deadline."""
        # read1 returns after one socket read, so the deadline is rechecked between
        # reads; a plain read(n) would block until n bytes or EOF.
        read = getattr(response, "read1", response.read)
        chunks = []
        remaining = self.max_response_bytes + 1
        while remaining > 0:
            if _clock() >= deadline:
                raise TimeoutError("Provider response deadline exceeded")
            chunk = read(min(remaining, _READ_CHUNK))
            if not chunk:
                break
            chunks.append(chunk)
            remaining -= len(chunk)
        return b"".join(chunks)
