from datetime import datetime, timedelta, timezone

import pytest

from oneshot.models import IGConfig, Token
from oneshot.services import publish


class FakeResp:
    def __init__(self, json_data=None, text="", status=200, headers=None):
        self._json = json_data
        self.text = text
        self.status_code = status
        self.headers = headers or {}       # 0x0.st returns the delete token in one

    def json(self):
        return self._json

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")


class FakeHTTP:
    def __init__(self, handler):
        self.handler = handler
        self.calls = []

    def get(self, url, params=None, **kw):
        self.calls.append(("GET", url, params))
        return self.handler("GET", url, params)

    def post(self, url, params=None, data=None, files=None, **kw):
        self.calls.append(("POST", url, params))
        return self.handler("POST", url, params)


NOW = datetime(2026, 7, 17, tzinfo=timezone.utc)


def test_load_token_bootstraps_file(tmp_path):
    store = publish.TokenStore(tmp_path / "tok.json")
    tok = store.load("SEED", now=NOW)
    assert tok.access_token == "SEED"
    assert store.load("DIFFERENT", now=NOW).access_token == "SEED"   # reads the cached file


def test_refresh_skipped_when_fresh(tmp_path):
    tok = Token("T", NOW - timedelta(days=5))
    http = FakeHTTP(lambda *a: pytest.fail("should not call http"))
    out = publish.TokenStore(tmp_path / "t.json").refresh_if_stale(tok, http, now=NOW)
    assert out.access_token == "T"
    assert http.calls == []


def test_refresh_runs_when_stale(tmp_path):
    tok = Token("OLD", NOW - timedelta(days=45))
    store = publish.TokenStore(tmp_path / "t.json")

    def handler(method, url, params):
        assert "refresh_access_token" in url
        assert params["grant_type"] == "ig_refresh_token"
        return FakeResp({"access_token": "NEW", "expires_in": 5184000})

    out = store.refresh_if_stale(tok, FakeHTTP(handler), now=NOW)
    assert out.access_token == "NEW"
    assert out.obtained_at == NOW
    assert store.load("x", now=NOW).access_token == "NEW"


def _uguu_resp(url="https://h.uguu.se/a.jpg"):
    return FakeResp({"success": True, "files": [{"url": url}]})


def test_upload_public_returns_uguu_url_first():
    http = FakeHTTP(lambda *a: _uguu_resp())
    assert publish.upload_public(b"data", http) == "https://h.uguu.se/a.jpg"


def test_upload_public_raises_when_all_hosts_fail():
    http = FakeHTTP(lambda *a: FakeResp(text="ERROR: something"))
    with pytest.raises(RuntimeError, match="all image hosts failed"):
        publish.upload_public(b"data", http)


def test_upload_public_falls_back_when_first_host_unusable():
    def handler(method, url, params):
        if "uguu.se" in url:
            return FakeResp({"success": False, "files": []})
        if "tmpfiles.org" in url:
            return FakeResp({"data": {"url": "https://tmpfiles.org/z/a.jpg"}})
        raise AssertionError("should not reach later hosts")
    assert publish.upload_public(b"data", FakeHTTP(handler)) == "https://tmpfiles.org/dl/z/a.jpg"


def test_host_chain_orders_reliable_hosts_first():
    names = [n for n, _ in publish.host_chain(None)]
    assert names[0] == "uguu"
    assert "imgbb" not in names
    assert names[-1] == "0x0.st"
    assert "imgbb" in [n for n, _ in publish.host_chain("KEY")]


def _publisher(http, **kw):
    pub = publish.InstagramPublisher(IGConfig(user_id="123", access_token="LIVE"), http, **kw)
    pub.arm()          # cli.publish_attempt does this for real; see test_refuses_to_publish_unarmed
    return pub


def test_wait_finished_polls_until_ready():
    statuses = ["IN_PROGRESS", "IN_PROGRESS", "FINISHED"]
    http = FakeHTTP(lambda *a: FakeResp({"status_code": statuses.pop(0)}))
    _publisher(http)._wait_finished("C1", sleep=lambda *_: None)
    assert statuses == []


def test_wait_finished_raises_on_error():
    http = FakeHTTP(lambda *a: FakeResp({"status_code": "ERROR"}))
    with pytest.raises(RuntimeError, match="failed processing"):
        _publisher(http)._wait_finished("C1", sleep=lambda *_: None)


def test_publish_full_flow():
    def handler(method, url, params):
        if "uguu.se" in url:
            return _uguu_resp("https://h.uguu.se/x.jpg")
        if url.endswith("/123/media"):
            assert params["image_url"] == "https://h.uguu.se/x.jpg"
            assert params["caption"] == "quiet street"
            return FakeResp({"id": "CONTAINER1"})
        if "CONTAINER1" in url and method == "GET":
            return FakeResp({"status_code": "FINISHED"})
        if url.endswith("/media_publish"):
            assert params["creation_id"] == "CONTAINER1"
            return FakeResp({"id": "MEDIA9"})
        if url.endswith("/MEDIA9"):
            return FakeResp({"permalink": "https://instagram.com/p/MEDIA9"})
        raise AssertionError(f"unexpected call {method} {url}")

    rec = _publisher(FakeHTTP(handler)).publish(b"img", "quiet street", sleep=lambda *_: None)
    assert rec["media_id"] == "MEDIA9"
    assert rec["permalink"] == "https://instagram.com/p/MEDIA9"
    assert rec["host"] == "uguu"


def test_publish_falls_through_when_meta_rejects_first_host():
    def handler(method, url, params):
        if "uguu.se" in url:
            return _uguu_resp("https://h.uguu.se/bad.jpg")
        if "tmpfiles.org" in url:
            return FakeResp({"data": {"url": "https://tmpfiles.org/z/ok.jpg"}})
        if url.endswith("/123/media"):
            if "uguu" in params["image_url"]:
                return FakeResp({"error": {"message": "media could not be fetched"}}, status=400)
            assert params["image_url"] == "https://tmpfiles.org/dl/z/ok.jpg"
            return FakeResp({"id": "C2"})
        if "C2" in url and method == "GET":
            return FakeResp({"status_code": "FINISHED"})
        if url.endswith("/media_publish"):
            return FakeResp({"id": "MEDIA2"})
        if url.endswith("/MEDIA2"):
            return FakeResp({"permalink": "https://instagram.com/p/MEDIA2"})
        raise AssertionError(f"unexpected call {method} {url}")

    rec = _publisher(FakeHTTP(handler)).publish(b"img", "cap", sleep=lambda *_: None)
    assert rec["media_id"] == "MEDIA2"
    assert rec["host"] == "tmpfiles"
    assert rec["image_url"] == "https://tmpfiles.org/dl/z/ok.jpg"


def test_publish_raises_when_every_host_rejected():
    def handler(method, url, params):
        if "uguu.se" in url:
            return _uguu_resp()
        if "tmpfiles.org" in url:
            return FakeResp({"data": {"url": "https://tmpfiles.org/z/a.jpg"}})
        if "catbox" in url:
            return FakeResp(text="https://files.catbox.moe/a.jpg")
        if url.endswith("/media"):
            return FakeResp({"error": {"message": "nope"}}, status=500)
        return FakeResp(text="")
    with pytest.raises(RuntimeError, match="could not publish via any host"):
        _publisher(FakeHTTP(handler)).publish(b"img", "cap", sleep=lambda *_: None)
