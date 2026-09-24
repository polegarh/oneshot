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
from oneshot.config import CredentialScope
from oneshot.models import IGConfig
from oneshot.services import publish
from oneshot.services.library import Queue
from oneshot.services.publish import DeleteHandle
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
    assert up.delete == {"host": "0x0.st", "url": "https://0x0.st/ab.jpg"}
    assert up.delete.secret == "TOK123", "the token is kept, just not as a dict field"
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
    assert owned.delete == {"host": "catbox", "file": "ab.jpg"}
    assert owned.delete.secret == "UH"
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
        DeleteHandle("0x0.st", "T", url="https://0x0.st/ab.jpg"), http) is True
    assert publish.delete_upload(
        DeleteHandle("catbox", "UH", file="ab.jpg"), http) is True

    assert http.posts[0]["url"] == "https://0x0.st/ab.jpg"
    assert http.posts[0]["data"] == {"token": "T", "delete": ""}
    assert http.posts[1]["data"] == {"reqtype": "deletefiles", "userhash": "UH",
                                     "files": "ab.jpg"}


@pytest.mark.parametrize("boom", [
    RuntimeError("host is down"),
    TimeoutError("the drip watchdog fired mid-cleanup"),
    ValueError("nonsense from the host"),
])
def test_ordinary_failures_are_swallowed(boom):
    """Cleanup runs after the outcome of a post has been decided, so an exception
    escaping it would replace that outcome with a housekeeping error.

    TimeoutError is in this list on purpose, and `except Exception` is enough for
    it: TimeoutError -> OSError -> Exception. The comment here used to claim the
    opposite — that the watchdog's TimeoutError is not an Exception and so needed
    BaseException. That was false. The behaviour was right and the reason written
    next to it was wrong, which is the more durable kind of mistake: the next
    person keeps the catch because of a justification that does not hold."""
    def explode(url, data):
        raise boom

    assert publish.delete_upload(
        DeleteHandle("0x0.st", "T", url="u"), RecordingHTTP(explode)) is False


@pytest.mark.parametrize("boom", [KeyboardInterrupt(), SystemExit(1), GeneratorExit()])
def test_the_three_that_must_still_get_through(boom):
    """What BaseException actually added over Exception was these three, and they
    are exactly the ones that should propagate. Swallowing KeyboardInterrupt made
    Ctrl-C need one press per pending handle — a cleanup that fights the operator
    trying to stop it."""
    def explode(url, data):
        raise boom

    with pytest.raises(type(boom)):
        publish.delete_upload(DeleteHandle("0x0.st", "T", url="u"), RecordingHTTP(explode))


def test_a_host_with_no_delete_api_is_not_a_failure():
    """None, not False. uguu, tmpfiles and imgbb expire within hours on their
    own, so warning that their uploads "could NOT be deleted" would be noise
    about the hosts that are already fine."""
    assert publish.delete_upload(DeleteHandle("somewhere-new"), RecordingHTTP(None)) is None
    assert publish.delete_upload(None, RecordingHTTP(None)) is None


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

    assert pub.uploads == [DeleteHandle("0x0.st", "T", url="https://0x0.st/a.jpg")], (
        "the upload happened, so the takedown is owed even though no container "
        "was ever built from it"
    )


def test_a_delete_that_fails_is_reported_not_counted_as_nothing_to_do():
    """0 deleted used to mean both "nothing was owed" and "every delete failed".
    The second is the only case where an image is still up and nobody knows, and
    it looked exactly like the quiet good one."""
    pub = _publisher(RecordingHTTP(lambda url, data: Resp(text="ok", status=500)))
    pub.uploads = [DeleteHandle("0x0.st", "T", url="u1"),
                   DeleteHandle("catbox", "UH", file="f")]
    assert pub.release() == (0, 2)


def test_release_empties_what_is_owed_and_reports_how_many():
    pub = _publisher(RecordingHTTP(lambda url, data: Resp(text="ok")))
    pub.uploads = [DeleteHandle("0x0.st", "T", url="u1"),
                   DeleteHandle("catbox", "UH", file="f"),
                   DeleteHandle("uguu")]                   # nothing to delete
    assert pub.release() == (2, 0)
    assert pub.uploads == []
    assert pub.release() == (0, 0), "a second release must not double-delete"


