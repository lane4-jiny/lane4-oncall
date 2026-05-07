"""레인포 온콜 어시스턴트 — Slack DM watcher (Phase 6: thread + 파일 첨부).

Jiny 본인이 본인 self-DM 채널 에 보낸 메시지만 감지하여:
1. 즉시 ack 회신 (요청ID 발급) — thread 안에서 회신
2. 작업 큐에 push
3. 단일 worker thread 가 순차로 runner.run 호출 (동시성 1, SPEC §14)
4. Claude 결과를 thread 에 회신
5. logs/exports/<request_id>/ 의 파일을 thread 에 첨부 업로드

Thread follow-up:
- event.thread_ts 가 있으면 그 값, 없으면 event.ts 를 thread key 로 사용.
- (thread_ts → claude session_id) 매핑을 session_store 에 영속.
- TTL 24h 안의 후속 메시지는 같은 Claude 세션으로 resume.

self-DM 외의 DM(타인과의 1:1, 그룹 DM) 은 모두 무시. watcher 자신의 회신은
client_msg_id 부재 + ts 추적으로 echo 루프 차단. 파일 업로드 시 생성되는
메시지 ts 도 self_posted_ts 에 기록한다.

환경변수:
- SLACK_USER_TOKEN (xoxp-..., scopes: im:history, im:read, im:write, chat:write, files:write)
- SLACK_APP_TOKEN  (xapp-..., Socket Mode App-Level Token)
- SLACK_JINY_USER_ID (Jiny 본인 Slack member ID, U... 로 시작)
- WATCHER_DEBUG=1  (선택. 들어오는 모든 events_api payload 와 필터 결과를 로그)
"""

from __future__ import annotations

import json
import os
import secrets
import sys
import threading
import traceback
from collections import deque
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from queue import Queue

from dotenv import load_dotenv
from slack_sdk import WebClient
from slack_sdk.errors import SlackApiError
from slack_sdk.socket_mode import SocketModeClient
from slack_sdk.socket_mode.request import SocketModeRequest
from slack_sdk.socket_mode.response import SocketModeResponse

import runner
import session_store

ROOT = Path(__file__).resolve().parent
DM_LOG_DIR = ROOT / "logs" / "dm"
DEDUPE_CAPACITY = 1000
SELF_POSTED_CAPACITY = 2000
SLACK_TEXT_LIMIT = 3500

MAX_UPLOAD_FILES = 10
MAX_UPLOAD_SIZE_BYTES = 25 * 1024 * 1024  # 25MB


def _load_env() -> dict[str, str]:
    load_dotenv(ROOT / ".env")
    required = ("SLACK_USER_TOKEN", "SLACK_APP_TOKEN", "SLACK_JINY_USER_ID")
    missing = [k for k in required if not os.environ.get(k)]
    if missing:
        sys.exit(f"[watcher] 환경변수 누락: {', '.join(missing)} — .env 확인")
    return {k: os.environ[k] for k in required}


DEBUG = os.environ.get("WATCHER_DEBUG", "").lower() in ("1", "true", "yes")


def _dlog(msg: str) -> None:
    if DEBUG:
        print(f"[debug] {msg}", flush=True)


class BoundedSet:
    """최근 N개 키만 유지하는 thread-safe set. 중복 검출용."""

    def __init__(self, capacity: int) -> None:
        self._order: deque[str] = deque(maxlen=capacity)
        self._seen: set[str] = set()
        self._lock = threading.Lock()

    def add_if_new(self, key: str) -> bool:
        with self._lock:
            if key in self._seen:
                return False
            if len(self._order) == self._order.maxlen:
                self._seen.discard(self._order[0])
            self._order.append(key)
            self._seen.add(key)
            return True

    def add(self, key: str) -> None:
        with self._lock:
            if key in self._seen:
                return
            if len(self._order) == self._order.maxlen:
                self._seen.discard(self._order[0])
            self._order.append(key)
            self._seen.add(key)

    def __contains__(self, key: str) -> bool:
        with self._lock:
            return key in self._seen


@dataclass
class WorkItem:
    channel: str
    text: str
    request_id: str
    thread_ts: str             # 회신·세션 매핑에 쓰는 thread 앵커 ts


@dataclass
class Ctx:
    web: WebClient
    jiny_user_id: str
    self_dm_channel: str
    event_dedupe: BoundedSet
    self_posted_ts: BoundedSet
    work_queue: "Queue[WorkItem]"


