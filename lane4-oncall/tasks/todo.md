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

## Phase 2 — Claude Code 헤드리스 연결 (현재 작업 범위)

**완료 기준:** 휴대폰에서 봇에게 "repos/dispatch-api/README.md 요약해줘" DM → Claude 가 README 읽고 요약을 DM 으로 회신.

**핵심 결정:**
- 기존 CLAUDE.md (개발 워크플로우 규칙) 는 유지하고, SPEC §6.4 의 헤드리스 Claude 행동 규칙(Runtime Rules) 을 **하단에 별도 섹션으로 추가**. 동일 파일을 dev-time / headless 양쪽이 공유한다.
- Phase 2 에선 `db_runner.py` 없으므로 `--allowedTools` 에 `Bash` 미포함. Phase 3 에서 `Bash(python3 db_runner.py:*)` 추가.
- 동시성 1 (SPEC §14). `queue.Queue` + 단일 worker thread. DM 도착 → 즉시 ack → worker 가 순차 처리.
- Claude 호출은 `subprocess.run(["claude", "-p", ..., "--output-format", "json", "--max-turns", "20"], cwd=ROOT)`. stdout 의 JSON 마지막 메시지에서 `result` 추출.
- 검증용으로 `repos/dispatch-api/` 가 없을 수 있으므로 더미 `repos/dispatch-api/README.md` 작성 (Phase 2 한정 임시 데이터, 실제 link 는 Jiny 가 추후 연결).

### Task 2.1: CLAUDE.md 에 Runtime Rules 섹션 추가
**Files:**
- Modify: `CLAUDE.md` (append)

- [ ] SPEC §6.4 의 "너의 역할 / 운영 원칙 / 워크플로우 / 모르면 멈춘다 / 절대 하지 말 것" 을 `## Runtime Rules (Headless Mode)` 아래에 그대로 추가. 한국어 유지.
- [ ] 헤드리스 Claude 가 즉시 인식하도록 출력 포맷(진단 / 수정한 파일 / 추가 조치 필요) 도 함께 명시.

### Task 2.2: prompt template 정의
**Files:**
- Create: `prompts/runner_prompt.txt`

- [ ] SPEC §6.2 의 프롬프트 그대로. `{user_message}` 자리표시자 포함.
- [ ] runner.py 가 파일을 로드해서 `format(user_message=...)` 으로 치환.

### Task 2.3: runner.py 구현
**Files:**
- Create: `runner.py`

- [ ] `run(user_message: str, request_id: str) -> dict` API.
- [ ] `subprocess.run` 으로 `claude -p <prompt>` 실행:
  - `--allowedTools "Read,Edit,Write,Grep,Glob"` (Phase 2 한정, Bash 제외)
  - `--output-format json`
  - `--max-turns 20`
  - cwd=ROOT, timeout=원하는 만큼 (기본 600s)
- [ ] stdout 전체를 `logs/claude/{request_id}.log` 에 저장.
- [ ] stdout 마지막 줄(JSON) 파싱하여 `result` 필드 반환. 파싱 실패 시 raw 출력 + 에러 메시지 반환.
- [ ] 실행 시간/exit code/turns 도 로그에 함께 기록.

### Task 2.4: watcher.py 수정 — runner 연동 + 큐잉 + self-DM 필터
**Files:**
- Modify: `watcher.py`

- [x] `_handle_event` 에서 echo 제거.
- [x] DM 수신 시:
  1. `request_id = ts + 짧은 hash` 생성
  2. 즉시 ack 회신: "받았어요. 작업 시작합니다 (요청ID: {request_id}, 큐 대기: N)"
  3. `(channel, text, request_id)` 를 `queue.Queue` 에 push
- [x] 별도 daemon thread 의 worker:
  - queue 에서 하나씩 꺼냄 → `runner.run(text, request_id)` 호출
  - 성공 시 결과 텍스트를 채널에 post (3500자 초과면 잘라서 안내)
  - 실패 시 "[{request_id}] 실패\n\n{err}" 회신
