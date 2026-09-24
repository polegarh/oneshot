from __future__ import annotations

import base64
import json
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from ..config import TOKEN_FILE
from ..models import IGConfig, Token

GRAPH = "https://graph.instagram.com"
API_VERSION = "v21.0"
REFRESH_AFTER_DAYS = 30

# Meta expires a media container 24h after it is created. We treat a staged
# container as stale well before that, so a post that fires late in the window
# still has room to rebuild rather than discovering the expiry at publish time.
CONTAINER_TTL_HOURS = 24
STAGE_SAFE_TTL_HOURS = 20
# Only FINISHED. PUBLISHED means the container's media object has already gone
# out, so reusing it is reusing something spent — not a status to trust a stage on.
USABLE_STATUS = ("FINISHED",)

_USER_AGENT = "oneshot/0.1 (personal photo poster)"   # some hosts 403 the default UA

CONNECT_TIMEOUT = 10
READ_TIMEOUT = 60

# Deleting an upload is housekeeping that runs after the post is already decided,
# so it gets a short leash of its own: a slow host must not eat into the drip
# window it is running at the end of.
DELETE_TIMEOUT = (5, 10)

# What each host does with an image once we stop needing it, verified from the
# hosts' own documentation on 2026-09-23 rather than assumed:
#
#   uguu      3 hours, automatic. No delete API and none needed.
#   tmpfiles  ~1 hour, automatic. Documented by the service, not re-verified here.
#   imgbb     1 hour, because _imgbb already sends expiration=3600.
#   catbox    anonymous uploads are kept until two years of NO ACCESS, and cannot
#             be deleted without the userhash of an account. Set CATBOX_USERHASH
#             and the upload is owned and deletable; leave it unset and the image
#             stays on a public host indefinitely with no way to recall it.
#   0x0.st    minimum 30 days by default. We now send expires and keep the
#             X-Token, so it is bounded and deletable.
#
# The shape worth noticing: the two hosts with no automatic expiry are the last
# two in the chain, so the longest exposure happens on exactly the days the
# short-lived hosts failed.
UPLOAD_EXPIRY_HOURS = CONTAINER_TTL_HOURS


def build_session(timeout: tuple[float, float] = (CONNECT_TIMEOUT, READ_TIMEOUT)):
    """requests applies no default timeout, so a stalled socket blocks forever —
    and launchd will not start the next run while this one lives, which silently
    costs every following night. Every request gets a ceiling."""
    import requests

    class _TimeoutSession(requests.Session):
        def request(self, *args, **kwargs):
            kwargs.setdefault("timeout", timeout)
            return super().request(*args, **kwargs)

    return _TimeoutSession()


class PublishAttempted(RuntimeError):
    """A failure at or after the media_publish call, so the post may already be
    live. Never retry on this — the retry is what turns one post into two."""


def _ok(r, label: str):
    """Raise on error, surfacing Meta's reason but not the token-bearing URL."""
    if r.status_code < 400:
        return r
    try:
        detail = r.json().get("error", r.json())
    except Exception:
        detail = (r.text or "")[:500]
    raise RuntimeError(f"Instagram {label} failed [{r.status_code}]: {detail}")


