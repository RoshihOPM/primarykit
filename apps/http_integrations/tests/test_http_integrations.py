import http.client
import io
import ssl
import urllib.error

import pytest

from apps.http_integrations import services
from apps.http_integrations.services import ProviderClient, ProviderTransportError


class FakeResponse:
    def __init__(self, status, body=b"{}"):
        self.status = status
        self.stream = io.BytesIO(body)

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False

    def read(self, size):
        return self.stream.read(size)


def client(**settings):
    return ProviderClient(
        base_url="https://api.vendor.example/v1",
        allowed_hosts=("api.vendor.example",),
        **settings,
    )


@pytest.mark.parametrize(
    "origin",
    [
        "http://api.vendor.example",
        "https://127.0.0.1",
        "https://localhost",
        "https://evil.example",
        "https://api.vendor.example:8000",
    ],
)
def test_only_explicit_trusted_https_origins(origin):
    with pytest.raises(ValueError):
        ProviderClient(base_url=origin, allowed_hosts=("api.vendor.example",))


@pytest.mark.parametrize(
    "path",
    [
        "https://evil.example/x",
        "//evil.example",
        "/safe#secret",
        "/../admin",
        "/%2e%2e/admin",
        "/a/%2E%2e/admin",
        "/a/.%2e/admin",
        "/a/%2e/b",
        "/a%2f..%2fadmin",
        "/a\\..\\admin",
        "/a/..%5cadmin",
        "/a%5c..%5cadmin",
        "/a\tb",
        "/a\nb",
        "/a b",
        "/a%00b",
        "/a%0d%0ab",
        "/a\x7fb",
        "/a/..;/admin",
        "/a/..;x=1/admin",
        "/a/.;x=1/admin",
        "/a/%2e%2e;/b",
        "/a/%2e%2e%3b/b",
        "/%252e%252e/admin",
        "/%25252e%25252e/admin",
        "/a/%2525252e%2525252e/b",
        "/a/%c0%ae%c0%ae/b",
        "/a/%c0%af../b",
        "/a/%ff/b",
        "/a/\u2025/b",
        "/caf\u00e9",
        "/a?q=\u00e9",
    ],
)
def test_cannot_override_provider_origin_or_path(path):
    with pytest.raises(ValueError):
        client().request("GET", path)


def test_retries_only_safe_methods_or_idempotent_writes(monkeypatch):
    calls = []

    def send(request, _timeout):
        calls.append(request)
        return FakeResponse(503 if len(calls) == 1 else 200)

    monkeypatch.setattr(services, "_open", send)
    monkeypatch.setattr(services.time, "sleep", lambda _wait: None)
    response = client(retries=2).request("GET", "/resource")
    assert response.status == 200 and len(calls) == 2

    calls.clear()
    response = client(retries=2).request("POST", "/items", payload={"quantity": 1})
    assert response.status == 503 and len(calls) == 1

    calls.clear()
    response = client(retries=2).request(
        "POST", "/items", payload={"quantity": 1}, idempotency_key="signed-safe-1"
    )
    assert response.status == 200 and len(calls) == 2
    assert calls[-1].get_header("Idempotency-key") == "signed-safe-1"


def test_bounded_responses_and_sanitized_transport_error(monkeypatch):
    monkeypatch.setattr(services, "_open", lambda *_args: FakeResponse(200, b"x" * 8))
    with pytest.raises(ProviderTransportError):
        client(max_response_bytes=4).request("GET", "/ok?token=private")

    def fail(*_args):
        raise urllib.error.URLError("https://private-url/?token=secret")

    monkeypatch.setattr(services, "_open", fail)
    with pytest.raises(ProviderTransportError, match="Provider request failed") as error:
        client(retries=0).request("GET", "/ok")
    assert "secret" not in str(error.value)


def test_no_redirect_to_other_origins():
    assert (
        services._NoRedirect().redirect_request(None, None, 302, "", {}, "https://evil.example")
        is None
    )


@pytest.mark.parametrize(
    "path",
    [
        "/items/a.b",
        "/items/..hidden",
        "/v1/a%20b?q=x%2Fy&r=..",
        "/items/a;v=1/b",
        "/items/...;x/b",
        "/items/100%25",
        "/items/%2520",
        "/caf%C3%A9?q=%252e%252e&r=..;",
    ],
)
def test_ordinary_paths_are_still_accepted(monkeypatch, path):
    seen = []
    monkeypatch.setattr(
        services, "_open", lambda request, _timeout: seen.append(request) or FakeResponse(200)
    )
    assert client().request("GET", path).status == 200
    assert seen[0].full_url == "https://api.vendor.example/v1" + path


def test_response_repr_does_not_print_the_body():
    response = services.ProviderResponse(status=200, body=b'{"token":"private-body"}')
    assert "private-body" not in repr(response)
    assert "200" in repr(response)
    assert response.json() == {"token": "private-body"}