- [x] worker 는 `main()` 에서 시작.

### Task 2.4.1: self-DM 전용 필터 (정책 결정 (A))
- [x] 시작 시 `conversations.open(users=Jiny)` 로 self-DM 채널 ID 확보 → 그 채널만 통과.
- [x] `client_msg_id` 존재 여부로 사람 입력 여부 1차 판별 (Slack 공식 클라이언트만 부착, API 회신은 미부착 → echo 루프 자동 차단).
- [x] watcher 가 chat_postMessage 로 보낸 메시지의 `ts` 를 `self_posted_ts` 에 기록 → 동일 ts 이벤트 무시 (안전망).
- [x] 기존 `subtype`, `bot_id`, `user`, `channel_type` 검사 유지.

### Task 2.5: 검증 데이터
**Files:**
- Create: `repos/dispatch-api/README.md` (Phase 2 임시 더미)

- [ ] Phase 2 검증용 더미 README. 실제 dispatch-api 가 connect 되면 덮어쓰여도 무관 (심볼릭 링크 시 dummy 가 사라지지 않게 directory 자체를 link 하지 않으려면 Jiny 가 정하도록 안내).
- [ ] 더미 내용: dispatch-api 의 가상 개요(배차 API, 주요 엔드포인트, 폴더 구조 3~4줄). 요약이 가능한 최소한의 본문.

### Task 2.6: 검증 (Jiny 작업)
- [ ] watcher 실행 (`python3 watcher.py`)
- [ ] 휴대폰에서 봇에게 "repos/dispatch-api/README.md 요약해줘" DM
- [ ] 봇이 즉시 ack 회신 후, 잠시 뒤 README 요약 텍스트 회신
- [ ] `logs/claude/{request_id}.log` 에 transcript 기록 확인
- [ ] prod URL `curl` 시도하라고 DM 으로 요청 시 Claude 가 거부하는지 확인 (Bash 미허용)
- [ ] `git status` 실행하라고 요청 시 거부 확인

---

## Phase 3 — 쿼리 카탈로그 (현재 작업 범위)

**완료 기준 (SPEC §10):** `python3 db_runner.py run trips_by_id --param trip_id=xxx` 동작, PII 마스킹된 결과 JSON 출력. runner 의 `--allowedTools` 에 `Bash(python3 db_runner.py:*)` 화이트리스트 추가.

**핵심 결정/가정:**
- DB 스키마는 아직 실제 prod 와 검증 불가 → SPEC §9 의 예시 컬럼(`trips`, `settlements`, `drivers`) 기반으로 plausible 한 SQL 작성. 실 prod 적용 시 Jiny 가 컬럼명 보정.
- PII 마스킹 dispatch: `pii_columns` 메타데이터 컬럼명의 접미사로 타입 추론 (`*_phone` → phone, `*_email` → email, `*_name` → name, 그 외 → 일반 마스킹).
- LIMIT 강제: 정규식으로 끝부분 `LIMIT N` 탐지하여 `min(N, QUERY_MAX_ROWS)` 로 치환, 없으면 append.
- TIMEOUT 강제: 연결 후 `SET SESSION MAX_EXECUTION_TIME = QUERY_TIMEOUT_SECONDS * 1000` 선실행.
- `list` / `describe` 는 DB 미접속 동작. `run` 만 실 DB 필요.
- DB 연결은 매 `run` 호출마다 새로 (PoC).
- 감사 로그 `logs/queries/{ts}-{query_name}.json` 에 메타만 기록. **행 데이터(=PII 가능) 미기록**.