class TokenStore:
    """The third credential source, and the one that outranked the other two.

    `path=None` is a store with no disk at all: the bootstrap is used as given and
    nothing is read from or written to ~/.oneshot. Both halves are load-bearing.
    Reading it meant a scratch run got the LIVE token however its .env was scoped;
    writing it meant the same run saved its placeholder OVER the real one, because
    load() persists its bootstrap when the file is absent.
    """

    def __init__(self, path: Path | None):
        # NO DEFAULT. `or DEFAULT_ENV` came out of cli.py for this reason: a safe
        # call site does not fix an unsafe default, because the next call site will
        # not know there was one. Every caller now says which store it means, and
        # None is how a run says "no shared store" out loud.
        self.path = path

    def load(self, bootstrap: str, now: datetime | None = None) -> Token:
        now = now or datetime.now(timezone.utc)
        if self.path is None:
            return Token(bootstrap, now)
        if self.path.exists():
            d = json.loads(self.path.read_text())
            return Token(d["access_token"], datetime.fromisoformat(d["obtained_at"]))
        tok = Token(bootstrap, now)
        self.save(tok)
        return tok

    def save(self, tok: Token) -> None:
        if self.path is None:
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps({
            "access_token": tok.access_token,
            "obtained_at": tok.obtained_at.isoformat(),
        }))
        self.path.chmod(0o600)      # a long-lived Instagram token; same reasoning as ContainerStage

    def refresh_if_stale(self, tok: Token, http, now: datetime | None = None) -> Token:
        now = now or datetime.now(timezone.utc)
        if tok.age_days(now) < REFRESH_AFTER_DAYS:
            return tok
        r = http.get(f"{GRAPH}/refresh_access_token", params={
            "grant_type": "ig_refresh_token",
            "access_token": tok.access_token,
        })
        _ok(r, "token refresh")
        fresh = Token(r.json()["access_token"], now)
        self.save(fresh)
        return fresh


class DeleteHandle(dict):
    """What it takes to delete one upload, with the secret kept OUT of the dict.

    The scrub this replaces guarded one consumer: the record appended to
    posted.jsonl. Four sibling paths leaked the same value anyway — the
    single-image publish() record, preflight printing an item, the all-hosts-
    failed error naming self.uploads, and delete_upload printing what it was
    given. Guarding each of those would have left the fifth.

    So the guard is on the value. Two mechanisms, because there are two ways out:

    TEXT. __repr__ and __str__ redact, which covers print, f-strings, tracebacks,
    %-formatting and any repr of a container holding one — a dict or list repr
    calls repr() on its values. This matters more than it looks: BOTH launchd
    plists point StandardOutPath and StandardErrorPath at .drip.log, appended
    forever and never rotated, so stdout in this system is not transient. It is a
    second plaintext log.

    JSON. The secret is not a dict item, so json.dumps of a handle that escapes
    into a record emits its host and URL and nothing else. It is stored by
    revealing it explicitly, which ContainerStage.save is the only caller to do.
    Deliberately NOT done by making json refuse a handle: the only JSON write on
    the publish path is the posted-log line that prevents a double post, and an
    exception there would trade a leak for the bug #2 exists to stop."""

    REDACTED = "\u2026redacted\u2026"
    # Every name a secret has ever been stored under here. The pre-DeleteHandle
    # build wrote the 0x0.st token as "token" and the catbox userhash as
    # "userhash", so a stage left by that build reads back with the secret as an
    # ordinary visible field.
    SECRET_KEYS = ("secret", "token", "userhash")

    def __init__(self, host: str, secret: str | None = None, **fields):
        # Absorbed, not filtered out by the caller, and absorbed HERE rather than
        # in restore(). restore() excluding a list of names is an assertion about
        # what callers pass; doing it in the constructor means no DeleteHandle can
        # exist with a secret among its visible fields, whoever built it and
        # whenever the row was written. A host adapter added later that passes its
        # token as a field is covered without anyone remembering this.
        for key in self.SECRET_KEYS:
            if key in fields:
                found = fields.pop(key)
                secret = found if secret is None else secret
        super().__init__(host=host, **fields)
        self._secret = secret

    @property
    def secret(self) -> str | None:
        return self._secret

    def reveal(self) -> dict:
        """The persistable form, secret included. ContainerStage.save is the one
        caller: everything else works from the handle itself."""
        return dict(self, secret=self._secret)

    @classmethod
    def restore(cls, stored: dict | None) -> "DeleteHandle | None":
        """Rebuild a handle read back off the stage, whatever wrote it.

        A row from the previous build carries its secret as "token" or
        "userhash". The constructor absorbs those, so such a row comes back as a
        handle that redacts and that can actually delete — rather than one whose
        repr prints "secret=…redacted…" beside the live token it is still
        carrying in plain sight, and whose delete posts token=None, fails, and
        reports success."""
        if not stored:
            return None
        rest = {k: v for k, v in stored.items() if k != "host"}
        return cls(stored.get("host"), **rest)

    def __repr__(self) -> str:
        shown = ", ".join(f"{k}={v!r}" for k, v in self.items())
        return f"DeleteHandle({shown}, secret={self.REDACTED})"

    __str__ = __repr__


