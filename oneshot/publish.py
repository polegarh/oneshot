from __future__ import annotations

import base64
import json
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from .config import TOKEN_FILE, IGConfig

GRAPH = "https://graph.instagram.com"
API_VERSION = "v21.0"
REFRESH_AFTER_DAYS = 30


def _ok(r, label: str):
    """Raise on error, surfacing Meta's reason but not the token-bearing URL."""
    if r.status_code < 400:
        return r
    try:
        detail = r.json().get("error", r.json())
    except Exception:
        detail = (r.text or "")[:500]
    raise RuntimeError(f"Instagram {label} failed [{r.status_code}]: {detail}")


@dataclass
class Token:
    access_token: str
    obtained_at: datetime

    def age_days(self, now: datetime) -> float:
        return (now - self.obtained_at).total_seconds() / 86400


def load_token(bootstrap: str, path: Path = TOKEN_FILE, now: datetime | None = None) -> Token:
    now = now or datetime.now(timezone.utc)
    if path.exists():
        d = json.loads(path.read_text())
        return Token(d["access_token"], datetime.fromisoformat(d["obtained_at"]))
    tok = Token(bootstrap, now)
    save_token(tok, path)
    return tok


def save_token(tok: Token, path: Path = TOKEN_FILE) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({
        "access_token": tok.access_token,
        "obtained_at": tok.obtained_at.isoformat(),
    }))


def refresh_if_stale(tok: Token, http, path: Path = TOKEN_FILE,
                     now: datetime | None = None) -> Token:
    now = now or datetime.now(timezone.utc)
    if tok.age_days(now) < REFRESH_AFTER_DAYS:
        return tok
    r = http.get(f"{GRAPH}/refresh_access_token", params={
        "grant_type": "ig_refresh_token",
        "access_token": tok.access_token,
    })
    _ok(r, "token refresh")
    fresh = Token(r.json()["access_token"], now)
    save_token(fresh, path)
    return fresh


_USER_AGENT = "oneshot/0.1 (personal photo poster)"   # some hosts 403 the default UA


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
    """First host that uploads. A successful upload doesn't guarantee Meta can
    fetch it, so publish_image re-tries hosts on Meta's actual acceptance."""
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


def create_container(cfg: IGConfig, token: str, image_url: str, caption: str, http) -> str:
    r = http.post(f"{GRAPH}/{API_VERSION}/{cfg.user_id}/media", params={
        "image_url": image_url,
        "caption": caption,
        "access_token": token,
    })
    _ok(r, "create container")
    return r.json()["id"]


def wait_finished(container_id: str, token: str, http,
                  attempts: int = 20, delay: float = 3.0, sleep=time.sleep) -> None:
    for _ in range(attempts):
        r = http.get(f"{GRAPH}/{API_VERSION}/{container_id}", params={
            "fields": "status_code",
            "access_token": token,
        })
        _ok(r, "status poll")
        status = r.json().get("status_code")
        if status == "FINISHED":
            return
        if status == "ERROR":
            raise RuntimeError(f"container {container_id} failed processing")
        sleep(delay)
    raise TimeoutError(f"container {container_id} not FINISHED after {attempts} tries")


def publish_container(cfg: IGConfig, token: str, container_id: str, http) -> str:
    r = http.post(f"{GRAPH}/{API_VERSION}/{cfg.user_id}/media_publish", params={
        "creation_id": container_id,
        "access_token": token,
    })
    _ok(r, "publish")
    return r.json()["id"]


def permalink(media_id: str, token: str, http) -> str | None:
    try:
        r = http.get(f"{GRAPH}/{API_VERSION}/{media_id}", params={
            "fields": "permalink",
            "access_token": token,
        })
        r.raise_for_status()
        return r.json().get("permalink")
    except Exception:
        return None


def publish_image(cfg: IGConfig, image: bytes, caption: str, http,
                  sleep=time.sleep, imgbb_key: str | None = None) -> dict:
    """Retry hosts until Meta actually accepts one. A host can return a URL that
    Meta then can't fetch, so each host must upload AND create+finish a container
    before we publish."""
    token = cfg.access_token
    errors: list[str] = []
    for name, upload in host_chain(imgbb_key):
        try:
            image_url = upload(image, http, "oneshot.jpg")
            if not image_url:
                errors.append(f"{name}: empty upload")
                continue
            container = create_container(cfg, token, image_url, caption, http)
            wait_finished(container, token, http, sleep=sleep)
        except Exception as e:
            errors.append(f"{name}: {str(e)[:140]}")
            continue
        media_id = publish_container(cfg, token, container, http)
        return {
            "media_id": media_id,
            "permalink": permalink(media_id, token, http),
            "image_url": image_url,
            "host": name,
        }
    raise RuntimeError("could not publish via any host — " + "; ".join(errors))