### Task 3.1: 쿼리 카탈로그 메타 포맷 + 초기 6종
**Files:**
- Create: `queries/README.md`
- Create: `queries/trips_recent.sql`
- Create: `queries/trips_by_id.sql`
- Create: `queries/trips_failed_recent.sql`
- Create: `queries/settlements_pending.sql`
- Create: `queries/drivers_active.sql`
- Create: `queries/payment_failures_recent.sql`

- [ ] `queries/README.md` — 메타데이터 포맷, 작성 규칙, Jiny 만 추가 가능 명시.
- [ ] 각 .sql 상단 메타 주석:
  ```
  -- name: <ascii_lowercase>
  -- description: <한 줄>
  -- params: name (type, default V|required), ...
  -- pii_columns: col1, col2 (없으면 "(none)")
  ```
- [ ] 본문은 `:param_name` placeholder. db_runner 가 `%(name)s` 로 변환.
- [ ] 6종 모두 prepared statement, WHERE 조건, LIMIT 명시.

### Task 3.2: db_runner.py 구현
**Files:**
- Create: `db_runner.py`

- [ ] CLI: `list` / `describe <name>` / `run <name> [--param k=v ...]`
- [ ] `queries/*.sql` 메타 파싱.
- [ ] `run`:
  - 파라미터 검증 (required 누락 거부, int/string 캐스팅)
  - LIMIT 자동 부착/축소
  - mysql.connector 로 read-only 접속, `SET SESSION MAX_EXECUTION_TIME` 적용
  - prepared statement 실행
  - PII 마스킹 (컬럼명 접미사 dispatch)
  - JSON stdout `{ok, query, params, row_count, duration_ms, columns, rows}`
- [ ] `list` → 메타 JSON 배열 (DB 미접속).
- [ ] `describe <name>` → 단일 메타 + sql 본문 (DB 미접속).
- [ ] `logs/queries/` 감사 로그(메타만).
- [ ] 카탈로그 외 호출 거부, 외부 SQL 인터페이스 미노출.

### Task 3.3: PII 마스킹 단위 검증
- [ ] phone: `010-1234-5678` → `010-****-5678`
- [ ] email: `jiny@lane4.ai` → `j***@lane4.ai`
- [ ] name: `김지영` → `김**`, `John Doe` → `J***`
- [ ] None / 빈 문자열은 그대로

### Task 3.4: runner.py 도구 정책 — 전체 개방 (Jiny 결정)
**Files:**
- Modify: `runner.py`
- Modify: `CLAUDE.md` (Runtime Rules 강화)
- Modify: `prompts/runner_prompt.txt` (가드 문구 강화)

**결정:** 화이트리스트 방식 폐기. 노트북에 설치된 모든 도구·MCP·스킬 사용 가능
하도록 개방. 안전은 prompt 레벨(CLAUDE.md Runtime Rules) 에 위임.

**근거:** 대부분의 MCP/스킬이 read-only 성격. 코드 수정도 git 금지 가드로
사람이 검토·커밋하는 흐름이 유지됨. 카탈로그 부족 시 `lane4-mysql` MCP SELECT
fallback, `lane4-issue`/`lane4-firebase` 등 Lane4 도메인 스킬 활용 가능.

**위험 / 보완:**
- `lane4-mysql` MCP 가 INSERT/UPDATE/DELETE 가능 → CLAUDE.md 에서 명시 금지
- `mcp__plugin_vercel_*` 배포 가능 → 명시 금지
- `mcp__playwright__browser_run_code_unsafe` 등 prod 사이트 자동조작 가능 → 명시 금지
- `lane4-redis` SET/DEL → 명시 금지
- DB 카탈로그 우선 원칙 유지 (PII 마스킹·감사 로그가 자동 적용되므로)

- [x] `--allowedTools` 제거, `--dangerously-skip-permissions` 추가.
- [x] runner.py docstring 갱신.
- [x] CLAUDE.md Runtime Rules 의 "운영 원칙" 을 "쓰기·외부 영향 금지" 중심으로 재작성.
- [x] prompt template 에 위험 도구별 금지 문구 추가.