@dataclass(frozen=True)
class Upload:
    """A public image URL, and the handle that takes it down again if the host
    offers one.

    `delete` is None for a host that expires its own files — there is nothing to
    revoke and nothing to store. Where it is set it holds a SECRET (0x0.st's
    management token, catbox's account userhash), so it never travels into the
    posted log; see `_public_item`."""

    url: str
    host: str
    delete: "DeleteHandle | None" = None

    def __post_init__(self):
        # A host adapter returning a plain dict would sail through adopt() and
        # release(), then fail inside delete_upload on the missing .secret, be
        # swallowed, and report "nothing to delete". Caught where it is written.
        if self.delete is not None and not isinstance(self.delete, DeleteHandle):
            raise TypeError(f"{self.host}: a delete handle must be a DeleteHandle")


def _uguu(data: bytes, http, filename: str) -> Upload | None:
    r = http.post(
        "https://uguu.se/upload",
        files={"files[]": (filename, data, "image/jpeg")},
        headers={"User-Agent": _USER_AGENT},
        timeout=60,
    )
    r.raise_for_status()
    files = r.json().get("files") or []
    url = files[0]["url"] if files and files[0].get("url") else None
    return Upload(url, "uguu") if url else None            # expires in 3h by itself


def _tmpfiles(data: bytes, http, filename: str) -> Upload | None:
    r = http.post(
        "https://tmpfiles.org/api/v1/upload",
        files={"file": (filename, data, "image/jpeg")},
        headers={"User-Agent": _USER_AGENT},
        timeout=60,
    )
    r.raise_for_status()
    url = (r.json().get("data") or {}).get("url")
    if not url:
        return None
    return Upload(url.replace("tmpfiles.org/", "tmpfiles.org/dl/", 1), "tmpfiles")   # Meta needs the direct-download form


def _catbox(data: bytes, http, filename: str, userhash: str | None = None) -> Upload | None:
    """Anonymous by default, and an anonymous catbox upload CANNOT be deleted —
    the API's deletefiles takes a userhash and there is no per-file token. With
    CATBOX_USERHASH set the upload is owned by that account and can be recalled."""
    fields = {"reqtype": "fileupload"}
    if userhash:
        fields["userhash"] = userhash
    r = http.post(
        "https://catbox.moe/user/api.php",
        data=fields,
        files={"fileToUpload": (filename, data, "image/jpeg")},
        headers={"User-Agent": _USER_AGENT},
        timeout=60,
    )
    r.raise_for_status()
    url = r.text.strip()
    if not url.startswith("http"):
        return None
    handle = (DeleteHandle("catbox", userhash, file=url.rsplit("/", 1)[-1])
              if userhash else None)
    return Upload(url, "catbox", handle)


def _zero_x_zero(data: bytes, http, filename: str) -> Upload | None:
    """0x0.st keeps a file for 30 days minimum unless asked otherwise, so we ask:
    `expires` bounds it to the window a container could still be used in, and the
    X-Token the upload returns is what lets us delete it before even that."""
    r = http.post(
        "https://0x0.st",
        data={"expires": str(UPLOAD_EXPIRY_HOURS)},
        files={"file": (filename, data, "image/jpeg")},
        headers={"User-Agent": _USER_AGENT},
        timeout=60,
    )
    r.raise_for_status()
    url = r.text.strip()
    if not url.startswith("http"):
        return None
    token = (getattr(r, "headers", None) or {}).get("X-Token")
    handle = DeleteHandle("0x0.st", token, url=url) if token else None
    return Upload(url, "0x0.st", handle)