def test_adopt_and_disown_move_the_obligation():
    pub = _publisher(RecordingHTTP(lambda url, data: Resp(text="ok")))
    items = [{"container_id": "C0", "delete": DeleteHandle("0x0.st", "T", url="u")},
             {"container_id": "C1"}]
    pub.adopt(items)
    assert pub.uploads == [DeleteHandle("0x0.st", "T", url="u")]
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
               "delete": DeleteHandle("0x0.st", "SECRET", url="u")}]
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
    with cli.publish_attempt("env", approved=True) as yielded:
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
    assert cli.main(["preflight", str(tmp_path), "--env", str(tmp_path / ".env"), "--yes"]) == 0
    assert queued.released == [], "a stage was written, so nothing is deleted yet"
    assert queued.uploads == []


def test_a_preflight_that_fails_before_saving_deletes_what_it_uploaded(tmp_path, queued,
                                                                       monkeypatch):
    from oneshot.services.publish import ContainerStage
    monkeypatch.setattr(ContainerStage, "save",
                        lambda *a, **k: (_ for _ in ()).throw(OSError("disk full")))
    assert cli.main(["preflight", str(tmp_path), "--env", str(tmp_path / ".env"), "--yes"]) == 1
    assert queued.released[:2] == [DeleteHandle("0x0.st", "T", url="u0"),
                                   DeleteHandle("0x0.st", "T", url="u1")]


def test_posting_deletes_the_staged_uploads(tmp_path, queued):
    cli.main(["preflight", str(tmp_path), "--env", str(tmp_path / ".env"), "--yes"])
    assert cli.main(["post-next", str(tmp_path), "--force", "--env", str(tmp_path / ".env"), "--yes"]) == 0
    assert queued.released[:2] == [DeleteHandle("0x0.st", "T", url="u0"),
                                   DeleteHandle("0x0.st", "T", url="u1")]


def test_a_post_that_may_be_live_still_deletes_its_uploads(tmp_path, monkeypatch):
    """The path where forgetting is easiest. The post may be on the account, the
    run is about to record an unknown outcome — and the images are still up."""
    from tests.test_carousel_drip import FakeIG
    make_jpeg(tmp_path / "A.JPG", capture=datetime(2026, 8, 2))
    Queue(tmp_path).enqueue([{"file": "A.JPG", "score": 9, "caption": "a"}])
    ig = FakeIG(fail_after_publish=True)
    ig.uploads = [DeleteHandle("0x0.st", "T", url="u")]
    monkeypatch.setattr(cli, "_publisher", lambda env: ig)

    assert cli.main(["post-next", str(tmp_path), "--force", "--env", str(tmp_path / ".env"), "--yes"]) == 1
    assert DeleteHandle("0x0.st", "T", url="u") in ig.released


def test_a_discarded_stage_is_adopted_before_it_is_cleared(tmp_path, queued):
    """An expired container is still a live image. Clearing the stage without
    adopting it first would drop the only record that the upload exists."""
    cli.main(["preflight", str(tmp_path), "--env", str(tmp_path / ".env"), "--yes"])
    queued.usable = False                  # Meta says the containers are gone
    assert cli.main(["post-next", str(tmp_path), "--force", "--env", str(tmp_path / ".env"), "--yes"]) == 0
    # Equality, not a superset. A `>=` here passed before the fake built any
    # containers of its own, so it said nothing about what else was released —
    # a loose assertion that happens to be safe also happens to hide the gap.
    assert queued.released == [DeleteHandle("0x0.st", "T", url="u0"),
                               DeleteHandle("0x0.st", "T", url="u1"),
                               DeleteHandle("0x0.st", "T", url="live0"),
                               DeleteHandle("0x0.st", "T", url="live1")]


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

    pub = cli._publisher(CredentialScope.named(str(env)))
    assert pub.catbox_userhash == "UH"


# --------------------------------------------------------------------------
# B1: the guard is on the value, not on each consumer
# --------------------------------------------------------------------------

def test_a_handle_redacts_itself_however_it_is_rendered():
    """The previous version scrubbed ONE consumer — the record written to
    posted.jsonl. Four sibling paths leaked the same value anyway: the
    single-image record, preflight printing an item, the all-hosts-failed error
    naming self.uploads, and delete_upload printing what it was given. Fixing
    each would have left the fifth.

    This is why print matters as much as the log file: BOTH launchd plists send
    StandardOutPath and StandardErrorPath to .drip.log, appended forever and
    never rotated. Stdout in this system is a second plaintext log."""
    h = DeleteHandle("0x0.st", "SUPERSECRET", url="https://0x0.st/a.jpg")

    renderings = [
        repr(h), str(h), f"{h}", "%s" % (h,), format(h),
        repr({"delete": h}), repr([h]), repr({"item": {"delete": h}}),   # nested
        str(Exception(f"all hosts failed — {[h]}")),
    ]
    for text in renderings:
        assert "SUPERSECRET" not in text, f"leaked through: {text}"
        assert "0x0.st" in text, "redacting must not make the handle unidentifiable"