### Task 3.5: 검증 (Jiny 작업)
- [ ] DBA 에 read-only 계정(`claude_readonly`) 발급 요청 (SPEC §8).
- [ ] `.env` 에 `DB_RO_*` 채움.
- [ ] `python3 db_runner.py list` → 6종 메타 JSON.
- [ ] `python3 db_runner.py describe trips_by_id` → 단일 메타 + SQL.
- [ ] `python3 db_runner.py run trips_by_id --param trip_id=<실데이터>` → 마스킹 JSON.
- [ ] `logs/queries/` 감사 로그 생성, 행 데이터 미포함 확인.
- [ ] 카탈로그 외 쿼리 호출 거부.
- [ ] read-only 계정 INSERT/UPDATE/DELETE 거부 확인.

### Task 3.6: watcher 통합 검증
- [ ] self-DM "trips_by_id 쿼리로 trip ID xxx 조회해줘" → Claude 가 db_runner 호출 → 마스킹 결과 회신.
- [ ] Claude 가 임의 SQL/`mysql -e` 시도 시 차단 확인.

---

## Phase 4 이후 (개요만)

- **Phase 4** — runner 결과 파싱 → diff 요약 포맷으로 DM 회신 (코드 수정 시나리오).
- **Phase 5** — 통합 시나리오 (정산 누락 분석) + 보안 체크리스트 (SPEC §11) 전체 통과.

---

## Phase 6 — Thread follow-up + 파일 첨부 (현재 작업 범위)

**완료 기준:**
1. self-DM 의 thread 안에서 후속 메시지 보내면 같은 Claude 세션으로 이어진다 ("방금 그 trip의 driver는?" 류).
2. "배차 내역 엑셀로 뽑아줘" → catalog 쿼리 실행 → xlsx 파일이 thread 회신에 첨부된다.
3. Claude 가 임의로 `logs/exports/<rid>/*` 에 파일 작성해도 자동 첨부된다.
4. 24시간 경과한 thread 는 새 세션으로 시작.

**핵심 결정:**
- 세션 식별: Python 측에서 UUID4 사전 생성 → `claude --session-id <uuid>` 로 첫 턴 실행, `--resume <uuid>` 로 후속 턴.
  Claude 의 출력 파싱 의존 없음.
- 세션 키: Slack `event.thread_ts` 가 있으면 그 값, 없으면 `event.ts` (top-level 새 메시지 → 본인 ts 가 곧 thread anchor).
- 회신 시 `chat_postMessage(thread_ts=<key>)` 로 thread 안에 답변. → 다음 메시지가 자동으로 thread reply 가 됨.
- 세션 스토어: `logs/sessions.json` (단일 worker → 동시 쓰기 없음).
  Schema: `{ "<thread_ts>": { "session_id": "<uuid>", "channel": "...", "last_at": "ISO8601", "request_ids": [...] } }`.
  TTL 24h: `last_at` 기준. 만료 시 entry 삭제 후 새 세션.
- 파일 업로드 디렉토리: `logs/exports/<request_id>/`. 매 요청마다 runner 가 생성, prompt 에 경로 주입. claude 종료 후 worker 가 dir scan → 모두 업로드.
- 파일 형식: xlsx (openpyxl). csv/json 은 보류. 단 ad-hoc 으로 Claude 가 dir 에 다른 형식 파일 만들면 그대로 업로드 (제한 X).
- 안전 가드:
  - 업로드 파일 개수 최대 10개, 단일 파일 최대 25MB (Slack 기본 제한 50MB 보다 보수적).
  - export dir 외 경로는 업로드 X.
  - DB 행 데이터의 PII 는 db_runner 가 export 시점에 마스킹 (이미 적용되는 마스킹 그대로 xlsx 에 기록).

