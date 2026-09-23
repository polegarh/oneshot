"""Uploads to public image hosts come back down.

Publishing to Instagram needs a URL Meta can fetch, so every post puts a full
resolution frame on a free anonymous host first. Until this file existed nothing
ever took them down again: the render strips EXIF, so the photo carries no GPS
or camera serial, but the photo itself stayed on someone else's server. How long
for was not even uniform — imgbb expired in an hour, 0x0.st kept it for thirty
days, and catbox kept it until two years after the last time anyone looked."""

from datetime import datetime

import pytest

from oneshot import cli
from oneshot.models import IGConfig
from oneshot.services import publish
from oneshot.services.library import Queue
from tests.conftest import make_jpeg


class Resp:
    def __init__(self, text="", json_data=None, headers=None, status=200):
        self.text = text
        self._json = json_data
        self.headers = headers or {}
        self.status_code = status

    def json(self):
        return self._json

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")


class RecordingHTTP:
    """Records every POST so a test can assert what a host was actually told."""

    def __init__(self, handler):
        self.handler = handler
        self.posts = []

    def post(self, url, params=None, data=None, files=None, **kw):
        self.posts.append({"url": url, "data": data or {}, "params": params or {}})
        return self.handler(url, data or {})

    def get(self, url, params=None, **kw):
        return self.handler(url, params or {})


# --------------------------------------------------------------------------
# What the hosts give us to delete with
# --------------------------------------------------------------------------

def test_zero_x_zero_keeps_the_management_token_and_bounds_the_lifetime():
    """0x0.st hands back an X-Token header once, on the upload, and never again.
    Not reading it there is the whole reason the image could not be deleted."""
    http = RecordingHTTP(lambda url, data: Resp(text="https://0x0.st/ab.jpg\n",
                                                headers={"X-Token": "TOK123"}))
    up = publish._zero_x_zero(b"data", http, "x.jpg")

    assert up.url == "https://0x0.st/ab.jpg"
    assert up.delete == {"host": "0x0.st", "url": "https://0x0.st/ab.jpg", "token": "TOK123"}
    assert http.posts[0]["data"]["expires"] == str(publish.UPLOAD_EXPIRY_HOURS), (
        "without an expires field 0x0.st keeps the file for 30 days minimum, so "
        "a delete that fails leaves the image up for a month"
    )


def test_zero_x_zero_without_a_token_still_uploads():
    """A host that stops sending the header must cost cleanup, never the post."""
    http = RecordingHTTP(lambda url, data: Resp(text="https://0x0.st/ab.jpg"))
    up = publish._zero_x_zero(b"data", http, "x.jpg")
    assert up.url == "https://0x0.st/ab.jpg"
    assert up.delete is None


def test_catbox_is_undeletable_anonymously_and_deletable_with_a_userhash():
    """This is the uncomfortable one. catbox has no per-file token: deletion
    takes the userhash of an account. Uploading anonymously — which is what
    oneshot does unless CATBOX_USERHASH is set — puts a photo on a public host
    that keeps it until two years after its last view, with no way to recall it."""
    http = RecordingHTTP(lambda url, data: Resp(text="https://files.catbox.moe/ab.jpg"))

    anon = publish._catbox(b"data", http, "x.jpg")
    assert anon.url == "https://files.catbox.moe/ab.jpg"
    assert anon.delete is None
    assert "userhash" not in http.posts[0]["data"]

    owned = publish._catbox(b"data", http, "x.jpg", userhash="UH")
    assert owned.delete == {"host": "catbox", "file": "ab.jpg", "userhash": "UH"}
    assert http.posts[1]["data"]["userhash"] == "UH"


