"""Carousel publishing: the per-item seam, the preflight stage, and expiry."""
from datetime import datetime, timedelta, timezone

import pytest

from oneshot.models import IGConfig
from oneshot.services import publish
from oneshot.services.publish import ContainerStage
from tests.test_publish import FakeHTTP, FakeResp

NOW = datetime(2026, 9, 20, 12, 0, tzinfo=timezone.utc)
NEVER_SLEEP = lambda *_: None


def _publisher(http, **kw):
    pub = publish.InstagramPublisher(IGConfig(user_id="123", access_token="LIVE"), http, **kw)
    pub.arm()          # cli.publish_attempt does this for real; see test_refuses_to_publish_unarmed
    return pub


def _uguu(url="https://h.uguu.se/a.jpg"):
    return FakeResp({"success": True, "files": [{"url": url}]})


def test_carousel_creates_item_containers_then_a_parent_then_publishes():
    created = []

    def handler(method, url, params):
        if "uguu.se" in url:
            return _uguu()
        if url.endswith("/123/media"):
            created.append(params)
            return FakeResp({"id": f"C{len(created)}"})
        if method == "GET" and url.rsplit("/", 1)[-1].startswith("C"):
            return FakeResp({"status_code": "FINISHED"})
        if url.endswith("/media_publish"):
            assert params["creation_id"] == "C3"
            return FakeResp({"id": "MEDIA9"})
        if url.endswith("/MEDIA9"):
            return FakeResp({"permalink": "https://instagram.com/p/MEDIA9"})
        raise AssertionError(f"unexpected {method} {url}")

    rec = _publisher(FakeHTTP(handler)).publish_carousel(
        [b"one", b"two"], "roll up", sleep=NEVER_SLEEP)

    items, parent = created[:2], created[2]
    assert all(i["is_carousel_item"] == "true" for i in items)
    assert all("children" not in i for i in items)
    assert parent["media_type"] == "CAROUSEL"
    assert parent["children"] == "C1,C2"
    assert parent["caption"] == "roll up"
    assert "is_carousel_item" not in parent
    assert rec["media_id"] == "MEDIA9" and rec["carousel"] is True


def test_a_rejected_item_retries_that_item_only():
    """The seam that matters: item seven failing must not rebuild items one to six."""
    uploads = []

    def handler(method, url, params):
        if "uguu.se" in url:
            uploads.append("uguu")
            return _uguu("https://h.uguu.se/bad.jpg")
        if "tmpfiles.org" in url:
            uploads.append("tmpfiles")
            return FakeResp({"data": {"url": "https://tmpfiles.org/z/ok.jpg"}})
        if url.endswith("/123/media"):
            # Meta refuses uguu only for the SECOND item.
            if "uguu" in params.get("image_url", "") and uploads.count("uguu") == 2:
                return FakeResp({"error": {"message": "media could not be fetched"}}, status=400)
            return FakeResp({"id": f"C{len([u for u in uploads])}"})
        if method == "GET" and url.rsplit("/", 1)[-1].startswith("C"):
            return FakeResp({"status_code": "FINISHED"})
        if url.endswith("/media_publish"):
            return FakeResp({"id": "M"})
        return FakeResp({"permalink": "p"})

    http = FakeHTTP(handler)
    _publisher(http).publish_carousel([b"a", b"b"], "cap", sleep=NEVER_SLEEP)

    # Item 1 uploaded once. Item 2 tried uguu, was rejected, fell through to tmpfiles.
    assert uploads == ["uguu", "uguu", "tmpfiles"]


def test_carousel_fails_loudly_when_an_item_exhausts_every_host():
    def handler(method, url, params):
        if url.endswith("/123/media"):
            return FakeResp({"error": {"message": "nope"}}, status=500)
        if "uguu.se" in url:
            return _uguu()
        if "tmpfiles.org" in url:
            return FakeResp({"data": {"url": "https://tmpfiles.org/z/a.jpg"}})
        if "catbox" in url:
            return FakeResp(text="https://files.catbox.moe/a.jpg")
        return FakeResp(text="")

    with pytest.raises(RuntimeError, match="could not publish via any host"):
        _publisher(FakeHTTP(handler)).publish_carousel([b"a"], "cap", sleep=NEVER_SLEEP)


