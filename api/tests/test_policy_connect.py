import httpx
import pytest
from repomind import provider


@pytest.mark.parametrize(
    "kind",
    [
        httpx.ConnectError,
        httpx.ConnectTimeout,
        httpx.WriteError,
        httpx.ReadTimeout,
        httpx.RemoteProtocolError,
    ],
)
def test_setup_only(monkeypatch, kind):
    calls = []
    monkeypatch.setattr(provider.time, "sleep", lambda n: None)

    def send(self, r):
        calls.append(1)
        if len(calls) < 5:
            raise kind("setup")
        return httpx.Response(429)

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", send)
    with provider._PolicyTransport(trust_env=False) as transport:
        req = httpx.Request("POST", "https://example.invalid/v1")
        if kind in (httpx.ConnectError, httpx.ConnectTimeout):
            assert transport.handle_request(req).status_code == 429
            assert len(calls) == 5
        else:
            with pytest.raises(kind):
                transport.handle_request(req)
            assert len(calls) == 1


def test_setup_bounded(monkeypatch):
    calls = []
    monkeypatch.setattr(provider.time, "sleep", lambda n: None)

    def send(self, r):
        calls.append(1)
        raise httpx.ConnectError("no tls")

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", send)
    with provider._PolicyTransport(trust_env=False) as t, pytest.raises(httpx.ConnectError):
        t.handle_request(httpx.Request("POST", "https://example.invalid/"))
    assert len(calls) == 12