def test_the_self_expiring_hosts_offer_nothing_to_delete():
    """uguu (3h), tmpfiles (~1h) and imgbb (1h, we send expiration=3600) clean up
    after themselves. A delete handle for them would be a handle nobody can use."""
    uguu = publish._uguu(b"d", RecordingHTTP(
        lambda url, data: Resp(json_data={"files": [{"url": "https://uguu.se/a.jpg"}]})), "x.jpg")
    tmp = publish._tmpfiles(b"d", RecordingHTTP(
        lambda url, data: Resp(json_data={"data": {"url": "https://tmpfiles.org/1/a.jpg"}})), "x.jpg")
    img = publish._imgbb(b"d", RecordingHTTP(
        lambda url, data: Resp(json_data={"success": True, "data": {"url": "https://i.ibb.co/a.jpg"}})),
        "x.jpg", key="K")
    assert [u.delete for u in (uguu, tmp, img)] == [None, None, None]


# --------------------------------------------------------------------------
# Deleting
# --------------------------------------------------------------------------

def test_delete_sends_what_each_host_documents():
    http = RecordingHTTP(lambda url, data: Resp(text="ok"))
    assert publish.delete_upload(
        {"host": "0x0.st", "url": "https://0x0.st/ab.jpg", "token": "T"}, http) is True
    assert publish.delete_upload(
        {"host": "catbox", "file": "ab.jpg", "userhash": "UH"}, http) is True

    assert http.posts[0]["url"] == "https://0x0.st/ab.jpg"
    assert http.posts[0]["data"] == {"token": "T", "delete": ""}
    assert http.posts[1]["data"] == {"reqtype": "deletefiles", "userhash": "UH",
                                     "files": "ab.jpg"}


@pytest.mark.parametrize("boom", [
    RuntimeError("host is down"),
    TimeoutError("the drip watchdog fired mid-cleanup"),
    KeyboardInterrupt(),
])
def test_deleting_never_raises_whatever_goes_wrong(boom):
    """Cleanup runs after the outcome of a post has been decided. An exception
    escaping it would replace that outcome with a housekeeping error — and the
    watchdog's TimeoutError is not an Exception, so catching Exception alone
    would let exactly the one that matters through."""
    def explode(url, data):
        raise boom

    assert publish.delete_upload(
        {"host": "0x0.st", "url": "u", "token": "T"}, RecordingHTTP(explode)) is False


def test_an_unknown_host_is_reported_not_guessed():
    assert publish.delete_upload({"host": "somewhere-new"}, RecordingHTTP(None)) is False
    assert publish.delete_upload(None, RecordingHTTP(None)) is False


# --------------------------------------------------------------------------
# What the publisher owes, and when
# --------------------------------------------------------------------------

def _publisher(http, **kw):
    pub = publish.InstagramPublisher(IGConfig(user_id="123", access_token="LIVE"), http, **kw)
    pub.arm()
    return pub


def _host_then_meta(host_text, host_headers=None, container_ok=True):
    """A fake internet: one public host, then Meta."""
    def handler(url, payload):
        if "0x0.st" in url and "graph" not in url:
            return Resp(text=host_text, headers=host_headers or {})
        if url.endswith("/media"):
            return Resp(json_data={"id": "C1"} if container_ok else {}, status=200 if container_ok else 400)
        if "fields" in (payload or {}):
            return Resp(json_data={"status_code": "FINISHED", "permalink": "p"})
        if url.endswith("/media_publish"):
            return Resp(json_data={"id": "M1"})
        return Resp(json_data={})
    return handler


def test_the_publisher_owes_a_takedown_from_the_moment_it_uploads():
    """Registered before Meta is asked about the URL, not after it accepts.

    A host that uploads and then fails Meta's fetch has still put the photo on
    the internet, and the chain moves on to the next host — that copy is the one
    nobody remembers, because nothing downstream ever names it again."""
    only_the_last_host = [("0x0.st", publish._zero_x_zero)]
    pub = _publisher(RecordingHTTP(_host_then_meta("https://0x0.st/a.jpg",
                                                   {"X-Token": "T"}, container_ok=False)))
    import oneshot.services.publish as mod
    original, mod.host_chain = mod.host_chain, lambda *a, **k: only_the_last_host
    try:
        with pytest.raises(RuntimeError):
            pub._container_for(b"img")
    finally:
        mod.host_chain = original

    assert pub.uploads == [{"host": "0x0.st", "url": "https://0x0.st/a.jpg", "token": "T"}], (
        "the upload happened, so the takedown is owed even though no container "
        "was ever built from it"
    )