### Task 6.1: Slack scope 추가 안내 (Jiny 작업)
- [ ] Slack 앱 OAuth & Permissions → User Token Scopes 에 `files:write` 추가.
- [ ] 재설치(Reinstall) 후 새 `xoxp-` 토큰을 `.env` 에 갱신.
- [ ] (선택) 권장 scope: `files:read` — 본인 첨부 메시지를 watcher 가 읽을 일은 현재 없음. 보류.

### Task 6.2: 세션 스토어 모듈 ✅
**Files:**
- Create: `session_store.py`

요구사항:
- [x] `load() -> dict[str, dict]` — `logs/sessions.json` 읽기. 없거나 깨졌으면 빈 dict.
- [x] `save(data: dict)` — atomic write (`tempfile + rename`).
- [x] `get_active(thread_ts: str, ttl_seconds: int = 86400) -> dict | None` — 만료된 entry 는 None.
- [x] `set_active(thread_ts: str, *, session_id: str, channel: str, request_id: str)` — last_at 갱신, request_ids append (최근 20개만 유지).
- [x] `purge_expired(ttl_seconds: int = 86400)` — 만료 entry 정리. watcher 시작 시 1회 호출.
- [x] thread-safe: `threading.Lock` (worker 1 thread 라 사실상 불필요하지만 방어적).

### Task 6.3: runner.py — session 관리 + export dir ✅
**Files:**
- Modify: `runner.py`
- Create: `prompts/runner_followup_prompt.txt`

요구사항:
- [x] `RunResult` 에 `session_id: str`, `exports: list[Path]` 필드 추가.
- [x] `run(user_message, request_id, *, session_id: str | None = None, resume: bool = False)`:
  - `session_id is None` → `uuid.uuid4()` 생성 → `--session-id <uuid>` 로 실행.
  - `resume=True` → `--resume <session_id>` 로 실행. 이때 prompt 는 followup template 사용.
  - 양쪽 모두 export_dir = `logs/exports/<request_id>/` 미리 생성 후 prompt 의 `{export_dir}` 자리표시자에 주입.
- [x] 종료 후 export_dir 안의 파일 목록(top-level 만, 재귀 X) 을 RunResult.exports 에 담아 반환.
- [x] 기존 prompt template 에 `{export_dir}` 추가:
  ```
  [출력 파일]
  파일로 회신할 게 있으면 다음 디렉토리에만 저장한다 (자동으로 Slack 에 첨부됨):
    {export_dir}
  - DB 결과를 엑셀/CSV 로 보낼 땐 가능하면 db_runner 의 --export 옵션 사용:
      python3 db_runner.py run <name> --param k=v --export xlsx --out {export_dir}/<filename>.xlsx
  - 자유 형식 파일도 이 디렉토리에 저장하면 그대로 첨부된다.
  - 다른 경로에 작성한 파일은 첨부되지 않는다.
  ```
- [x] `prompts/runner_followup_prompt.txt` — Runtime Rules 재설명 없이 새 요청만 + export_dir 안내. 첫 줄에
  `[Jiny 후속 요청 — 이전 대화 컨텍스트 그대로 유지]`.

### Task 6.4: watcher.py — thread 인지 + 파일 업로드 ✅
**Files:**
- Modify: `watcher.py`

요구사항:
- [x] `WorkItem` 에 `thread_ts: str` 추가.
- [x] `_handle_event`:
  - `event.thread_ts or event.ts` 로 thread key 산출.
  - 즉시 ack 회신 시 `thread_ts=key` 부여 → 사용자가 thread 안에서 답변하도록 유도.
  - WorkItem 에 thread_ts 포함.
- [x] worker 시작 시 `session_store.purge_expired()` 1회 호출.
- [x] worker:
  1. `entry = session_store.get_active(thread_ts)`
  2. `if entry`: `runner.run(text, rid, session_id=entry["session_id"], resume=True)`
     `else`: `sid = None; runner.run(text, rid)` (uuid 는 runner 내부 생성)
  3. ok 이면 `session_store.set_active(thread_ts, session_id=..., channel=..., request_id=rid)`
