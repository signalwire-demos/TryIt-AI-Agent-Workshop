"""Fake Sigmond search server for the SDK's native_vector_search skill (remote mode).

The skill talks to the server through signalwire.utils.url_validator._PublicSession
(GET {base}/health, POST {base}/search), so the fake patches that class and
the SSRF DNS check, and never touches the network.
"""
import pytest
import requests


class _Resp:
    def __init__(self, status, body):
        self.status_code, self._body, self.text = status, body, str(body)

    def json(self):
        return self._body


@pytest.fixture
def fake_search(monkeypatch):
    import signalwire.utils.url_validator as uv

    def setup(results=None, healthy=True):
        calls = []
        monkeypatch.setattr(uv, "validate_url", lambda *a, **k: True)

        def get(self, url, **kw):
            calls.append(("GET", url, kw))
            if not healthy:
                raise requests.ConnectionError("fake: server down")
            return _Resp(200, {"status": "healthy"})

        def post(self, url, **kw):
            calls.append(("POST", url, kw))
            return _Resp(200, {"results": results or []})

        monkeypatch.setattr(uv._PublicSession, "get", get)
        monkeypatch.setattr(uv._PublicSession, "post", post)
        return calls

    return setup
