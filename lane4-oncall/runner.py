"""레인포 온콜 어시스턴트 — Claude Code 헤드리스 실행 래퍼.

watcher.py 가 DM 텍스트와 request_id 를 넘기면 `claude -p` 로 한 번 실행하고
JSON 출력에서 최종 응답(`result`) 을 추출하여 반환한다.

세션 관리 (thread follow-up):
- 첫 턴: Python 측에서 UUID4 생성 → `claude --session-id <uuid>` 로 실행.
  Claude 가 해당 UUID 로 세션 디스크 저장.
- 후속 턴: `claude --resume <same_uuid>` 로 재개. prompt 는 followup template 사용.
- watcher 가 (thread_ts → session_id) 매핑을 session_store 로 영속화.

파일 첨부:
- 매 요청마다 `logs/exports/<request_id>/` 디렉토리를 미리 생성한다.
- prompt template 의 `{export_dir}` 자리표시자에 절대 경로 주입.
- claude 종료 후 그 디렉토리의 top-level 파일 목록을 RunResult.exports 로 반환.
- watcher 가 Slack thread 에 files_upload_v2 로 첨부.

도구 정책:
- 화이트리스트 미지정 → 노트북에 설치된 모든 도구·MCP·스킬 사용 가능.
- `--dangerously-skip-permissions` 로 헤드리스 자동 승인.
- 안전 가드는 prompt 레벨(CLAUDE.md Runtime Rules) 에 위임.
"""

from __future__ import annotations

import json
import shutil
import subprocess
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parent
PROMPT_TEMPLATE = ROOT / "prompts" / "runner_prompt.txt"
PROMPT_FOLLOWUP_TEMPLATE = ROOT / "prompts" / "runner_followup_prompt.txt"
CLAUDE_LOG_DIR = ROOT / "logs" / "claude"
EXPORTS_ROOT = ROOT / "logs" / "exports"

MAX_TURNS = "20"
DEFAULT_TIMEOUT_SECONDS = 600


@dataclass
class RunResult:
    ok: bool
    result_text: str           # 성공 시 Claude 최종 응답, 실패 시 에러 메시지
    request_id: str
    duration_seconds: float
    exit_code: int
    log_path: Path
    session_id: str            # 첫 턴이면 새로 생성, 후속이면 입력값 그대로
    exports: list[Path] = field(default_factory=list)


def _build_prompt(
    template_path: Path,
    user_message: str,
    export_dir: Path,
    request_id: str,
) -> str:
    template = template_path.read_text(encoding="utf-8")
    return (
        template
        .replace("{user_message}", user_message)
        .replace("{export_dir}", str(export_dir))
        .replace("{request_id}", request_id)
    )


def _resolve_claude_bin() -> str:
    bin_path = shutil.which("claude")
    if not bin_path:
        raise FileNotFoundError(
            "claude CLI 를 찾을 수 없음. `which claude` 로 설치 확인 필요."
        )
    return bin_path


def _extract_result(stdout: str) -> str | None:
    """`--output-format json` 출력에서 최종 result 추출.

    Claude Code 헤드리스는 마지막에 `{"type": "result", ...}` JSON 한 객체를 출력.
    혹시 stream-json 형태로 줄 단위 JSON 이 섞여도 마지막 result 객체를 잡는다.
    """
    stripped = stdout.strip()
    if not stripped:
        return None

    # 1차: 전체가 단일 JSON 인지
    try:
        obj = json.loads(stripped)
        if isinstance(obj, dict) and obj.get("type") == "result":
            return obj.get("result") or obj.get("error") or json.dumps(obj, ensure_ascii=False)
        if isinstance(obj, dict) and "result" in obj:
            return str(obj["result"])
    except json.JSONDecodeError:
        pass

    # 2차: 줄 단위로 파싱하여 마지막 result 객체
    last_result: str | None = None
    for line in stripped.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            obj = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(obj, dict) and obj.get("type") == "result":
            last_result = obj.get("result") or last_result
    return last_result


def _list_exports(export_dir: Path) -> list[Path]:
    """export_dir 의 top-level 파일만 반환 (재귀 X). 정렬 보장."""
    if not export_dir.exists():
        return []
    return sorted(p for p in export_dir.iterdir() if p.is_file())