- [x] `_post_message` / `_post_result` 에 `thread_ts` 인자 추가, `chat_postMessage(thread_ts=...)` 로 회신.
- [x] 신규 함수 `_upload_files(ctx, channel, request_id, paths, thread_ts)`:
  - 각 path 에 대해 size 체크 (>25MB 면 skip + 사용자에게 안내 텍스트로 회신).
  - 최대 10개 까지만. 초과분은 skip + 안내.
  - `ctx.web.files_upload_v2(channel=channel, file=str(path), filename=path.name, thread_ts=thread_ts, initial_comment=f"[{request_id}] {path.name}")`.
  - 업로드 ts 도 self_posted_ts 에 기록 (echo 안전망).
  - 실패 시 stderr 로깅 + 사용자에게 "{path.name} 업로드 실패: {err}" 회신.
- [x] worker 의 응답 회신 흐름:
  1. 텍스트 result 회신 (thread_ts).
  2. exports 가 있으면 `_upload_files` 호출.

### Task 6.5: db_runner.py — xlsx export ✅
**Files:**
- Modify: `db_runner.py`
- Modify: `requirements.txt` (`openpyxl>=3.1.2` 추가)

요구사항:
- [x] `cmd_run` 에 `--export xlsx --out <path>` 플래그.
  - `--export` 미지정: 기존 동작 (JSON stdout + rows).
  - `--export xlsx`: `--out` 필수. PII 마스킹은 그대로 적용한 뒤 xlsx 로 저장. stdout 에는 `{ok, query, params, row_count, duration_ms, columns, exported}` JSON (rows 는 생략하여 응답 비대화 방지).
- [x] 신규 함수 `_write_xlsx(path, sheet_name, columns, rows)`:
  - openpyxl Workbook → sheet name = query name (영문 31자 제한, 안전 변환).
  - 헤더 행: bold.
  - 셀 값: `_to_excel_cell(value)` — datetime/date 그대로(엑셀이 인식), Decimal → float, bytes → str, None → "".
  - `path.parent.mkdir(parents=True, exist_ok=True)` 보장.
- [x] `--out` 경로는 `ROOT/logs/exports/` 하위만 허용 (path traversal 차단). 그 외 경로면 거부 + 에러.
- [x] 감사 로그(`logs/queries/`) 에 `exported` 필드 추가.
- [x] `--export` 가 미지원 값일 때 명확한 에러 (argparse choices + 명시 체크).

### Task 6.6: prompt 가드 보강 ✅
**Files:**
- Modify: `prompts/runner_prompt.txt`
- Modify: `CLAUDE.md` (Runtime Rules — 출력 파일 정책 한 줄 추가)

- [x] 출력 파일 안내 (Task 6.3 의 `[출력 파일]` 블록) 를 runner_prompt.txt 에 삽입.
- [x] CLAUDE.md Runtime Rules 의 "운영 원칙" 에 다음 한 줄 추가:
  > 8. **파일 첨부는 `logs/exports/<request_id>/` 안에서만**. 그 외 경로 작성 파일은 회신되지 않는다. xlsx 등 DB 결과는 db_runner 의 `--export` 우선.

### Task 6.7: 검증 (Jiny 작업)
- [ ] watcher 재기동 후 self-DM "ping" → 회신이 thread 로 들어옴 확인.
- [ ] 같은 thread 에서 "방금 인사한 거 한국어로 다시 해줘" → 이전 컨텍스트 유지된 응답.
- [ ] thread 외 새 top-level DM → 새 세션으로 시작 (이전 컨텍스트 모름).
- [ ] `logs/sessions.json` 내용 확인 (thread_ts → session_id 매핑).
- [ ] 24시간 후 같은 thread → 새 세션으로 시작 (또는 임시로 TTL 짧게 두고 검증).
- [ ] "trips_recent 최근 60분 엑셀로 뽑아줘" → xlsx 첨부 도착, PII 마스킹 확인, 행 수 일치.
- [ ] Claude 가 ad-hoc 으로 logs/exports/<rid>/notes.md 작성 → 그것도 첨부됨.
- [ ] 25MB 초과 / 11개 초과 케이스 안내 메시지 확인.
- [ ] export dir 외 경로(`/tmp/foo.xlsx`) 작성 시 첨부 X.