def test_staged_containers_skip_all_uploading():
    calls = []

    def handler(method, url, params):
        calls.append(url)
        if url.endswith("/123/media"):
            return FakeResp({"id": "PARENT"})
        if method == "GET" and url.endswith("PARENT"):
            return FakeResp({"status_code": "FINISHED"})
        if url.endswith("/media_publish"):
            assert params["creation_id"] == "PARENT"
            return FakeResp({"id": "M7"})
        return FakeResp({"permalink": "https://instagram.com/p/M7"})

    staged = [{"container_id": "C1", "image_url": "u1", "host": "uguu"},
              {"container_id": "C2", "image_url": "u2", "host": "uguu"}]
    rec = _publisher(FakeHTTP(handler)).publish_carousel(
        [], "cap", staged=staged, sleep=NEVER_SLEEP)

    assert rec["media_id"] == "M7"
    assert not any("uguu.se" in c or "tmpfiles" in c for c in calls)   # nothing re-uploaded


def test_staged_still_usable_asks_meta_and_believes_the_answer():
    statuses = {"C1": "FINISHED", "C2": "EXPIRED"}
    http = FakeHTTP(lambda m, url, p: FakeResp({"status_code": statuses[url.rsplit("/", 1)[-1]]}))
    pub = _publisher(http)
    assert pub.staged_still_usable([{"container_id": "C1"}]) is True
    assert pub.staged_still_usable([{"container_id": "C1"}, {"container_id": "C2"}]) is False


def test_staged_still_usable_is_false_when_the_status_call_fails():
    http = FakeHTTP(lambda *a: FakeResp(text="boom", status=500))
    assert _publisher(http).staged_still_usable([{"container_id": "C1"}]) is False


# --- the stage on disk -------------------------------------------------------

class _Sink:
    """Collects what a stage operation displaces, so a test can see it."""

    def __init__(self):
        self.taken = []

    def adopt(self, items):
        self.taken += [i["delete"] for i in items or [] if i.get("delete")]

    def disown(self, items):
        self.taken = [h for h in self.taken
                      if h not in [i.get("delete") for i in items or []]]


_SINK = _Sink()


def _stage(tmp_path):
    return ContainerStage(tmp_path)


ITEMS = [{"container_id": "C1", "image_url": "u", "host": "uguu", "file": "A.JPG"}]


def test_stage_roundtrips(tmp_path):
    s = _stage(tmp_path)
    s.save("A.JPG", ["A.JPG"], ITEMS, _SINK, now=NOW)
    assert s.load("A.JPG", ["A.JPG"], _SINK, now=NOW) == ITEMS


def test_stage_is_refused_once_it_is_too_old_to_trust(tmp_path):
    s = _stage(tmp_path)
    s.save("A.JPG", ["A.JPG"], ITEMS, _SINK, now=NOW)
    fresh = NOW + timedelta(hours=publish.STAGE_SAFE_TTL_HOURS - 1)
    stale = NOW + timedelta(hours=publish.STAGE_SAFE_TTL_HOURS)
    assert s.load("A.JPG", ["A.JPG"], _SINK, now=fresh) == ITEMS
    assert s.load("A.JPG", ["A.JPG"], _SINK, now=stale) is None


def test_stage_safety_margin_sits_inside_metas_expiry():
    assert publish.STAGE_SAFE_TTL_HOURS < publish.CONTAINER_TTL_HOURS


def test_stage_is_refused_when_the_post_changed(tmp_path):
    s = _stage(tmp_path)
    s.save("A.JPG", ["A.JPG", "B.JPG"], ITEMS, _SINK, now=NOW)
    assert s.load("A.JPG", ["A.JPG", "C.JPG"], _SINK, now=NOW) is None


def test_stage_clear_and_missing_reads_are_quiet(tmp_path):
    s = _stage(tmp_path)
    assert s.load("NOPE.JPG", ["NOPE.JPG"], _SINK, now=NOW) is None
    s.save("A.JPG", ["A.JPG"], ITEMS, _SINK, now=NOW)
    s.clear("A.JPG", _SINK)
    assert s.load("A.JPG", ["A.JPG"], _SINK, now=NOW) is None


