"""thread_ts → Claude session_id 매핑 스토어.

Slack thread 안에서 후속 메시지가 들어오면 같은 Claude 세션으로 이어가기 위한
영속 매핑. 단일 worker thread (watcher 의 큐 처리) 가독·쓰기 하므로 동시성
이슈는 거의 없지만 방어적으로 lock 을 둔다.

스토어: logs/sessions.json
Schema:
{
  "<thread_ts>": {
    "session_id": "<uuid4>",
    "channel": "D...",
    "last_at": "2026-05-07T12:34:56",
    "request_ids": ["20260507-123400-abcd", ...]   # 최근 N 개만
  },
  ...
}

TTL 24h: get_active 가 만료된 entry 를 None 으로 보고. purge_expired 로 정리.
"""

from __future__ import annotations

import json
import os
import tempfile
import threading
from datetime import datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent
STORE_PATH = ROOT / "logs" / "sessions.json"
DEFAULT_TTL_SECONDS = 24 * 60 * 60
MAX_REQUEST_IDS = 20

_lock = threading.Lock()


def _now_iso() -> str:
    return datetime.now().isoformat(timespec="seconds")


def _parse_iso(s: str) -> datetime | None:
    try:
        return datetime.fromisoformat(s)
    except (ValueError, TypeError):
        return None


def load() -> dict[str, dict]:
    if not STORE_PATH.exists():
        return {}
    try:
        text = STORE_PATH.read_text(encoding="utf-8")
        if not text.strip():
            return {}
        data = json.loads(text)
        if not isinstance(data, dict):
            return {}
        return data
    except (OSError, json.JSONDecodeError):
        return {}


def _atomic_write(data: dict) -> None:
    STORE_PATH.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_path = tempfile.mkstemp(
        prefix=".sessions-", suffix=".json", dir=str(STORE_PATH.parent)
    )
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
        os.replace(tmp_path, STORE_PATH)
    except Exception:
        if os.path.exists(tmp_path):
            os.unlink(tmp_path)
        raise


def save(data: dict[str, dict]) -> None:
    with _lock:
        _atomic_write(data)


def _is_expired(entry: dict, ttl_seconds: int) -> bool:
    last_at = _parse_iso(entry.get("last_at", ""))
    if last_at is None:
        return True
    return datetime.now() - last_at > timedelta(seconds=ttl_seconds)


def get_active(thread_ts: str, ttl_seconds: int = DEFAULT_TTL_SECONDS) -> dict | None:
    """thread_ts 에 묶인 살아있는 세션 entry 반환. 만료/없음이면 None."""
    with _lock:
        data = load()
    entry = data.get(thread_ts)
    if not entry:
        return None
    if _is_expired(entry, ttl_seconds):
        return None
    return entry


def set_active(
    thread_ts: str,
    *,
    session_id: str,
    channel: str,
    request_id: str,
) -> None:
    """세션 entry 갱신/생성. last_at 을 now 로, request_ids 누적."""
    with _lock:
        data = load()
        existing = data.get(thread_ts) or {}
        request_ids: list[str] = list(existing.get("request_ids") or [])
        if request_id and request_id not in request_ids:
            request_ids.append(request_id)
        if len(request_ids) > MAX_REQUEST_IDS:
            request_ids = request_ids[-MAX_REQUEST_IDS:]
        data[thread_ts] = {
            "session_id": session_id,
            "channel": channel,
            "last_at": _now_iso(),
            "request_ids": request_ids,
        }
        _atomic_write(data)


def purge_expired(ttl_seconds: int = DEFAULT_TTL_SECONDS) -> int:
    """만료된 entry 일괄 정리. 정리한 개수 반환."""
    with _lock:
        data = load()
        before = len(data)
        survivors = {
            k: v for k, v in data.items() if not _is_expired(v, ttl_seconds)
        }
        if len(survivors) != before:
            _atomic_write(survivors)
        return before - len(survivors)