### 보안/안정성 체크
- [ ] xlsx export 결과의 PII 컬럼이 마스킹되어 있다 (db_runner mask_rows 적용 후 write).
- [ ] `--out` 이 `logs/exports/` 밖이면 거부.
- [ ] 파일 업로드 ts 가 self_posted_ts 에 기록되어 echo 루프 차단.
- [ ] sessions.json atomic write — 중간에 종료돼도 깨지지 않음.
- [ ] resume 시 이전 세션의 도구 권한이 그대로 유효한지 (Claude 측 동작) — Phase 6 검증에서 확인.

---

## Phase 7 — 코드 수정 → diff 회신 → OK/피드백 → develop 푸시 루프 (현재)

**완료 기준:**
1. self-DM "lane4-driver-api 의 X 함수에 null check 추가해줘" → Claude 가
   IdeaProjects/lane4-driver-api 에서 develop 최신화 → 수정 → diff 패치 첨부 +
   "OK / 피드백 회신 주세요" 안내.
2. thread 안에서 "ok" / "오케이" / "👍" → patch_runner apply 가 commit + push origin develop
   실행 → 결과(SHA, push 상태) 회신.
3. thread 안에서 텍스트 피드백("여기 try-catch 빼고") → 재수정 + 새 diff 첨부.
4. 변경 5파일·300 LOC 초과면 거부, 사용자가 "force OK" 같은 명시적 옵트인 시에만 진행.
5. 레포에 npm `lint`/`build` script 있으면 실행 후 통과해야 push.

**핵심 결정 (Jiny 컨펌 완료):**
- 작업 디렉토리: `/Users/ojieun/IdeaProjects/lane4-*` 직접 사용 (퇴근 후 위주, 충돌 위험 낮음).
- 푸시 방식: develop branch 에 직접 commit + push (회사가 PR 미사용).
- 안전 가드: 파일 ≤ 5 / LOC ≤ 300, 초과 시 `--force-large` 명시 필요.
- 사전 검사: package.json 의 `lint`/`build` 가 있으면 자동 실행, 실패 시 push 차단.
- git 직접 호출은 여전히 금지. **`patch_runner.py` 만 유일한 git entrypoint**.

### Task 7.1: patch_runner.py 작성 ✅
**Files:**
- Create: `patch_runner.py`

서브커맨드:
- [x] `prepare --repo <name>`:
  - `~/IdeaProjects/lane4-<name>` 경로 검증 (정규식 `^lane4-[a-z0-9][a-z0-9-]*$`).
  - `git status --porcelain` 비어있어야 함. 더러우면 거부 + 안내.
  - `git fetch origin develop` → `git checkout develop` → `git pull --ff-only origin develop`.
  - stdout: `{ok, repo_path, branch, head_sha, head_message}`.
- [x] `diff --repo <name> --rid <rid>`:
  - `git add -N .` 후 `git diff` → `logs/exports/<rid>/<repo>.patch` 저장.
  - shortstat 파싱 (files_changed, insertions, deletions).
  - stdout: `{ok, files, files_changed, insertions, deletions, patch_path, summary}`.
