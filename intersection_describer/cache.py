"""以 JSON 檔存放的簡易磁碟快取（含 TTL）。

快取鍵不得包含 API 金鑰；Google 街景影像本身不快取。
"""

from __future__ import annotations

import hashlib
import json
import logging
import time
from pathlib import Path
from typing import Any

from . import config

log = logging.getLogger(__name__)

_enabled = True
_directory: Path | None = None


def configure(*, enabled: bool | None = None, directory: Path | None = None) -> None:
    global _enabled, _directory
    if enabled is not None:
        _enabled = enabled
    if directory is not None:
        _directory = directory


def is_enabled() -> bool:
    return _enabled


def directory() -> Path:
    return _directory or (config.DATA_DIR / "cache")


def _path(namespace: str, key: Any) -> Path:
    digest = hashlib.sha256(json.dumps(key, ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest()
    return directory() / namespace / f"{digest[:32]}.json"


def get(namespace: str, key: Any, ttl_s: float) -> Any | None:
    if not _enabled:
        return None
    path = _path(namespace, key)
    try:
        entry = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if time.time() - entry.get("saved_at", 0) > ttl_s:
        return None
    log.debug("快取命中：%s/%s", namespace, path.name)
    return entry.get("value")


def put(namespace: str, key: Any, value: Any) -> None:
    if not _enabled:
        return
    path = _path(namespace, key)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"saved_at": time.time(), "value": value}, ensure_ascii=False),
                        encoding="utf-8")
    except OSError as exc:
        log.warning("寫入快取失敗：%s", exc)


def saved_at(namespace: str, key: Any) -> float | None:
    try:
        return json.loads(_path(namespace, key).read_text(encoding="utf-8")).get("saved_at")
    except (OSError, ValueError):
        return None