def _resolve_self_dm_channel(web: WebClient, user_id: str) -> str:
    """Jiny 본인의 self-DM 채널 ID 를 찾아온다.

    conversations.open 에 자기 자신만 users 로 넘기면 self-DM 채널을 열고 ID 반환.
    """
    resp = web.conversations_open(users=user_id)
    channel = resp.get("channel", {})
    channel_id = channel.get("id")
    if not channel_id:
        raise RuntimeError(f"self-DM 채널 ID 를 찾지 못함: {resp}")
    return channel_id


def _save_dm_log(payload: dict) -> Path:
    DM_LOG_DIR.mkdir(parents=True, exist_ok=True)
    ts = datetime.now().strftime("%Y%m%d-%H%M%S-%f")
    event_id = payload.get("event_id", "noid")[:12]
    path = DM_LOG_DIR / f"{ts}-{event_id}.json"
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return path


def _filter_reason(event: dict, ctx: Ctx) -> str | None:
    """필터에 걸린 이유 문자열 반환. 통과면 None."""
    if event.get("type") != "message":
        return f"type={event.get('type')!r} (message 아님)"
    if event.get("channel_type") != "im":
        return f"channel_type={event.get('channel_type')!r} (im 아님)"
    if event.get("subtype"):
        return f"subtype={event.get('subtype')!r}"
    if event.get("bot_id"):
        return f"bot_id={event.get('bot_id')!r}"
    if event.get("user") != ctx.jiny_user_id:
        return f"user={event.get('user')!r} != JINY({ctx.jiny_user_id})"
    if event.get("channel") != ctx.self_dm_channel:
        return (
            f"channel={event.get('channel')!r} != self_dm({ctx.self_dm_channel}) "
            f"— 다른 사람과의 1:1 DM"
        )
    if not event.get("client_msg_id"):
        return "client_msg_id 없음 (API 가 보낸 메시지 — 자기 회신 가능성)"
    ts = event.get("ts")
    if ts and ts in ctx.self_posted_ts:
        return f"ts={ts} 가 self_posted_ts 에 있음 — 자기 회신"
    return None


def _make_request_id() -> str:
    return datetime.now().strftime("%Y%m%d-%H%M%S") + "-" + secrets.token_hex(3)


def _post_message(
    ctx: Ctx,
    channel: str,
    text: str,
    thread_ts: str | None = None,
) -> None:
    """Slack 회신. 응답 ts 를 self_posted_ts 에 등록하여 자기 메시지 재처리 방지."""
    try:
        kwargs: dict = {"channel": channel, "text": text}
        if thread_ts:
            kwargs["thread_ts"] = thread_ts
        resp = ctx.web.chat_postMessage(**kwargs)
        ts = resp.get("ts")
        if ts:
            ctx.self_posted_ts.add(ts)
    except SlackApiError as e:
        print(f"[watcher] Slack 회신 실패: {e.response['error']}", file=sys.stderr)


def _post_result(
    ctx: Ctx,
    channel: str,
    request_id: str,
    result_text: str,
    ok: bool,
    thread_ts: str | None = None,
) -> None:
    status = "완료" if ok else "실패"
    body = result_text or "(빈 응답)"
    if len(body) > SLACK_TEXT_LIMIT:
        body = body[:SLACK_TEXT_LIMIT] + f"\n\n... (잘림. 전체는 logs/claude/{request_id}.log)"
    _post_message(ctx, channel, f"[{request_id}] {status}\n\n{body}", thread_ts=thread_ts)