def test_a_handle_carries_no_secret_into_json():
    """The other way out. The secret is not a dict item, so a handle that escapes
    into a record serialises without it — no exception, nothing to catch, and
    nothing leaked. Deliberately not made to raise: the only JSON write on the
    publish path is the posted-log line that prevents a double post."""
    import json
    blob = json.dumps({"items": [{"container_id": "C0",
                                  "delete": DeleteHandle("catbox", "USERHASH", file="a.jpg")}]})
    assert "USERHASH" not in blob
    assert json.loads(blob)["items"][0]["delete"] == {"host": "catbox", "file": "a.jpg"}


def test_the_secret_survives_a_round_trip_through_the_stage(tmp_path):
    """Redaction must not cost the thing its whole purpose. The stage is the one
    writer that reveals a handle, and what it reads back can still delete."""
    from oneshot.services.publish import ContainerStage

    stage = ContainerStage(tmp_path)
    handle = DeleteHandle("catbox", "USERHASH", file="a.jpg")
    stage.save("A.JPG", ["A.JPG"], [{"container_id": "C0", "delete": handle}], _Discard())

    assert "USERHASH" in stage.path.read_text(), "the stage is where the secret lives"
    assert oct(stage.path.stat().st_mode)[-3:] == "600", (
        "the file holding every delete secret specified no mode at all before: "
        "0644 under umask 022, 0664 under 002, 0600 under 077 — and a packaged "
        "app does not inherit the launching shell's umask"
    )

    back = stage.load("A.JPG", ["A.JPG"], _Discard())
    assert back[0]["delete"].secret == "USERHASH"
    http = RecordingHTTP(lambda url, data: Resp(text="ok"))
    assert publish.delete_upload(back[0]["delete"], http) is True
    assert http.posts[0]["data"]["userhash"] == "USERHASH"


def test_the_token_file_is_not_world_readable(tmp_path):
    """Same shape, same fix: a long-lived Instagram access token."""
    store = publish.TokenStore(tmp_path / "tok.json")
    store.load("SEED", now=datetime(2026, 9, 23))
    assert oct((tmp_path / "tok.json").stat().st_mode)[-3:] == "600"


# --------------------------------------------------------------------------
# B2: guard where the record is DESTROYED
# --------------------------------------------------------------------------

def test_destroying_a_stage_record_requires_naming_who_inherits_it():
    """adopt/disown were right at the call sites and three of four discard paths
    never called them. Making the adopter a required argument is what makes those
    three impossible to write, rather than merely wrong."""
    import inspect
    from oneshot.services.publish import ContainerStage

    for name in ("clear", "save"):
        params = inspect.signature(getattr(ContainerStage, name)).parameters
        assert "into" in params, f"{name} must name an adopter"
        assert params["into"].default is inspect.Parameter.empty, (
            f"{name}(into=...) with a default is a rule you can forget; without "
            "one it is a rule you cannot"
        )


class _Discard:
    """A stage counterparty for a test that is not asserting on ownership."""

    def adopt(self, items):
        return None

    def disown(self, items):
        return None


def _stage_with_uploads(tmp_path, files=("A.JPG", "B.JPG"), when=None):
    from oneshot.services.publish import ContainerStage
    stage = ContainerStage(tmp_path)
    items = [{"container_id": f"C{i}", "image_url": f"u{i}", "host": "0x0.st", "file": f,
              "delete": DeleteHandle("0x0.st", "T", url=f"u{i}")}
             for i, f in enumerate(files)]
    stage.save(files[0], list(files), items, _Discard(),
               **({"now": when} if when else {}))
    return stage


@pytest.mark.parametrize("why,files,age_hours", [
    ("aged past its TTL", ("A.JPG", "B.JPG"), publish.STAGE_SAFE_TTL_HOURS + 1),
    ("its file list changed", ("A.JPG", "Z.JPG"), 0),
])
def test_a_stage_that_load_refuses_is_still_deleted_later(tmp_path, queued, why,
                                                          files, age_hours):
    """load() refusing a stage does not remove it — it just stops anyone reading
    it. The record sits on disk with live uploads behind it until something
    clears it, and before this change that clear destroyed the handles.

    catbox is why this is not academic: the image stays up until two years after
    its last view, and the userhash that could have recalled it has been deleted
    along with the record. An expiry on the upload does not save that one."""
    from datetime import timedelta, timezone
    when = datetime.now(timezone.utc) - timedelta(hours=age_hours)
    _stage_with_uploads(tmp_path, files, when=when)

    assert cli.main(["post-next", str(tmp_path), "--force", "--env", str(tmp_path / ".env"), "--yes"]) == 0
    orphans = [h for h in (queued.released or []) if h["url"] in ("u0", "u1")]
    assert orphans, f"a stage refused because {why} left its uploads with nothing to delete them"