def run(
    user_message: str,
    request_id: str,
    *,
    session_id: str | None = None,
    resume: bool = False,
    timeout_seconds: int = DEFAULT_TIMEOUT_SECONDS,
) -> RunResult:
    """Claude Code 1회 호출.

    Args:
        session_id: None 이면 새 UUID 생성 (첫 턴). 값이 있으면 그 ID 로 세션 식별.
        resume: True 면 `--resume <session_id>` 로 후속 턴 진입. False 면 첫 턴
                (`--session-id <session_id>`).
    """
    CLAUDE_LOG_DIR.mkdir(parents=True, exist_ok=True)
    log_path = CLAUDE_LOG_DIR / f"{request_id}.log"

    if session_id is None:
        if resume:
            raise ValueError("resume=True 이려면 session_id 가 필요하다.")
        session_id = str(uuid.uuid4())

    export_dir = EXPORTS_ROOT / request_id
    export_dir.mkdir(parents=True, exist_ok=True)

    template_path = PROMPT_FOLLOWUP_TEMPLATE if resume else PROMPT_TEMPLATE
    prompt = _build_prompt(template_path, user_message, export_dir, request_id)
    started = time.monotonic()

    try:
        claude_bin = _resolve_claude_bin()
    except FileNotFoundError as exc:
        log_path.write_text(f"[runner] {exc}\n", encoding="utf-8")
        return RunResult(
            ok=False,
            result_text=str(exc),
            request_id=request_id,
            duration_seconds=0.0,
            exit_code=-1,
            log_path=log_path,
            session_id=session_id,
            exports=[],
        )

    cmd: list[str] = [claude_bin, "-p", prompt]
    if resume:
        cmd += ["--resume", session_id]
    else:
        cmd += ["--session-id", session_id]
    cmd += [
        "--dangerously-skip-permissions",
        "--output-format", "json",
        "--max-turns", MAX_TURNS,
    ]

    try:
        proc = subprocess.run(
            cmd,
            cwd=str(ROOT),
            capture_output=True,
            text=True,
            timeout=timeout_seconds,
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        elapsed = time.monotonic() - started
        log_path.write_text(
            f"[runner] TIMEOUT after {elapsed:.1f}s\n"
            f"[runner] session_id={session_id} resume={resume}\n"
            f"stdout(partial):\n{exc.stdout or ''}\n"
            f"stderr(partial):\n{exc.stderr or ''}\n",
            encoding="utf-8",
        )
        return RunResult(
            ok=False,
            result_text=f"timeout after {timeout_seconds}s",
            request_id=request_id,
            duration_seconds=elapsed,
            exit_code=-2,
            log_path=log_path,
            session_id=session_id,
            exports=_list_exports(export_dir),
        )

    elapsed = time.monotonic() - started

    # 로그에서 prompt 본문 제외 (긴 텍스트 + 토큰 노출 방지). cmd 만 sanitize.
    sanitized_cmd = [cmd[0], "-p", "<prompt>"] + cmd[3:]
    transcript = (
        f"[runner] request_id={request_id}\n"
        f"[runner] session_id={session_id} resume={resume}\n"
        f"[runner] export_dir={export_dir}\n"
        f"[runner] elapsed={elapsed:.2f}s exit={proc.returncode}\n"
        f"[runner] cmd={sanitized_cmd}\n"
        f"\n--- STDOUT ---\n{proc.stdout}\n"
        f"\n--- STDERR ---\n{proc.stderr}\n"
    )
    log_path.write_text(transcript, encoding="utf-8")

    exports = _list_exports(export_dir)

    if proc.returncode != 0:
        return RunResult(
            ok=False,
            result_text=f"claude exit={proc.returncode}: {proc.stderr.strip()[:500]}",
            request_id=request_id,
            duration_seconds=elapsed,
            exit_code=proc.returncode,
            log_path=log_path,
            session_id=session_id,
            exports=exports,
        )

    extracted = _extract_result(proc.stdout)
    if not extracted:
        return RunResult(
            ok=False,
            result_text="claude 응답에서 result 를 찾지 못함. log 확인 필요.",
            request_id=request_id,
            duration_seconds=elapsed,
            exit_code=proc.returncode,
            log_path=log_path,
            session_id=session_id,
            exports=exports,
        )

    return RunResult(
        ok=True,
        result_text=extracted.strip(),
        request_id=request_id,
        duration_seconds=elapsed,
        exit_code=proc.returncode,
        log_path=log_path,
        session_id=session_id,
        exports=exports,
    )


if __name__ == "__main__":
    # 수동 검증용 CLI:  python3 runner.py "메시지" [session_id]
    import sys
    msg = sys.argv[1] if len(sys.argv) > 1 else "repos/dispatch-api/README.md 요약해줘"
    sid = sys.argv[2] if len(sys.argv) > 2 else None
    rid = time.strftime("%Y%m%d-%H%M%S") + "-manual"
    res = run(msg, rid, session_id=sid, resume=bool(sid))
    print(
        f"ok={res.ok} elapsed={res.duration_seconds:.1f}s log={res.log_path} "
        f"session_id={res.session_id} exports={[p.name for p in res.exports]}"
    )
    print("--- result ---")
    print(res.result_text)