def _upload_files(
    ctx: Ctx,
    channel: str,
    request_id: str,
    paths: list[Path],
    thread_ts: str | None = None,
) -> None:
    """exports 디렉토리의 파일을 Slack thread 에 첨부.

    cap: 최대 MAX_UPLOAD_FILES 개, 단일 MAX_UPLOAD_SIZE_BYTES. 초과/거절은 메시지로 안내.
    """
    if not paths:
        return

    accepted: list[Path] = []
    skipped_size: list[Path] = []
    for p in paths:
        try:
            size = p.stat().st_size
        except OSError as exc:
            print(f"[watcher] 파일 stat 실패 {p}: {exc}", file=sys.stderr)
            continue
        if size > MAX_UPLOAD_SIZE_BYTES:
            skipped_size.append(p)
            continue
        accepted.append(p)

    overflow: list[Path] = []
    if len(accepted) > MAX_UPLOAD_FILES:
        overflow = accepted[MAX_UPLOAD_FILES:]
        accepted = accepted[:MAX_UPLOAD_FILES]

    for path in accepted:
        try:
            resp = ctx.web.files_upload_v2(
                channel=channel,
                file=str(path),
                filename=path.name,
                title=path.name,
                initial_comment=f"[{request_id}] {path.name}",
                thread_ts=thread_ts,
            )
            # files_upload_v2 응답 안의 메시지 ts 를 self_posted_ts 에 추가
            files = resp.get("files") or []
            for f in files:
                shares = (f.get("shares") or {})
                for chan_kind in ("public", "private"):
                    for chan_id, msgs in (shares.get(chan_kind) or {}).items():
                        for m in msgs:
                            ts = m.get("ts")
                            if ts:
                                ctx.self_posted_ts.add(ts)
        except SlackApiError as e:
            err = e.response.get("error", "unknown") if hasattr(e, "response") else str(e)
            print(f"[watcher] 파일 업로드 실패 {path.name}: {err}", file=sys.stderr)
            _post_message(
                ctx,
                channel,
                f"[{request_id}] 첨부 실패: {path.name} ({err})",
                thread_ts=thread_ts,
            )
        except Exception as exc:
            print(f"[watcher] 파일 업로드 예외 {path.name}: {exc}", file=sys.stderr)
            _post_message(
                ctx,
                channel,
                f"[{request_id}] 첨부 예외: {path.name} ({exc})",
                thread_ts=thread_ts,
            )

    notes: list[str] = []
    if skipped_size:
        names = ", ".join(p.name for p in skipped_size)
        notes.append(f"용량 초과(>{MAX_UPLOAD_SIZE_BYTES // (1024*1024)}MB) 첨부 제외: {names}")
    if overflow:
        names = ", ".join(p.name for p in overflow)
        notes.append(f"개수 초과(>{MAX_UPLOAD_FILES}) 첨부 제외: {names}")
    if notes:
        _post_message(
            ctx,
            channel,
            f"[{request_id}] " + " / ".join(notes),
            thread_ts=thread_ts,
        )


def _worker(ctx: Ctx) -> None:
    # 시작 시 만료 세션 1회 정리
    try:
        purged = session_store.purge_expired()
        if purged:
            print(f"[worker] 만료 세션 {purged}개 정리", flush=True)
    except Exception as exc:
        print(f"[worker] session_store.purge_expired 실패: {exc}", file=sys.stderr)

    while True:
        item = ctx.work_queue.get()
        try:
            entry = session_store.get_active(item.thread_ts)
            if entry:
                sid = entry["session_id"]
                resume = True
                print(
                    f"[worker] start {item.request_id}: thread={item.thread_ts} "
                    f"resume sid={sid[:8]}… text={item.text!r}",
                    flush=True,
                )
            else:
                sid = None
                resume = False
                print(
                    f"[worker] start {item.request_id}: thread={item.thread_ts} "
                    f"new session text={item.text!r}",
                    flush=True,
                )

            result = runner.run(
                item.text,
                item.request_id,
                session_id=sid,
                resume=resume,
            )
            print(
                f"[worker] done {item.request_id}: ok={result.ok} "
                f"elapsed={result.duration_seconds:.1f}s "
                f"sid={result.session_id[:8]}… exports={len(result.exports)}",
                flush=True,
            )

            if result.ok:
                try:
                    session_store.set_active(
                        item.thread_ts,
                        session_id=result.session_id,
                        channel=item.channel,
                        request_id=item.request_id,
                    )
                except Exception as exc:
                    print(
                        f"[worker] session_store.set_active 실패: {exc}",
                        file=sys.stderr,
                    )

            _post_result(
                ctx,
                item.channel,
                item.request_id,
                result.result_text,
                result.ok,
                thread_ts=item.thread_ts,
            )

            if result.exports:
                _upload_files(
                    ctx,
                    item.channel,
                    item.request_id,
                    result.exports,
                    thread_ts=item.thread_ts,
                )
        except Exception as exc:
            print(f"[worker] 예외 ({item.request_id}): {exc}", file=sys.stderr)
            traceback.print_exc()
            _post_message(
                ctx,
                item.channel,
                f"[{item.request_id}] worker 예외: {exc}",
                thread_ts=item.thread_ts,
            )
        finally:
            ctx.work_queue.task_done()