def _imgbb(data: bytes, http, filename: str, key: str) -> Upload | None:
    r = http.post(
        "https://api.imgbb.com/1/upload",
        params={"key": key, "expiration": 3600},
        data={"image": base64.b64encode(data).decode(), "name": Path(filename).stem},
        headers={"User-Agent": _USER_AGENT},
        timeout=60,
    )
    r.raise_for_status()
    body = r.json()
    if not body.get("success"):
        return None
    return Upload(body["data"]["url"], "imgbb")            # already expires in 1h


def _delete_zero_x_zero(handle: DeleteHandle, http) -> None:
    r = http.post(handle["url"], data={"token": handle.secret, "delete": ""},
                  headers={"User-Agent": _USER_AGENT}, timeout=DELETE_TIMEOUT)
    r.raise_for_status()


def _delete_catbox(handle: DeleteHandle, http) -> None:
    r = http.post("https://catbox.moe/user/api.php",
                  data={"reqtype": "deletefiles", "userhash": handle.secret,
                        "files": handle["file"]},
                  headers={"User-Agent": _USER_AGENT}, timeout=DELETE_TIMEOUT)
    r.raise_for_status()


DELETERS = {"0x0.st": _delete_zero_x_zero, "catbox": _delete_catbox}


def _public_item(item: dict) -> dict:
    """An item container as the posted log may keep it: everything but the
    secret. The record a post returns is appended to posted.jsonl verbatim, and
    a delete handle carries a 0x0.st management token or a catbox account
    userhash — credentials that must not be written into a log for every post."""
    return {k: v for k, v in (item or {}).items() if k != "delete"}


def delete_upload(handle: dict, http) -> bool | None:
    """Take one uploaded image back down.

    Three outcomes, not two. True: the host says it is gone. False: we asked and
    it did not work, which is the only case where an image is still up and nobody
    knows. None: this host has no delete API and does not need one — uguu,
    tmpfiles and imgbb expire within hours by themselves. Collapsing None into
    False would warn about the hosts that are already fine.

    Never raises. This runs after the outcome of a post has already been decided,
    and an exception escaping here would either replace that outcome with a
    housekeeping error or, worse, turn a successful post into a retry."""
    try:
        deleter = DELETERS.get((handle or {}).get("host"))
        if not deleter:
            return None
        deleter(handle, http)
        return True
    except Exception:
        # Exception, not BaseException. The watchdog raises TimeoutError, and
        # TimeoutError -> OSError -> Exception, so this already swallows it —
        # which is the point, since this runs in a `finally` after the outcome is
        # decided and must not replace it. BaseException would have added only
        # GeneratorExit, KeyboardInterrupt and SystemExit: exactly the three that
        # should propagate. It made Ctrl-C need one press per pending handle.
        return False


def host_chain(imgbb_key: str | None = None,
               catbox_userhash: str | None = None) -> list[tuple[str, "callable"]]:
    """Public image hosts, ordered most Meta-reliable first (empirical)."""
    hosts: list[tuple[str, callable]] = [("uguu", _uguu), ("tmpfiles", _tmpfiles)]
    if imgbb_key:
        hosts.append(("imgbb", lambda d, h, f: _imgbb(d, h, f, imgbb_key)))
    hosts += [("catbox", lambda d, h, f: _catbox(d, h, f, catbox_userhash)),
              ("0x0.st", _zero_x_zero)]
    return hosts