def test_release_empties_what_is_owed_and_reports_how_many():
    pub = _publisher(RecordingHTTP(lambda url, data: Resp(text="ok")))
    pub.uploads = [{"host": "0x0.st", "url": "u1", "token": "T"},
                   {"host": "catbox", "file": "f", "userhash": "UH"},
                   {"host": "uguu"}]                       # nothing to delete
    assert pub.release() == 2
    assert pub.uploads == []
    assert pub.release() == 0, "a second release must not double-delete"


def test_adopt_and_disown_move_the_obligation():
    pub = _publisher(RecordingHTTP(lambda url, data: Resp(text="ok")))
    items = [{"container_id": "C0", "delete": {"host": "0x0.st", "url": "u", "token": "T"}},
             {"container_id": "C1"}]
    pub.adopt(items)
    assert pub.uploads == [{"host": "0x0.st", "url": "u", "token": "T"}]
    pub.adopt(items)
    assert len(pub.uploads) == 1, "adopting the same stage twice must not queue it twice"
    pub.disown(items)
    assert pub.uploads == []


def test_the_returned_record_carries_no_delete_secret():
    """cmd_post_next appends the publisher's record to posted.jsonl verbatim, and
    a delete handle holds a 0x0.st management token or a catbox account userhash.
    Those would then sit in a plaintext log, one line per post, forever."""
    pub = _publisher(RecordingHTTP(_host_then_meta("x")))
    staged = [{"container_id": "C0", "image_url": "u", "host": "0x0.st",
               "delete": {"host": "0x0.st", "url": "u", "token": "SECRET"}}]
    record = pub.publish_carousel([], "caption", staged=staged)

    assert "SECRET" not in repr(record)
    assert [i.get("delete") for i in record["items"]] == [None]
    assert record["items"][0]["container_id"] == "C0"     # the rest survives
    assert pub.uploads == [staged[0]["delete"]], "adopted, so the boundary deletes it"


# --------------------------------------------------------------------------
# Arming (item 2): the case the AST tests cannot see
# --------------------------------------------------------------------------

def test_an_unarmed_publisher_refuses_to_publish():
    """The AST tests prove nothing in this repo can obtain a publisher outside
    cli.publish_attempt. They cannot see a publisher built by code that does not
    live in this repo, and neither could nesting the constructor. This can.

    Refusing before the upload matters as much as refusing before the POST: an
    unclassified attempt is one where a failure cannot tell "never posted" from
    "may already be live", which is the bug this whole boundary exists for."""
    pub = publish.InstagramPublisher(IGConfig(user_id="1", access_token="T"),
                                     RecordingHTTP(lambda url, data: Resp()))
    for call in (lambda: pub.publish(b"img", "c"),
                 lambda: pub.publish_carousel([b"img"], "c")):
        with pytest.raises(RuntimeError, match="never armed"):
            call()
    assert pub.publish_attempted is False


def test_the_boundary_arms_the_publisher_it_yields(tmp_path, monkeypatch):
    pub = publish.InstagramPublisher(IGConfig(user_id="1", access_token="T"),
                                     RecordingHTTP(lambda url, data: Resp()))
    monkeypatch.setattr(cli, "_publisher", lambda env: pub)
    with cli.publish_attempt("env") as yielded:
        assert yielded._armed is True


# --------------------------------------------------------------------------
# End to end through the commands
# --------------------------------------------------------------------------

@pytest.fixture
def queued(tmp_path, monkeypatch):
    from tests.test_carousel_drip import FakeIG
    for n in ("A.JPG", "B.JPG"):
        make_jpeg(tmp_path / n, capture=datetime(2026, 8, 2))
    Queue(tmp_path).enqueue([
        {"file": "A.JPG", "score": 9, "caption": "a", "set": "s", "carousel_caption": "tie"},
        {"file": "B.JPG", "score": 8.5, "caption": "b", "set": "s"},
    ])
    ig = FakeIG()
    monkeypatch.setattr(cli, "_publisher", lambda env: ig)
    return ig