def _handle_event(payload: dict, ctx: Ctx) -> None:
    event = payload.get("event", {})
    event_type_outer = payload.get("type")
    event_type_inner = event.get("type")
    event_id = payload.get("event_id") or event.get("client_msg_id") or event.get("ts")

    _dlog(
        f"event arrived outer_type={event_type_outer!r} inner_type={event_type_inner!r} "
        f"event_id={event_id!r} channel={event.get('channel')!r} "
        f"channel_type={event.get('channel_type')!r} user={event.get('user')!r} "
        f"subtype={event.get('subtype')!r} client_msg_id={event.get('client_msg_id')!r}"
    )

    if not event_id:
        print("[watcher] event_id 없음 — 스킵", file=sys.stderr)
        return

    if not ctx.event_dedupe.add_if_new(event_id):
        _dlog(f"중복 이벤트 무시 event_id={event_id}")
        return

    reason = _filter_reason(event, ctx)
    if reason is not None:
        _dlog(f"필터 거부 ({event_id}): {reason}")
        return

    log_path = _save_dm_log(payload)
    text = event.get("text", "")
    channel = event.get("channel")
    request_id = _make_request_id()

    # thread anchor 결정: 기존 thread reply 면 thread_ts, 새 top-level 메시지면 본인 ts
    thread_ts = event.get("thread_ts") or event.get("ts")
    if not thread_ts:
        # ts 가 없는 비정상 이벤트 — 처리 보류
        print(f"[watcher] ts 누락 이벤트 스킵 event_id={event_id}", file=sys.stderr)
        return

    has_active = bool(session_store.get_active(thread_ts))
    session_note = "후속 (이전 세션 이어서)" if has_active else "새 세션"

    print(
        f"[watcher] self-DM 수신 ({event_id}) → {log_path.name}: {text!r} "
        f"request_id={request_id} thread={thread_ts} ({session_note})",
        flush=True,
    )

    _post_message(
        ctx,
        channel,
        f"받았어요. 작업 시작합니다 "
        f"(요청ID: {request_id}, 큐 대기: {ctx.work_queue.qsize()}, {session_note})",
        thread_ts=thread_ts,
    )
    ctx.work_queue.put(
        WorkItem(channel=channel, text=text, request_id=request_id, thread_ts=thread_ts)
    )


def _build_callback(ctx: Ctx):
    def callback(client: SocketModeClient, req: SocketModeRequest) -> None:
        client.send_socket_mode_response(SocketModeResponse(envelope_id=req.envelope_id))

        _dlog(f"socket_mode req.type={req.type!r}")

        if req.type != "events_api":
            return

        try:
            _handle_event(req.payload, ctx)
        except Exception as exc:
            print(f"[watcher] 이벤트 처리 중 예외: {exc}", file=sys.stderr)
            traceback.print_exc()
            event = req.payload.get("event", {}) if isinstance(req.payload, dict) else {}
            channel = event.get("channel")
            if channel == ctx.self_dm_channel:
                thread_ts = event.get("thread_ts") or event.get("ts")
                _post_message(
                    ctx,
                    channel,
                    f"처리 중 오류 발생: {exc}",
                    thread_ts=thread_ts,
                )

    return callback


def main() -> None:
    env = _load_env()
    web = WebClient(token=env["SLACK_USER_TOKEN"])

    auth = web.auth_test()
    print(
        f"[watcher] auth_test ok user={auth.get('user')!r} "
        f"user_id={auth.get('user_id')!r} team={auth.get('team')!r}",
        flush=True,
    )
    if auth.get("user_id") != env["SLACK_JINY_USER_ID"]:
        print(
            f"[watcher] 경고: SLACK_JINY_USER_ID({env['SLACK_JINY_USER_ID']}) 와 "
            f"토큰 소유자({auth.get('user_id')}) 가 다름. "
            f"self-DM 채널이 엉뚱하게 잡힐 수 있음.",
            file=sys.stderr,
            flush=True,
        )

    print("[watcher] self-DM 채널 조회 중...", flush=True)
    self_dm_channel = _resolve_self_dm_channel(web, env["SLACK_JINY_USER_ID"])
    print(f"[watcher] self-DM 채널: {self_dm_channel}", flush=True)

    ctx = Ctx(
        web=web,
        jiny_user_id=env["SLACK_JINY_USER_ID"],
        self_dm_channel=self_dm_channel,
        event_dedupe=BoundedSet(DEDUPE_CAPACITY),
        self_posted_ts=BoundedSet(SELF_POSTED_CAPACITY),
        work_queue=Queue(),
    )

    worker_thread = threading.Thread(
        target=_worker,
        args=(ctx,),
        name="claude-runner-worker",
        daemon=True,
    )
    worker_thread.start()

    socket_client = SocketModeClient(
        app_token=env["SLACK_APP_TOKEN"],
        web_client=web,
    )
    socket_client.socket_mode_request_listeners.append(_build_callback(ctx))

    print(f"[watcher] Socket Mode 연결 시작 (DEBUG={DEBUG})...", flush=True)
    socket_client.connect()
    print("[watcher] 연결 완료. self-DM 대기 중. (Ctrl+C 로 종료)", flush=True)

    threading.Event().wait()


if __name__ == "__main__":
    main()
