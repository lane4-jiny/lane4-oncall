# 레인포 온콜 어시스턴트 PoC — 구현 계획

> SPEC.md 기준으로 Phase 1부터 차례로 진행. 각 Phase 완료 시점에 Jiny 검증 후 다음 Phase 진입.

**Goal:** Slack DM → 노트북 Claude Code 헤드리스 실행 → 진단·코드 수정 → DM 회신 흐름의 PoC 구축.

**Tech Stack:** Python 3.11+, slack_sdk (Socket Mode), mysql-connector-python, Claude Code CLI.

---

## 결정/가정

- 디렉토리 루트는 `~/lane4-oncall/` (=`/Users/ojieun/private/lane4-oncall/`).
- Slack 연결 방식: **Socket Mode** (SPEC §14 default).
- DB 클라이언트: `mysql-connector-python`.
- 동시성: 1 (큐잉 처리).
- Claude Code CLI는 이미 OAuth 인증되어 있다고 가정 (SPEC §5).
- 주석/로그 메시지는 한국어로 작성.

---

## Phase 1 — Slack DM echo (현재 작업 범위)

**완료 기준:** 휴대폰에서 봇에게 "ping" → 봇이 "받았어요: ping" 응답. 다른 사용자 DM 무시.

### Task 1.1: 프로젝트 스캐폴딩
**Files:**
- Create: `requirements.txt`
- Create: `.gitignore`
- Create: `.env.example`
- Create: `logs/dm/.gitkeep`
- Create: `logs/queries/.gitkeep`
- Create: `logs/claude/.gitkeep`
- Create: `logs/diffs/.gitkeep`
- Create: `queries/.gitkeep`
- Create: `repos/.gitkeep`

- [ ] `requirements.txt`에 slack_sdk, python-dotenv, mysql-connector-python 명시 (Phase 1에선 slack_sdk, python-dotenv만 필수지만 미리 추가)
- [ ] `.gitignore`에 `.env`, `logs/`, `repos/`, `__pycache__/`, `.venv/`, `*.pyc`, `.DS_Store` 포함
- [ ] `.env.example`은 SPEC §5의 키 이름만 빈 값으로 작성 + `SLACK_APP_TOKEN`(Socket Mode용 xapp-...) 추가
- [ ] 각 디렉토리 .gitkeep 생성 (빈 디렉토리도 git에 잡히도록)

### Task 1.2: watcher.py Phase 1 구현 (echo 동작)
**Files:**
- Create: `watcher.py`

요구사항:
- [ ] `dotenv`로 `.env` 로드. 필수 키 누락 시 즉시 실패 (`SLACK_USER_TOKEN`, `SLACK_APP_TOKEN`, `SLACK_OSCAR_USER_ID`).
- [ ] `slack_sdk.socket_mode.SocketModeClient` 사용. `app_token`은 `xapp-...`, `web_client`는 `User Token`(xoxp-...)으로 초기화.
- [ ] 이벤트 콜백에서 `events_api` payload만 처리. `message` 이벤트, `channel_type == "im"`, `user == SLACK_OSCAR_USER_ID` 인 경우만 통과.
- [ ] 본인 echo 무시: `subtype == "bot_message"` 거부, `bot_id` 존재 시 거부.
- [ ] 중복 처리 방지: 메모리 set으로 `event_id` (또는 `client_msg_id`) dedupe. 마지막 1000개만 보관 (간단한 deque + set).
- [ ] 받은 메시지를 `logs/dm/{YYYYMMDD-HHMMSS}-{event_id_short}.json`으로 저장 (raw payload 그대로).
- [ ] `web_client.chat_postMessage(channel=event.channel, text=f"받았어요: {text}")`로 echo 회신.
- [ ] Phase 1에서는 ack 메시지 + echo만 (runner.py 호출 X). Phase 2에서 runner 연결 예정.
- [ ] 모든 예외는 stderr 로깅 + Slack에 "처리 중 오류 발생: {e}" 회신. 데몬 자체는 죽지 않게.
- [ ] `if __name__ == "__main__":` 진입점에서 `SocketModeClient` 시작 + 무한 대기 (`Event().wait()`).

### Task 1.3: 검증
- [ ] (Jiny 작업) Slack 앱 생성 및 토큰 발급 — SPEC §7 절차 그대로
  - User Token Scopes: `im:history`, `im:read`, `im:write`, `chat:write`
  - Socket Mode 활성화 → App-Level Token 발급
  - 본인 user ID 확인 (Slack 프로필 → "Copy member ID")
- [ ] (Jiny 작업) `.env.example` 복사하여 `.env` 작성, 토큰/USER_ID 입력
- [ ] (Jiny 작업) `python3 -m venv .venv && source .venv/bin/activate && pip install -r requirements.txt`
- [ ] (Jiny 작업) `python3 watcher.py` 실행 → 봇에게 "ping" DM → "받았어요: ping" 회신 확인
- [ ] (Jiny 작업) 다른 동료 계정으로 봇에게 DM → 무시되는지 확인 (logs/dm/에도 기록되지 않음)
- [ ] (Jiny 작업) 같은 메시지 두 번 수신해도 한 번만 echo되는지 확인 (Slack 재연결 시 dedupe)

### 보안 가드 (Phase 1)
- [ ] `.env`가 `.gitignore`에 포함되어 있다 — Task 1.1에서 처리
- [ ] `.env.example`에는 자격증명 값 없음 — Task 1.1에서 처리
- [ ] watcher가 다른 사용자 DM을 무시한다 — Task 1.2 필터링 로직

---

## Phase 2 이후 (개요만, 상세 계획은 Phase 1 검증 후 작성)

- **Phase 2** — `runner.py` + `CLAUDE.md` 작성, watcher → runner 연결, README 요약 시나리오 검증.
- **Phase 3** — `db_runner.py` + 초기 쿼리 카탈로그 5~6개, PII 마스킹/LIMIT/TIMEOUT 강제, 감사 로그.
- **Phase 4** — runner 결과 파싱 → diff 요약 포맷으로 DM 회신.
- **Phase 5** — 통합 시나리오 (정산 누락 분석) + 보안 체크리스트 (SPEC §11) 전체 통과.

---

## Review (Phase 완료 시 채움)

- Phase 1 완료 일시: _
- 발견된 이슈 / 개선점: _
- 다음 Phase 진입 전 결정 필요 사항: _