- [x] `apply --repo <name> --rid <rid> --message <msg> [--force-large]`:
  - 현재 branch == develop 검증.
  - 가드: 파일 ≤ 5, LOC(insertions+deletions) ≤ 300, 초과 시 `--force-large` 없으면 거부.
  - npm scripts 검출 후 lint/build 있으면 실행, 실패 시 거부.
  - `git add -A` → `git commit -m <msg>` → `git push origin develop`.
  - stdout: `{ok, commit_sha, files_changed, insertions, deletions, checks, push_stdout}`.
- [x] `status --repo <name>`: 디버그용 dirty/branch/sha 조회.
- [x] `LANE4_TARGET_BRANCH` 환경변수로 브랜치명 override (default `develop`).
- [x] `IDEAPROJECTS_DIR` 환경변수로 작업 사본 위치 override (default `~/IdeaProjects`).

### Task 7.2: CLAUDE.md Runtime Rules 갱신 ✅
- [x] 운영 원칙 #2 "git 일체 금지" → "git 직접 호출 금지. 단 `python3 patch_runner.py`
  를 통한 prepare/diff/apply 만 예외".
- [x] 운영 원칙 #4 코드 수정 디렉토리 → "기본 `repos/` 또는 `~/IdeaProjects/lane4-*`".
- [x] 새 워크플로우 항목 추가: 코드 수정 요청 시 prepare → Edit → diff → 컨펌 대기 →
  OK/피드백 응답에 따라 apply or 재수정.
- [x] 출력 포맷에 "## 다음 액션" 섹션 추가 (OK 대기 / push 완료 / 추가 피드백 필요).

### Task 7.3: prompts 갱신 ✅
**Files:**
- Modify: `prompts/runner_prompt.txt`
- Modify: `prompts/runner_followup_prompt.txt`
- Modify: `runner.py` (`{request_id}` 자리표시자 치환 추가)

- [x] `runner_prompt.txt`:
  - "코드 수정 요청 시 워크플로우" 블록 추가 (prepare → edit → diff → 컨펌 대기).
  - patch_runner.py 사용법 예시 (subcommand 별 1줄).
  - 출력 포맷에 "## 다음 액션" 추가.
- [x] `runner_followup_prompt.txt`:
  - 후속 메시지 분기:
    - 동의 표현(ok/오케이/👍/네 등) → `patch_runner.py apply` 실행 + 결과 회신.
    - 피드백 텍스트 → 추가 Edit → `patch_runner.py diff` 다시 → 컨펌 재요청.
    - 큰 변경 force 의사 표현 ("그래도 진행", "force OK") → `--force-large` 추가.
  - 동일 출력 포맷 유지.
- [x] `runner.py._build_prompt` 가 `{request_id}` 자리표시자를 치환하도록 인자 추가.

### Task 7.4: 검증 (Jiny 작업)
- [ ] watcher 재기동 후 self-DM "lane4-{some-repo} 의 README 끝에 한 줄 추가해줘"
  → diff 패치 첨부 + 컨펌 대기 안내 도착.
- [ ] thread 안에서 "ok" → push 결과 회신, GitHub 에서 develop HEAD 업데이트 확인.
- [ ] 새 thread 에서 6파일 이상 수정 요청 → 거부 메시지 도착, "force OK" 추가 시 push.
- [ ] lint 가 실패하는 변경 만들기 → push 차단되고 lint 출력 회신.
- [ ] thread 안 피드백 ("여기 한 줄 더") → 새 diff 도착, 다시 OK 시 추가 commit push.

### 보안/안정성 체크
- [ ] 레포 이름 정규식 외부 입력 거부 (path traversal 차단).
- [ ] develop 외 branch 에서 apply 거부.
- [ ] dirty working tree 상태에서 prepare 거부 (사용자 작업 보호).
- [ ] `--force-large` 없이 한계 초과 시 거부.
- [ ] lint/build 실패 시 commit/push 모두 차단.

---

## Review (Phase 완료 시 채움)

- Phase 1 완료 일시: _
- 발견된 이슈 / 개선점: _
- 다음 Phase 진입 전 결정 필요 사항: _
