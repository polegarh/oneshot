from __future__ import annotations

import base64
import json
import time
from datetime import datetime, timezone
from pathlib import Path

from ..config import TOKEN_FILE
from ..models import IGConfig, Token

GRAPH = "https://graph.instagram.com"
API_VERSION = "v21.0"
REFRESH_AFTER_DAYS = 30

_USER_AGENT = "oneshot/0.1 (personal photo poster)"   # some hosts 403 the default UA

CONNECT_TIMEOUT = 10
READ_TIMEOUT = 60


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


def _uguu(data: bytes, http, filename: str) -> str | None:
    r = http.post(
        "https://uguu.se/upload",
        files={"files[]": (filename, data, "image/jpeg")},
        headers={"User-Agent": _USER_AGENT},
        timeout=60,
    )
    r.raise_for_status()
    files = r.json().get("files") or []
    return files[0]["url"] if files and files[0].get("url") else None


def _tmpfiles(data: bytes, http, filename: str) -> str | None:
    r = http.post(
        "https://tmpfiles.org/api/v1/upload",
        files={"file": (filename, data, "image/jpeg")},
        headers={"User-Agent": _USER_AGENT},
        timeout=60,
    )
    r.raise_for_status()
    url = (r.json().get("data") or {}).get("url")
    return url.replace("tmpfiles.org/", "tmpfiles.org/dl/", 1) if url else None   # Meta needs the direct-download form


def _catbox(data: bytes, http, filename: str) -> str | None:
    r = http.post(
        "https://catbox.moe/user/api.php",
        data={"reqtype": "fileupload"},
        files={"fileToUpload": (filename, data, "image/jpeg")},
        headers={"User-Agent": _USER_AGENT},
        timeout=60,
    )
    r.raise_for_status()
    url = r.text.strip()
    return url if url.startswith("http") else None


def _zero_x_zero(data: bytes, http, filename: str) -> str | None:
    r = http.post(
        "https://0x0.st",
        files={"file": (filename, data, "image/jpeg")},
        headers={"User-Agent": _USER_AGENT},
        timeout=60,
    )
    r.raise_for_status()
    url = r.text.strip()
    return url if url.startswith("http") else None


def _imgbb(data: bytes, http, filename: str, key: str) -> str | None:
    r = http.post(
        "https://api.imgbb.com/1/upload",
        params={"key": key, "expiration": 3600},
        data={"image": base64.b64encode(data).decode(), "name": Path(filename).stem},
        headers={"User-Agent": _USER_AGENT},
        timeout=60,
    )
    r.raise_for_status()
    body = r.json()
    return body["data"]["url"] if body.get("success") else None


def host_chain(imgbb_key: str | None = None) -> list[tuple[str, "callable"]]:
    """Public image hosts, ordered most Meta-reliable first (empirical)."""
    hosts: list[tuple[str, callable]] = [("uguu", _uguu), ("tmpfiles", _tmpfiles)]
    if imgbb_key:
        hosts.append(("imgbb", lambda d, h, f: _imgbb(d, h, f, imgbb_key)))
    hosts += [("catbox", _catbox), ("0x0.st", _zero_x_zero)]
    return hosts


def upload_public(data: bytes, http, filename: str = "oneshot.jpg",
                  imgbb_key: str | None = None) -> str:
    """First host that uploads. Success here doesn't guarantee Meta can fetch it,
    so InstagramPublisher re-tries hosts on Meta's actual acceptance."""
    errors = []
    for name, fn in host_chain(imgbb_key):
        try:
            url = fn(data, http, filename)
            if url:
                return url
            errors.append(f"{name}: empty response")
        except Exception as e:
            errors.append(f"{name}: {e}")
    raise RuntimeError("all image hosts failed — " + "; ".join(errors))


class InstagramPublisher:
    def __init__(self, cfg: IGConfig, http, imgbb_key: str | None = None):
        self.cfg = cfg
        self.http = http
        self.imgbb_key = imgbb_key

    def publish(self, image: bytes, caption: str, sleep=time.sleep) -> dict:
        """Retry hosts until Meta actually accepts one. A host can return a URL
        Meta then can't fetch, so each must upload AND create+finish a container
        before we publish."""
        errors: list[str] = []
        for name, upload in host_chain(self.imgbb_key):
            try:
                image_url = upload(image, self.http, "oneshot.jpg")
                if not image_url:
                    errors.append(f"{name}: empty upload")
                    continue
                container = self._create_container(image_url, caption)
                self._wait_finished(container, sleep=sleep)
            except Exception as e:
                errors.append(f"{name}: {str(e)[:140]}")
                continue
            media_id = self._publish_container(container)
            return {
                "media_id": media_id,
                "permalink": self._permalink(media_id),
                "image_url": image_url,
                "host": name,
            }
        raise RuntimeError("could not publish via any host — " + "; ".join(errors))

    def _create_container(self, image_url: str, caption: str) -> str:
        r = self.http.post(f"{GRAPH}/{API_VERSION}/{self.cfg.user_id}/media", params={
            "image_url": image_url,
            "caption": caption,
            "access_token": self.cfg.access_token,
        })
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