def upload_public(data: bytes, http, filename: str = "oneshot.jpg",
                  imgbb_key: str | None = None) -> str:
    """First host that uploads. Success here doesn't guarantee Meta can fetch it,
    so InstagramPublisher re-tries hosts on Meta's actual acceptance.

    Returns the URL alone and drops the delete handle, so nothing that uses this
    can take its upload back down. InstagramPublisher goes through _container_for
    instead, which keeps the handle."""
    errors = []
    for name, fn in host_chain(imgbb_key):
        try:
            up = fn(data, http, filename)
            if up:
                return up.url
            errors.append(f"{name}: empty response")
        except Exception as e:
            errors.append(f"{name}: {e}")
    raise RuntimeError("all image hosts failed — " + "; ".join(errors))


class InstagramPublisher:
    def __init__(self, cfg: IGConfig, http, imgbb_key: str | None = None,
                 catbox_userhash: str | None = None):
        self.cfg = cfg
        self.http = http
        self.imgbb_key = imgbb_key
        self.catbox_userhash = catbox_userhash
        # Delete handles for images this publisher has put on a public host and
        # still owes a takedown for. The boundary empties it; see release().
        self.uploads: list[dict] = []
        # Refuses to publish until publish_attempt arms it. The AST tests prove
        # that nothing inside this repo can obtain a publisher outside the
        # boundary; this closes the case they cannot see — a publisher built by
        # code that does not live here, where no amount of static checking of
        # `cli` would notice. It is a deliberate act to call arm(), which is the
        # point: the accident is what this stops, not the determined author.
        self._armed = False
        # A latch, not a per-call flag: it goes False -> True and stays True for
        # the life of one publishing attempt. Resetting it per call would mean a
        # second call on the same publisher could clear the record that the FIRST
        # one already put a post on the account. Only publish_attempt resets it.
        #
        # IN MEMORY, AND ONLY IN MEMORY. This protects within one process. It is
        # not a crash-safe record that a post went out: kill -9 between the
        # media_publish call returning and cli.record_uncertain writing its log
        # line leaves nothing on disk saying the attempt happened, and the next
        # run offers the same photo again. The posted log is the durable half,
        # which is why record_uncertain writes it before doing anything else.
        # Closing the rest would mean writing an intent record BEFORE the publish
        # call and reconciling it on the next run — a bigger change than this
        # account needs, but the reason it is not done should be a choice on
        # record rather than an oversight.
        self.publish_attempted = False

    def arm(self) -> None:
        """Permit this publisher to publish. Only cli.publish_attempt calls it,
        because only it also classifies the outcome afterwards."""
        self._armed = True

    def _require_armed(self) -> None:
        if not self._armed:
            raise RuntimeError(
                "this publisher was never armed: publishing outside "
                "cli.publish_attempt would leave the outcome unclassified, so a "
                "failure could not tell 'never posted' from 'may already be live'"
            )

    def adopt(self, items: list[dict] | None) -> None:
        """Take responsibility for deleting uploads someone else made.

        Item containers built by `oneshot preflight` are handed over on disk
        hours later, and a stage that gets discarded still has live uploads
        behind it. Either way the images become this attempt's to clean up."""
        for item in items or []:
            handle = (item or {}).get("delete")
            if handle and handle not in self.uploads:
                self.uploads.append(handle)

    def disown(self, items: list[dict] | None) -> None:
        """Hand the cleanup for these uploads to whoever stored them.

        The mirror of adopt(), and the exact moment a preflight stops being
        responsible: once the stage is on disk, deleting the images here would
        break the post this run exists to make possible."""
        for item in items or []:
            handle = (item or {}).get("delete")
            if handle in self.uploads:
                self.uploads.remove(handle)

    def release(self) -> tuple[int, int]:
        """Delete every public upload this attempt is still holding.

        Called once, by the boundary, after the outcome is decided — never in the
        middle of publishing, where a host that hangs would spend the budget the
        post needs. Best effort by design: an image left behind is a privacy
        problem, an exception here would be a correctness one."""
        pending, self.uploads = self.uploads, []
        # Failures are counted and returned, not swallowed into the success
        # number. A host refusing every delete produced 0, and 0 was also what
        # "there was nothing to delete" produced — so the one case where an image
        # is still up and nobody knows looked exactly like the quiet good one.
        done = [delete_upload(h, self.http) for h in pending]
        return sum(1 for d in done if d is True), sum(1 for d in done if d is False)

    def publish(self, image: bytes, caption: str, sleep=time.sleep) -> dict:
        """A single-image post. Unchanged behaviour: the first host Meta actually
        accepts wins, and a host whose URL Meta cannot fetch falls through."""
        self._require_armed()
        item = self._container_for(image, caption=caption, sleep=sleep)
        media_id = self._publish_container(item["container_id"])
        return {
            "media_id": media_id,
            "permalink": self._permalink(media_id),
            "image_url": item["image_url"],
            "host": item["host"],
        }

    def publish_carousel(self, images: list[bytes], caption: str,
                         staged: list[dict] | None = None, sleep=time.sleep) -> dict:
        """A carousel post. Item containers are created first (or reused from a
        preflight run), then one parent container lists them, then the parent is
        published through the same call a single post uses."""
        self._require_armed()
        if not images and not staged:
            raise ValueError("a carousel needs at least one image")
        self.adopt(staged)          # staged uploads are this attempt's to clean up
        items = staged if staged else [
            self._container_for(img, is_carousel_item=True, sleep=sleep) for img in images
        ]
        parent = self._create_container(
            media_type="CAROUSEL",
            children=",".join(i["container_id"] for i in items),
            caption=caption,
        )
        self._wait_finished(parent, sleep=sleep)
        media_id = self._publish_container(parent)
        return {
            "media_id": media_id,
            "permalink": self._permalink(media_id),
            "image_url": items[0]["image_url"],
            "host": items[0]["host"],
            "items": [_public_item(i) for i in items],
            "carousel": True,
        }

    def _container_for(self, image: bytes, caption: str | None = None,
                       is_carousel_item: bool = False, filename: str = "oneshot.jpg",
                       sleep=time.sleep) -> dict:
        """Walk the host chain for ONE image and return its finished container.

        This is the seam that keeps a carousel honest: a rejection on item seven
        retries item seven, not the six containers already standing."""
        errors: list[str] = []
        for name, upload in host_chain(self.imgbb_key, self.catbox_userhash):
            try:
                up = upload(image, self.http, filename)
                if not up:
                    errors.append(f"{name}: empty upload")
                    continue
                # Registered before the container call, not after: a host that
                # uploaded and then failed Meta's fetch still left an image on
                # the internet, and that is exactly the copy nobody remembers.
                if up.delete:
                    self.uploads.append(up.delete)
                container = self._create_container(
                    image_url=up.url, caption=caption, is_carousel_item=is_carousel_item)
                self._wait_finished(container, sleep=sleep)
            except Exception as e:
                errors.append(f"{name}: {str(e)[:140]}")
                continue
            return {"container_id": container, "image_url": up.url, "host": name,
                    "delete": up.delete}
        raise RuntimeError("could not publish via any host — " + "; ".join(errors))

    def prepare_items(self, images: list[bytes], filenames: list[str] | None = None,
                      sleep=time.sleep) -> list[dict]:
        """Finished item containers for a carousel, without publishing anything.
        This is the whole of what `oneshot preflight` does over the wire."""
        names = filenames or [f"oneshot-{n}.jpg" for n in range(len(images))]
        # These uploads outlive this process, so this run must NOT delete them —
        # but it holds them until the stage is safely on disk. Until the caller
        # calls disown(), a preflight that dies after building four containers
        # still takes those four images down on the way out.
        return [dict(self._container_for(img, is_carousel_item=True, filename=name,
                                         sleep=sleep),
                     file=name)
                for name, img in zip(names, images)]

    def container_status(self, container_id: str) -> str | None:
        """Meta's own word on whether a container is still usable. EXPIRED is the
        answer a staged container gives once it has aged out."""
        try:
            r = self.http.get(f"{GRAPH}/{API_VERSION}/{container_id}", params={
                "fields": "status_code",
                "access_token": self.cfg.access_token,
            })
            r.raise_for_status()
            return r.json().get("status_code")
        except Exception:
            return None

    def staged_still_usable(self, items: list[dict]) -> bool:
        """Ask Meta before trusting a preflight's containers. An age check alone
        guesses; this knows."""
        return bool(items) and all(
            self.container_status(i.get("container_id")) in USABLE_STATUS for i in items)

    def _create_container(self, image_url: str | None = None, caption: str | None = None,
                          is_carousel_item: bool = False, media_type: str | None = None,
                          children: str | None = None) -> str:
        params: dict[str, str] = {"access_token": self.cfg.access_token}
        if image_url:
            params["image_url"] = image_url
        if caption is not None:
            params["caption"] = caption
        if is_carousel_item:
            params["is_carousel_item"] = "true"
        if media_type:
            params["media_type"] = media_type
        if children:
            params["children"] = children
        r = self.http.post(f"{GRAPH}/{API_VERSION}/{self.cfg.user_id}/media", params=params)
        _ok(r, "create container")
        return r.json()["id"]

    def _wait_finished(self, container_id: str, attempts: int = 20,
                       delay: float = 3.0, sleep=time.sleep) -> None:
        for _ in range(attempts):
            r = self.http.get(f"{GRAPH}/{API_VERSION}/{container_id}", params={
                "fields": "status_code",
                "access_token": self.cfg.access_token,
            })
            _ok(r, "status poll")
            status = r.json().get("status_code")
            if status == "FINISHED":
                return
            if status == "ERROR":
                raise RuntimeError(f"container {container_id} failed processing")
            sleep(delay)
        raise TimeoutError(f"container {container_id} not FINISHED after {attempts} tries")

    def _publish_container(self, container_id: str) -> str:
        """Everything after this flag is set may have reached Instagram. The flag
        is set BEFORE the request, not after: a timeout mid-POST is exactly the
        case where Meta has the post and we do not have the answer."""
        self.publish_attempted = True
        r = self.http.post(f"{GRAPH}/{API_VERSION}/{self.cfg.user_id}/media_publish", params={
            "creation_id": container_id,
            "access_token": self.cfg.access_token,
        })
        _ok(r, "publish")
        return r.json()["id"]

    def _permalink(self, media_id: str) -> str | None:
        try:
            r = self.http.get(f"{GRAPH}/{API_VERSION}/{media_id}", params={
                "fields": "permalink",
                "access_token": self.cfg.access_token,
            })
            r.raise_for_status()
            return r.json().get("permalink")
        except Exception:
            return None