def test_preflight_force_over_a_live_stage_deletes_what_it_replaces(tmp_path, queued):
    """The fourth path, and the only one where the record is destroyed by a
    write rather than a clear."""
    cli.main(["preflight", str(tmp_path), "--env", str(tmp_path / ".env"), "--yes"])
    assert cli.main(["preflight", str(tmp_path), "--force", "--env", str(tmp_path / ".env"), "--yes"]) == 0
    assert queued.released == [DeleteHandle("0x0.st", "T", url="u0"),
                               DeleteHandle("0x0.st", "T", url="u1")], (
        "the containers the rebuild displaced still had images behind them"
    )


# --------------------------------------------------------------------------
# The read/refuse side: a rule is only worth what its worst input does
# --------------------------------------------------------------------------

@pytest.mark.parametrize("stored,expect_public", [
    ({"host": "0x0.st", "url": "https://0x0.st/a.jpg", "token": "LIVE"},
     {"host": "0x0.st", "url": "https://0x0.st/a.jpg"}),
    ({"host": "catbox", "file": "a.jpg", "userhash": "LIVE"},
     {"host": "catbox", "file": "a.jpg"}),
])
def test_a_row_from_the_previous_build_is_absorbed_not_carried(stored, expect_public):
    """The build before DeleteHandle wrote the secret as "token" or "userhash".
    Read back by a restore() that excluded only host and secret, such a row came
    out with the secret as an ordinary visible field and _secret=None — so its
    repr printed "redacted" beside the live token it was still carrying, and its
    delete posted token=None, failed, and reported success.

    Absorbed in the constructor rather than filtered in restore(), so this holds
    for a row written by any build and for a host adapter added later."""
    h = DeleteHandle.restore(stored)
    assert dict(h) == expect_public
    assert h.secret == "LIVE"
    assert "LIVE" not in repr(h)

    http = RecordingHTTP(lambda url, data: Resp(text="ok"))
    assert publish.delete_upload(h, http) is True
    sent = http.posts[0]["data"]
    assert "LIVE" in sent.values(), f"the delete must carry the real secret, sent {sent}"


def test_a_host_adapter_cannot_hand_back_a_bare_dict():
    """A plain dict would pass adopt() and release(), then fail inside
    delete_upload on the missing .secret, be swallowed, and report nothing to
    delete. Caught where it is written instead of where it stops working."""
    with pytest.raises(TypeError, match="DeleteHandle"):
        publish.Upload("https://x/a.jpg", "newhost", {"host": "newhost", "token": "T"})


def test_refusing_a_staged_record_is_also_abandoning_it(tmp_path, queued):
    """The fifth discard path, and the one that showed the rule was asserted
    rather than enforced. load() refuses an aged record and hands back None; the
    publish then fails at or after media_publish, so the success path's trailing
    clear never runs and record_uncertain destroys the record. Before, both
    sides claimed someone else had the handles: load() said nothing at all, and
    record_uncertain passed an adopter that claimed they were already spent."""
    from datetime import timedelta, timezone
    old = datetime.now(timezone.utc) - timedelta(hours=publish.STAGE_SAFE_TTL_HOURS + 1)
    _stage_with_uploads(tmp_path, ("A.JPG", "B.JPG"), when=old)
    queued.fail_after_publish = True

    assert cli.main(["post-next", str(tmp_path), "--force", "--env", str(tmp_path / ".env"), "--yes"]) == 1
    released = {h["url"] for h in queued.released}
    assert {"u0", "u1"} <= released, (
        f"the refused record's uploads were orphaned; released {released}"
    )


def test_a_stage_the_preflight_leaves_fresh_is_not_deleted(tmp_path, queued):
    """The other half of the same rule. A record that load() ACCEPTS is not
    abandoned, and a cleanup that cannot tell the two apart would delete the
    images the next run is about to publish."""
    cli.main(["preflight", str(tmp_path), "--env", str(tmp_path / ".env"), "--yes"])
    queued.released = []
    assert cli.main(["preflight", str(tmp_path), "--env", str(tmp_path / ".env"), "--yes"]) == 0     # fresh: a no-op
    assert queued.released == [], "a fresh stage must keep its uploads"