def test_stage_survives_a_corrupt_file(tmp_path):
    s = _stage(tmp_path)
    s.path.parent.mkdir(parents=True, exist_ok=True)
    s.path.write_text("{not json")
    assert s.load("A.JPG", ["A.JPG"], _SINK, now=NOW) is None


# --- the one line the whole blocker fix rests on ---------------------------
# Every other test that touches publish_attempted goes through a fake that sets
# the flag itself, so it pins the fake's ordering rather than the publisher's.
# These drive the real InstagramPublisher. Written by the reviewer, who found the
# gap by mutation-testing the guard instead of reading it.

class _TimeoutOnPublishHTTP:
    """media_publish times out mid-POST: Meta may have the post, we have no answer."""

    def __init__(self):
        self.posts = []

    def post(self, url, params=None, **kw):
        self.posts.append(url)
        if url.endswith("/media_publish"):
            raise TimeoutError("read timed out")
        return FakeResp({"id": "c1"})

    def get(self, url, params=None, **kw):
        return FakeResp({"status_code": "FINISHED"})


def test_publish_attempted_is_set_before_the_request_not_after():
    pub = _publisher(_TimeoutOnPublishHTTP())
    with pytest.raises(TimeoutError):
        pub.publish_carousel([], "c", staged=[{"container_id": "c1", "image_url": "u",
                                               "host": "h"}])
    assert pub.publish_attempted, (
        "the flag must be set BEFORE media_publish is sent: a timeout mid-POST is "
        "exactly the case where Instagram has the post and we do not have the answer"
    )


def test_publish_attempted_is_false_before_anything_is_sent():
    """The other half — the flag must not be sticky, or every failure looks live
    and the drip retires posts that never went out."""
    pub = _publisher(FakeHTTP(lambda *a: FakeResp({"error": {"message": "nope"}}, status=500)))
    with pytest.raises(RuntimeError):
        pub.publish_carousel([b"img"], "c", sleep=NEVER_SLEEP)
    assert pub.publish_attempted is False


def test_a_spent_container_is_never_trusted():
    """PUBLISHED means the container's media object has already gone out. Accepting
    it would let a stage be reused after its post was live."""
    assert "PUBLISHED" not in publish.USABLE_STATUS
    http = FakeHTTP(lambda m, url, p: FakeResp({"status_code": "PUBLISHED"}))
    assert _publisher(http).staged_still_usable([{"container_id": "C1"}]) is False


def test_publish_attempted_is_a_latch_not_a_per_call_flag():
    """Post one goes live, then a second call on the same publisher fails before
    media_publish. If the flag reset per call it would now read False, the failure
    would be classified as a plain error, and the post already on the account
    would be invisible to the caller."""
    calls = {"n": 0}

    def handler(method, url, params):
        if "uguu.se" in url:
            return _uguu()
        if url.endswith("/123/media"):
            calls["n"] += 1
            if calls["n"] > 2:                      # the second attempt's container
                return FakeResp({"error": {"message": "nope"}}, status=500)
            return FakeResp({"id": f"C{calls['n']}"})
        if method == "GET":
            return FakeResp({"status_code": "FINISHED"})
        if url.endswith("/media_publish"):
            return FakeResp({"id": "M1"})
        return FakeResp({"permalink": "p"})

    pub = _publisher(FakeHTTP(handler))
    pub.publish_carousel([b"a"], "first", sleep=NEVER_SLEEP)
    assert pub.publish_attempted is True

    with pytest.raises(RuntimeError):
        pub.publish_carousel([b"b"], "second", sleep=NEVER_SLEEP)
    assert pub.publish_attempted is True, (
        "the flag must latch: a later failure cannot un-say that a post went out"
    )