class ContainerStage:
    """Item containers built ahead of the drip window and remembered on disk.

    The point is that post time does no uploading: the expensive part (render,
    host upload, container creation, polling to FINISHED) happens hours earlier,
    so the watchdog that bounds the drip never sees it. The cost is that partial
    state now outlives the run, and Meta expires containers after 24h — so every
    read is checked for staleness before it is trusted."""

    def __init__(self, folder: Path):
        self.path = Path(folder) / "queue" / ".containers.json"

    def _all(self) -> dict:
        if not self.path.exists():
            return {}
        try:
            return json.loads(self.path.read_text())
        except (json.JSONDecodeError, OSError):
            return {}

    def _write(self, data: dict) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps(data, indent=2))
        # This file holds the only copy of the delete secrets, so it is given a
        # mode rather than left to inherit one. The code specified nothing
        # before: measured 0644 under umask 022, 0664 under 002, 0600 under 077 —
        # and a packaged app does not inherit the launching shell's umask at all,
        # so there was no guaranteed mode, which is worse than any one of those.
        self.path.chmod(0o600)

    @staticmethod
    def _stored(items: list[dict]) -> list[dict]:
        """The one place a delete secret is unwrapped for writing."""
        out = []
        for item in items:
            row = dict(item)
            handle = row.get("delete")
            if isinstance(handle, DeleteHandle):
                row["delete"] = handle.reveal()
            elif handle is None:
                row.pop("delete", None)
            out.append(row)
        return out

    @staticmethod
    def _rehydrate(items) -> list[dict]:
        """Stored rows back into working ones. An item that never had a delete
        handle keeps no `delete` key at all, so a single post's stage reads back
        exactly as it did before any of this existed."""
        out = []
        for stored in items or []:
            row = dict(stored)
            handle = DeleteHandle.restore(row.get("delete"))
            if handle is None:
                row.pop("delete", None)
            else:
                row["delete"] = handle
            out.append(row)
        return out

    @staticmethod
    def _displace(data: dict, cover: str, into) -> list[dict]:
        items = ContainerStage._rehydrate((data.get(cover) or {}).get("items"))
        into.adopt(items)
        return items

    def save(self, cover: str, files: list[str], items: list[dict], into,
             now: datetime | None = None) -> list[dict]:
        """Stage these containers, handing whatever this displaces to `into`.

        `into` is not optional, and that is the whole point — see clear()."""
        data = self._all()
        displaced = self._displace(data, cover, into)
        data[cover] = {
            "created_at": (now or datetime.now(timezone.utc)).isoformat(),
            "files": list(files),
            "items": self._stored(items),
        }
        self._write(data)
        # The transfer happens HERE, after the write and only if it succeeded,
        # because "the stage owns them now" is only true once the stage has them.
        # It was a disown() on the line after the call, which is the same kind of
        # claim as the two blockers: correct while nothing comes between.
        into.disown(items)
        return displaced

    def clear(self, cover: str, into) -> list[dict]:
        """Forget this stage, handing what it held to `into`.

        `into` is a required argument because destroying the record is the only
        moment the uploads behind it can be orphaned, and four operations destroy
        one: an explicit clear, a stage aged past its TTL, a stage whose file list
        no longer matches, and `preflight --force` overwriting a live one. Three
        of those never adopted. The handles went with the record, and for catbox
        that is final — the image stays up until two years after its last view and
        the userhash that could have recalled it has been deleted.

        Adopting first was the rule, and the rule was kept at one site out of
        four. Making the adopter an argument is what makes the other three
        impossible to write: there is no way to destroy the record without naming
        who inherits what it held."""
        data = self._all()
        displaced = self._displace(data, cover, into)
        if displaced or cover in data:
            data.pop(cover, None)
            self._write(data)
        return displaced

    def load(self, cover: str, files: list[str], into, now: datetime | None = None,
             ttl_hours: float = STAGE_SAFE_TTL_HOURS) -> list[dict] | None:
        """Staged containers for this post, or None if there is nothing to trust.

        Rejects a stage that is too old to rely on, and one built for a different
        set of frames — an edited queue entry must not publish yesterday's photos.

        `into` is required for the same reason clear() requires it, and this is
        the path that proved the point. REFUSING A RECORD IS ALSO ABANDONING IT:
        the containers are past using, the images behind them are not, and a
        refusal used to hand back None without mentioning that anything had been
        left. The caller then rebuilt, published, and cleared a record it had
        never seen the inside of."""
        rec = self._all().get(cover)
        if not rec:
            return None
        items = self._rehydrate(rec.get("items"))
        usable = (list(rec.get("files") or []) == list(files)
                  and bool(items) and all(i.get("container_id") for i in items))
        if usable:
            try:
                created = datetime.fromisoformat(rec["created_at"])
                if created.tzinfo is None:
                    created = created.replace(tzinfo=timezone.utc)
                age_h = ((now or datetime.now(timezone.utc)) - created).total_seconds() / 3600
                usable = age_h < ttl_hours
            except (KeyError, ValueError):
                usable = False
        if usable:
            return items
        into.adopt(items)
        return None
