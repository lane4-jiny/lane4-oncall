"""레인포 온콜 어시스턴트 — Slack DM watcher (Phase 1: echo 전용).

Jiny가 봇에게 보낸 IM(DM) 만 수신하여 동일 내용으로 회신하고
원문을 logs/dm/ 에 기록한다. 다른 사용자 DM, bot/echo 메시지는 무시.

Phase 2 에서 runner.py 호출을 추가할 예정. 지금은 연결 검증용.
"""

from __future__ import annotations

import json
import os
import sys
import threading
import traceback
from collections import deque
from datetime import datetime
from pathlib import Path

from dotenv import load_dotenv
from slack_sdk import WebClient
from slack_sdk.errors import SlackApiError
from slack_sdk.socket_mode import SocketModeClient
from slack_sdk.socket_mode.request import SocketModeRequest
from slack_sdk.socket_mode.response import SocketModeResponse

ROOT = Path(__file__).resolve().parent
DM_LOG_DIR = ROOT / "logs" / "dm"
DEDUPE_CAPACITY = 1000


def _load_env() -> dict[str, str]:
    load_dotenv(ROOT / ".env")
    required = ("SLACK_USER_TOKEN", "SLACK_APP_TOKEN", "SLACK_OSCAR_USER_ID")
    missing = [k for k in required if not os.environ.get(k)]
    if missing:
        sys.exit(f"[watcher] 환경변수 누락: {', '.join(missing)} — .env 확인")
    return {k: os.environ[k] for k in required}


class Dedupe:
    """이벤트 ID 기반 중복 처리 방지. 최근 N개만 유지."""

    def __init__(self, capacity: int = DEDUPE_CAPACITY) -> None:
        self._order: deque[str] = deque(maxlen=capacity)
        self._seen: set[str] = set()
        self._lock = threading.Lock()

    def check_and_add(self, key: str) -> bool:
        with self._lock:
            if key in self._seen:
                return False
            if len(self._order) == self._order.maxlen:
                self._seen.discard(self._order[0])
            self._order.append(key)
            self._seen.add(key)
            return True


def _save_dm_log(payload: dict) -> Path:
    DM_LOG_DIR.mkdir(parents=True, exist_ok=True)
    ts = datetime.now().strftime("%Y%m%d-%H%M%S-%f")
    event_id = payload.get("event_id", "noid")[:12]
    path = DM_LOG_DIR / f"{ts}-{event_id}.json"
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return path


def _is_oscar_dm(event: dict, oscar_user_id: str) -> bool:
    """IM 채널 + Jiny 본인이 보낸 사용자 메시지인지 검증."""
    if event.get("type") != "message":
        return False
    if event.get("channel_type") != "im":
        return False
    if event.get("subtype"):
        # bot_message, message_changed, message_deleted 등 모두 무시
        return False
    if event.get("bot_id"):
        return False
    if event.get("user") != oscar_user_id:
        return False
    return True


def _handle_event(
    web: WebClient,
    payload: dict,
    oscar_user_id: str,
    dedupe: Dedupe,
) -> None:
    event = payload.get("event", {})
    event_id = payload.get("event_id") or event.get("client_msg_id") or event.get("ts")
    if not event_id:
        print("[watcher] event_id 없음 — 스킵", file=sys.stderr)
        return

    if not dedupe.check_and_add(event_id):
        print(f"[watcher] 중복 이벤트 무시: {event_id}", file=sys.stderr)
        return

    if not _is_oscar_dm(event, oscar_user_id):
        return

    log_path = _save_dm_log(payload)
    text = event.get("text", "")
    channel = event.get("channel")
    print(f"[watcher] DM 수신 ({event_id}) → {log_path.name}: {text!r}")

    try:
        web.chat_postMessage(channel=channel, text=f"받았어요: {text}")
    except SlackApiError as e:
        print(f"[watcher] Slack 회신 실패: {e.response['error']}", file=sys.stderr)


def _build_callback(
    web: WebClient,
    oscar_user_id: str,
    dedupe: Dedupe,
):
    def callback(client: SocketModeClient, req: SocketModeRequest) -> None:
        client.send_socket_mode_response(SocketModeResponse(envelope_id=req.envelope_id))

        if req.type != "events_api":
            return

        try:
            _handle_event(web, req.payload, oscar_user_id, dedupe)
        except Exception as exc:
            print(f"[watcher] 이벤트 처리 중 예외: {exc}", file=sys.stderr)
            traceback.print_exc()
            event = req.payload.get("event", {}) if isinstance(req.payload, dict) else {}
            channel = event.get("channel")
            if channel and event.get("user") == oscar_user_id:
                try:
                    web.chat_postMessage(channel=channel, text=f"처리 중 오류 발생: {exc}")
                except SlackApiError:
                    pass

    return callback


def main() -> None:
    env = _load_env()
    web = WebClient(token=env["SLACK_USER_TOKEN"])
    socket_client = SocketModeClient(
        app_token=env["SLACK_APP_TOKEN"],
        web_client=web,
    )
    dedupe = Dedupe()

    socket_client.socket_mode_request_listeners.append(
        _build_callback(web, env["SLACK_OSCAR_USER_ID"], dedupe)
    )

    print("[watcher] Socket Mode 연결 시작...")
    socket_client.connect()
    print("[watcher] 연결 완료. DM 대기 중. (Ctrl+C 로 종료)")

    threading.Event().wait()


if __name__ == "__main__":
    main()