def test_the_latch_holds_across_calls_on_the_single_post_path():
    """The same property as the carousel test above, on publish().

    This is the path the `oneshot post` double-post lived on, and nothing
    behavioural covered its latch — a reset here was caught only by a string
    match, which one deleted space defeats."""
    calls = {"n": 0}

    def handler(method, url, params):
        if "uguu.se" in url:
            return _uguu()
        if url.endswith("/123/media"):
            calls["n"] += 1
            if calls["n"] > 1:                      # everything after the first post fails
                return FakeResp({"error": {"message": "nope"}}, status=500)
            return FakeResp({"id": "C1"})
        if method == "GET":
            return FakeResp({"status_code": "FINISHED"})
        if url.endswith("/media_publish"):
            return FakeResp({"id": "M1"})
        return FakeResp({"permalink": "p"})

    pub = _publisher(FakeHTTP(handler))
    pub.publish(b"a", "first", sleep=NEVER_SLEEP)
    assert pub.publish_attempted is True

    with pytest.raises(RuntimeError):
        pub.publish(b"b", "second", sleep=NEVER_SLEEP)
    assert pub.publish_attempted is True, (
        "the flag must latch: a later failure cannot un-say that a post went out"
    )


def test_only_the_boundary_and_the_publish_call_touch_the_latch():
    """Structural, not textual.

    This started as a count of the literal string "publish_attempted = False",
    which is a lint rather than an assertion about behaviour: it cannot see the
    same assignment without spaces, through setattr, or in a tuple unpack. It now
    walks the class and allows the attribute to be assigned in exactly two places
    — __init__, which initialises it, and _publish_container, which sets it True
    before the request. Any other place touching it at all is a violation
    whatever the spelling or the value.

    THIS CHECK IS DELIBERATELY PERMISSIVE ABOUT *WHERE*, AND IT IS ONLY SAFE TO BE
    BECAUSE *WHAT VALUE* IS COVERED BEHAVIOURALLY, by
    test_the_latch_survives_a_second_failure and
    test_publish_sets_the_latch_before_the_request above. Allowing __init__ and
    _publish_container says nothing about the values they assign; if those two
    behavioural tests were weakened or deleted, this one would keep passing while
    the latch stopped latching. The pair is the check. Neither half is.
    (The same note lives beside the boundary walker in tests/test_carousel_drip.py.)"""
    import ast
    import inspect

    touched = sorted(set(_assignments_of(publish.InstagramPublisher, "publish_attempted")))
    assert touched == ["__init__", "_publish_container"], (
        f"the latch is assigned in {touched}; only __init__ may initialise it "
        "and only _publish_container may set it"
    )


def _assignments_of(obj, attribute):
    """Every scope that assigns `attribute`, by name, with the class body itself
    reported as "<class body>" rather than going unseen.

    Two ways to be blind here, both of which this walker had:

    `ast.walk` filtered to ast.FunctionDef misses `async def` entirely —
    issubclass(ast.AsyncFunctionDef, ast.FunctionDef) is False — so an async
    method could assign the latch and this check would stay green.

    And walking only function bodies misses `publish_attempted = False` written
    in the class body as a class attribute, which is an ordinary thing for
    someone to write and reads as harmless.

    Neither is reachable today: there are no async methods, and a class
    attribute would be shadowed by __init__ anyway. That is exactly why it is
    worth fixing now and saying so here — a guard that is correct by accident
    stops guarding the moment the accident does, and the person who writes the
    first `async def` inherits a check that silently stopped checking."""
    import ast
    import inspect

    found = []

    def targets_of(node):
        if isinstance(node, ast.Assign):
            return node.targets
        if isinstance(node, (ast.AnnAssign, ast.AugAssign)):
            return [node.target]
        return []

    def visit(node, scope):
        for child in ast.iter_child_nodes(node):
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                visit(child, child.name)
                continue
            for target in targets_of(child):
                parts = target.elts if isinstance(target, (ast.Tuple, ast.List)) else [target]
                for part in parts:
                    # .attr for self.x = ...; .id for a bare class attribute.
                    if attribute in (getattr(part, "attr", None), getattr(part, "id", None)):
                        found.append(scope)
            if isinstance(child, ast.Call) and getattr(child.func, "id", None) == "setattr":
                if any(isinstance(a, ast.Constant) and a.value == attribute
                       for a in child.args[1:2]):
                    found.append(scope)
            visit(child, scope)

    visit(ast.parse(inspect.getsource(obj)), "<class body>")
    return found