def test_preflight_holds_the_uploads_until_the_stage_is_on_disk(tmp_path, queued):
    """A preflight that dies after building four of five containers has four
    images on a public host and nothing on disk that remembers them. It cleans up
    on the way out; only a saved stage takes the obligation over."""
    assert cli.main(["preflight", str(tmp_path)]) == 0
    assert queued.released == [], "a stage was written, so nothing is deleted yet"
    assert queued.uploads == []


def test_a_preflight_that_fails_before_saving_deletes_what_it_uploaded(tmp_path, queued,
                                                                       monkeypatch):
    from oneshot.services.publish import ContainerStage
    monkeypatch.setattr(ContainerStage, "save",
                        lambda *a, **k: (_ for _ in ()).throw(OSError("disk full")))
    assert cli.main(["preflight", str(tmp_path)]) == 1
    assert queued.released == [{"host": "0x0.st", "url": "u0", "token": "T"},
                               {"host": "0x0.st", "url": "u1", "token": "T"}]


def test_posting_deletes_the_staged_uploads(tmp_path, queued):
    cli.main(["preflight", str(tmp_path)])
    assert cli.main(["post-next", str(tmp_path), "--force"]) == 0
    assert queued.released == [{"host": "0x0.st", "url": "u0", "token": "T"},
                               {"host": "0x0.st", "url": "u1", "token": "T"}]


def test_a_post_that_may_be_live_still_deletes_its_uploads(tmp_path, monkeypatch):
    """The path where forgetting is easiest. The post may be on the account, the
    run is about to record an unknown outcome — and the images are still up."""
    from tests.test_carousel_drip import FakeIG
    make_jpeg(tmp_path / "A.JPG", capture=datetime(2026, 8, 2))
    Queue(tmp_path).enqueue([{"file": "A.JPG", "score": 9, "caption": "a"}])
    ig = FakeIG(fail_after_publish=True)
    ig.uploads = [{"host": "0x0.st", "url": "u", "token": "T"}]
    monkeypatch.setattr(cli, "_publisher", lambda env: ig)

    assert cli.main(["post-next", str(tmp_path), "--force"]) == 1
    assert ig.released == [{"host": "0x0.st", "url": "u", "token": "T"}]


def test_a_discarded_stage_is_adopted_before_it_is_cleared(tmp_path, queued):
    """An expired container is still a live image. Clearing the stage without
    adopting it first would drop the only record that the upload exists."""
    cli.main(["preflight", str(tmp_path)])
    queued.usable = False                  # Meta says the containers are gone
    assert cli.main(["post-next", str(tmp_path), "--force"]) == 0
    assert {tuple(sorted(h.items())) for h in queued.released} >= {
        tuple(sorted({"host": "0x0.st", "url": "u0", "token": "T"}.items())),
        tuple(sorted({"host": "0x0.st", "url": "u1", "token": "T"}.items())),
    }


def test_the_userhash_reaches_the_publisher_from_the_env_file(tmp_path, monkeypatch):
    """A one-line pass-through, tested because getting it wrong is invisible:
    a misspelt key means catbox silently keeps uploading anonymously, which is
    the exact state this change exists to end, and nothing would look wrong."""
    env = tmp_path / ".env"
    env.write_text("IG_USER_ID=1\nIG_ACCESS_TOKEN=T\nCATBOX_USERHASH=UH\n")
    monkeypatch.setattr(publish, "build_session", lambda *a, **k: RecordingHTTP(None))
    monkeypatch.setattr(publish.TokenStore, "refresh_if_stale", lambda self, tok, http: tok)
    monkeypatch.setattr(publish.TokenStore, "load",
                        lambda self, bootstrap, now=None: publish.Token(bootstrap, datetime.now()))

    pub = cli._publisher(str(env))
    assert pub.catbox_userhash == "UH"
