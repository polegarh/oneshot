from datetime import datetime, timedelta, timezone

import pytest

from oneshot import publish
from oneshot.config import IGConfig


class FakeResp:
    def __init__(self, json_data=None, text="", status=200):
        self._json = json_data
        self.text = text
        self.status_code = status

    def json(self):
        return self._json

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")


class FakeHTTP:
    """Routes requests to a handler(method, url, params) -> FakeResp."""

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
    path = tmp_path / "tok.json"
    tok = publish.load_token("SEED", path=path, now=NOW)
    assert tok.access_token == "SEED"
    assert path.exists()
    # second load reads the cached file, not the bootstrap value
    again = publish.load_token("DIFFERENT", path=path, now=NOW)
    assert again.access_token == "SEED"


def test_refresh_skipped_when_fresh(tmp_path):
    tok = publish.Token("T", NOW - timedelta(days=5))
    http = FakeHTTP(lambda *a: pytest.fail("should not call http"))
    out = publish.refresh_if_stale(tok, http, path=tmp_path / "t.json", now=NOW)
    assert out.access_token == "T"
    assert http.calls == []


def test_refresh_runs_when_stale(tmp_path):
    tok = publish.Token("OLD", NOW - timedelta(days=45))
    path = tmp_path / "t.json"

    def handler(method, url, params):
        assert "refresh_access_token" in url
        assert params["grant_type"] == "ig_refresh_token"
        return FakeResp({"access_token": "NEW", "expires_in": 5184000})

    http = FakeHTTP(handler)
    out = publish.refresh_if_stale(tok, http, path=path, now=NOW)
    assert out.access_token == "NEW"
    assert out.obtained_at == NOW
    # persisted for next run
    reloaded = publish.load_token("x", path=path, now=NOW)
    assert reloaded.access_token == "NEW"


def _uguu_resp(url="https://h.uguu.se/a.jpg"):
    return FakeResp({"success": True, "files": [{"url": url}]})


def test_upload_public_returns_uguu_url_first():
    http = FakeHTTP(lambda *a: _uguu_resp())
    assert publish.upload_public(b"data", http) == "https://h.uguu.se/a.jpg"


def test_upload_public_raises_when_all_hosts_fail():
    # every host returns a non-URL / unusable body -> all fail -> raise
    http = FakeHTTP(lambda *a: FakeResp(text="ERROR: something"))
    with pytest.raises(RuntimeError, match="all image hosts failed"):
        publish.upload_public(b"data", http)


def test_upload_public_falls_back_when_first_host_unusable():
    # uguu returns no URL; tmpfiles (next) succeeds, with /dl/ inserted for Meta
    def handler(method, url, params):
        if "uguu.se" in url:
            return FakeResp({"success": False, "files": []})
        if "tmpfiles.org" in url:
            return FakeResp({"data": {"url": "https://tmpfiles.org/z/a.jpg"}})
        raise AssertionError("should not reach later hosts")
    url = publish.upload_public(b"data", FakeHTTP(handler))
    assert url == "https://tmpfiles.org/dl/z/a.jpg"


def test_host_chain_orders_reliable_hosts_first():
    names = [n for n, _ in publish.host_chain(None)]
    assert names[0] == "uguu"
    assert "imgbb" not in names          # no key -> imgbb omitted
    assert names[-1] == "0x0.st"         # least reliable last
    assert "imgbb" in [n for n, _ in publish.host_chain("KEY")]


def test_wait_finished_polls_until_ready():
    statuses = ["IN_PROGRESS", "IN_PROGRESS", "FINISHED"]

    def handler(method, url, params):
        return FakeResp({"status_code": statuses.pop(0)})

    http = FakeHTTP(handler)
    publish.wait_finished("C1", "T", http, sleep=lambda *_: None)
    assert statuses == []  # consumed all three


def test_wait_finished_raises_on_error():
    http = FakeHTTP(lambda *a: FakeResp({"status_code": "ERROR"}))
    with pytest.raises(RuntimeError, match="failed processing"):
        publish.wait_finished("C1", "T", http, sleep=lambda *_: None)


def test_publish_image_full_flow():
    cfg = IGConfig(user_id="123", access_token="LIVE")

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

    http = FakeHTTP(handler)
    rec = publish.publish_image(cfg, b"img", "quiet street", http, sleep=lambda *_: None)
    assert rec["media_id"] == "MEDIA9"
    assert rec["permalink"] == "https://instagram.com/p/MEDIA9"
    assert rec["host"] == "uguu"


def test_publish_image_falls_through_when_meta_rejects_first_host():
    """The bug we hit live: a host uploads fine but Meta can't fetch the URL.
    publish_image must move to the next host, not give up."""
    cfg = IGConfig(user_id="123", access_token="LIVE")

    def handler(method, url, params):
        if "uguu.se" in url:                              # host 1 uploads ok
            return _uguu_resp("https://h.uguu.se/bad.jpg")
        if "tmpfiles.org" in url:                         # host 2 uploads ok
            return FakeResp({"data": {"url": "https://tmpfiles.org/z/ok.jpg"}})
        if url.endswith("/123/media"):
            if "uguu" in params["image_url"]:             # Meta refuses uguu URL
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

    http = FakeHTTP(handler)
    rec = publish.publish_image(cfg, b"img", "cap", http, sleep=lambda *_: None)
    assert rec["media_id"] == "MEDIA2"
    assert rec["host"] == "tmpfiles"
    assert rec["image_url"] == "https://tmpfiles.org/dl/z/ok.jpg"


def test_publish_image_raises_when_every_host_rejected():
    cfg = IGConfig(user_id="123", access_token="LIVE")

    def handler(method, url, params):
        if "uguu.se" in url:
            return _uguu_resp()
        if "tmpfiles.org" in url:
            return FakeResp({"data": {"url": "https://tmpfiles.org/z/a.jpg"}})
        if "catbox" in url:
            return FakeResp(text="https://files.catbox.moe/a.jpg")
        if url.endswith("/media"):                        # Meta rejects them all
            return FakeResp({"error": {"message": "nope"}}, status=500)
        return FakeResp(text="")                          # 0x0 empty
    http = FakeHTTP(handler)
    with pytest.raises(RuntimeError, match="could not publish via any host"):
        publish.publish_image(cfg, b"img", "cap", http, sleep=lambda *_: None)
