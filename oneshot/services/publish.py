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
    def __init__(self, path: Path = TOKEN_FILE):
        self.path = path

    def load(self, bootstrap: str, now: datetime | None = None) -> Token:
        now = now or datetime.now(timezone.utc)
        if self.path.exists():
            d = json.loads(self.path.read_text())
            return Token(d["access_token"], datetime.fromisoformat(d["obtained_at"]))
        tok = Token(bootstrap, now)
        self.save(tok)
        return tok

    def save(self, tok: Token) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps({
            "access_token": tok.access_token,
            "obtained_at": tok.obtained_at.isoformat(),
        }))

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
    delete: dict | None = None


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
    handle = ({"host": "catbox", "file": url.rsplit("/", 1)[-1], "userhash": userhash}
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
    handle = {"host": "0x0.st", "url": url, "token": token} if token else None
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


def _delete_zero_x_zero(handle: dict, http) -> None:
    r = http.post(handle["url"], data={"token": handle["token"], "delete": ""},
                  headers={"User-Agent": _USER_AGENT}, timeout=DELETE_TIMEOUT)
    r.raise_for_status()


def _delete_catbox(handle: dict, http) -> None:
    r = http.post("https://catbox.moe/user/api.php",
                  data={"reqtype": "deletefiles", "userhash": handle["userhash"],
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


def delete_upload(handle: dict, http) -> bool:
    """Take one uploaded image back down. True if the host said it is gone.

    Never raises. This runs after the outcome of a post has already been decided,
    and an exception escaping here would either replace that outcome with a
    housekeeping error or, worse, turn a successful post into a retry."""
    try:
        deleter = DELETERS.get((handle or {}).get("host"))
        if not deleter:
            return False
        deleter(handle, http)
        return True
    except BaseException:
        # BaseException on purpose: the drip runs under a SIGALRM watchdog, and a
        # TimeoutError raised inside this cleanup would propagate out of the
        # `finally` that called it and overwrite the real result. The budget is
        # bounded instead by DELETE_TIMEOUT on each request.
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

    def release(self) -> int:
        """Delete every public upload this attempt is still holding.

        Called once, by the boundary, after the outcome is decided — never in the
        middle of publishing, where a host that hangs would spend the budget the
        post needs. Best effort by design: an image left behind is a privacy
        problem, an exception here would be a correctness one."""
        pending, self.uploads = self.uploads, []
        return sum(1 for h in pending if delete_upload(h, self.http))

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

    def save(self, cover: str, files: list[str], items: list[dict],
             now: datetime | None = None) -> None:
        data = self._all()
        data[cover] = {
            "created_at": (now or datetime.now(timezone.utc)).isoformat(),
            "files": list(files),
            "items": list(items),
        }
        self._write(data)

    def clear(self, cover: str) -> None:
        data = self._all()
        if data.pop(cover, None) is not None:
            self._write(data)

    def load(self, cover: str, files: list[str], now: datetime | None = None,
             ttl_hours: float = STAGE_SAFE_TTL_HOURS) -> list[dict] | None:
        """Staged containers for this post, or None if there is nothing to trust.

        Rejects a stage that is too old to rely on, and one built for a different
        set of frames — an edited queue entry must not publish yesterday's photos."""
        rec = self._all().get(cover)
        if not rec:
            return None
        if list(rec.get("files") or []) != list(files):
            return None
        try:
            created = datetime.fromisoformat(rec["created_at"])
        except (KeyError, ValueError):
            return None
        if created.tzinfo is None:
            created = created.replace(tzinfo=timezone.utc)
        age_h = ((now or datetime.now(timezone.utc)) - created).total_seconds() / 3600
        if age_h >= ttl_hours:
            return None
        items = rec.get("items") or []
        return items if all(i.get("container_id") for i in items) else None