class ErrorBody:
    """Stands in for the socket-backed body of an HTTP error response."""

    def __init__(self, data=b"", error=None):
        self.data = io.BytesIO(data)
        self.error = error
        self.closed = False

    def read(self, size=-1):
        if self.error is not None:
            raise self.error
        return self.data.read(size)

    def close(self):
        self.closed = True


def http_error(status, body):
    return urllib.error.HTTPError("https://api.vendor.example/v1/x", status, "msg", {}, body)


def test_error_response_body_is_returned_and_closed(monkeypatch):
    body = ErrorBody(b'{"detail":"nope"}')

    def send(*_args):
        raise http_error(422, body)

    monkeypatch.setattr(services, "_open", send)
    response = client().request("POST", "/items", payload={})
    assert (response.status, response.json()) == (422, {"detail": "nope"})
    assert body.closed


@pytest.mark.parametrize(
    "failure",
    [
        TimeoutError("stalled error body"),
        ssl.SSLError("record layer failure"),
        OSError("socket gone"),
        http.client.IncompleteRead(b"partial"),
    ],
)
def test_stalled_error_body_is_a_sanitized_retryable_transport_error(monkeypatch, failure):
    bodies = []

    def send(*_args):
        bodies.append(ErrorBody(error=failure))
        raise http_error(500, bodies[-1])

    monkeypatch.setattr(services, "_open", send)
    monkeypatch.setattr(services.time, "sleep", lambda _wait: None)
    with pytest.raises(ProviderTransportError, match="Provider request failed"):
        client(retries=2).request("GET", "/x")
    assert len(bodies) == 3 and all(body.closed for body in bodies)

    bodies.clear()
    with pytest.raises(ProviderTransportError, match="Provider request failed"):
        client(retries=2).request("POST", "/x", payload={})
    assert len(bodies) == 1 and bodies[0].closed


class BrokenResponse(FakeResponse):
    def __init__(self, error):
        super().__init__(200)
        self.error = error

    def read(self, size):
        raise self.error


@pytest.mark.parametrize(
    "failure",
    [
        ssl.SSLError("decryption failed"),
        OSError("socket gone"),
        TimeoutError("read timed out"),
        http.client.IncompleteRead(b"partial"),
    ],
)
def test_read_failures_are_retried_only_when_the_request_is_repeatable(monkeypatch, failure):
    calls = []

    def send(request, _timeout):
        calls.append(request)
        return BrokenResponse(failure) if len(calls) == 1 else FakeResponse(200)

    monkeypatch.setattr(services, "_open", send)
    monkeypatch.setattr(services.time, "sleep", lambda _wait: None)
    assert client(retries=2).request("GET", "/x").status == 200
    assert len(calls) == 2

    calls.clear()
    with pytest.raises(ProviderTransportError, match="Provider request failed"):
        client(retries=2).request("POST", "/x", payload={})
    assert len(calls) == 1

    calls.clear()
    response = client(retries=2).request("POST", "/x", payload={}, idempotency_key="key-1")
    assert response.status == 200 and len(calls) == 2


class Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


class DripResponse(FakeResponse):
    """Sends one byte per socket read, each just inside the per-read timeout."""

    def __init__(self, clock, total, step):
        super().__init__(200, b"x" * total)
        self.clock = clock
        self.step = step
        self.reads = 0

    def read1(self, size):
        self.reads += 1
        self.clock.now += self.step
        return self.stream.read(min(size, 1))


def test_slow_drip_body_is_cut_off_by_the_total_deadline(monkeypatch):
    clock = Clock()
    responses = []

    def send(*_args):
        responses.append(DripResponse(clock, total=1000, step=0.9))
        return responses[-1]

    monkeypatch.setattr(services, "_clock", clock)
    monkeypatch.setattr(services, "_open", send)
    with pytest.raises(ProviderTransportError, match="Provider request failed"):
        client(timeout=2.0, retries=0).request("GET", "/slow")
    # 0.9 s per read stays under the 2 s socket timeout, yet the body is abandoned
    # after ~2 s in total instead of ~15 minutes.
    assert responses[0].reads <= 3


def test_body_within_the_deadline_is_read_completely_in_chunks(monkeypatch):
    clock = Clock()
    monkeypatch.setattr(services, "_clock", clock)
    monkeypatch.setattr(services, "_open", lambda *_args: DripResponse(clock, total=5, step=0.1))
    assert client(timeout=2.0).request("GET", "/ok").body == b"xxxxx"

    monkeypatch.setattr(services, "_open", lambda *_args: DripResponse(clock, total=9, step=0.0))
    with pytest.raises(ProviderTransportError, match="exceeds allowed size"):
        client(max_response_bytes=4).request("GET", "/big")
