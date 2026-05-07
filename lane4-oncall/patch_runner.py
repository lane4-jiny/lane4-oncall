"""레인포 온콜 어시스턴트 — patch_runner.

Claude 가 IdeaProjects/lane4-* 레포에서 코드 수정 후 develop 으로 commit + push 하기 위한
**유일한 git entrypoint**. CLAUDE.md Runtime Rules 의 'git 직접 호출 금지' 룰의 예외이며,
직접 git 명령을 실행하지 않고 반드시 이 모듈을 거친다.

Subcommands
-----------
prepare --repo <name>
    `~/IdeaProjects/lane4-<name>` 을 develop 최신 상태로 정렬. uncommitted 변경이 있으면
    거부 (사용자가 직접 정리하도록).

diff --repo <name> --rid <rid>
    현재 working tree vs HEAD diff 를 `logs/exports/<rid>/<repo>.patch` 로 저장하고,
    shortstat 결과(files_changed/insertions/deletions) 를 stdout 으로 반환.

apply --repo <name> --rid <rid> --message <msg> [--force-large]
    가드 통과 시 add → commit → push origin develop. 가드:
      - 현재 branch 가 develop 이어야 함
      - 변경 파일 ≤ 5 / LOC ≤ 300 (초과 시 --force-large 필수)
      - package.json 의 lint/build script 가 있으면 실행 후 통과 필수

status --repo <name>
    디버그용. 현재 branch, HEAD SHA, dirty 여부 조회.

모든 출력은 stdout 에 JSON 1라인. 실패 시 exit code != 0 + JSON `{ok: false, error: ...}`.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
DEFAULT_IDEA_DIR = Path(
    os.environ.get("IDEAPROJECTS_DIR", str(Path.home() / "IdeaProjects"))
).resolve()
EXPORTS_ROOT = ROOT / "logs" / "exports"

REPO_NAME_RE = re.compile(r"^lane4-[a-z0-9][a-z0-9-]*$")
# 회사 컨벤션상 기본 develop. 레포별로 master/main 인 경우 .env 의 LANE4_TARGET_BRANCH 로 override.
TARGET_BRANCH = os.environ.get("LANE4_TARGET_BRANCH", "develop")

MAX_FILES_DEFAULT = 5
MAX_LOC_DEFAULT = 300

GIT_TIMEOUT = 180
PUSH_TIMEOUT = 120
CHECK_TIMEOUT = 600


def _emit(payload: dict, *, ok: bool) -> None:
    out = {"ok": ok, **payload}
    print(json.dumps(out, ensure_ascii=False))
    sys.exit(0 if ok else 1)


def _err(msg: str, **extra) -> None:
    _emit({"error": msg, **extra}, ok=False)


def _ok(payload: dict) -> None:
    _emit(payload, ok=True)


def _resolve_repo(repo: str) -> Path:
    if not REPO_NAME_RE.match(repo):
        _err(
            f"invalid repo name: {repo!r} (must match ^lane4-[a-z0-9][a-z0-9-]*$)"
        )
    path = (DEFAULT_IDEA_DIR / repo).resolve()
    # path traversal 차단: resolve 후에도 IDEA_DIR 직속이어야 함
    if path.parent != DEFAULT_IDEA_DIR:
        _err(f"repo path escaped IDEAPROJECTS_DIR: {path}")
    if not path.is_dir():
        _err(f"repo not found: {path}")
    if not (path / ".git").exists():
        _err(f"not a git repo: {path}")
    return path


def _git(
    args: list[str],
    *,
    cwd: Path,
    check: bool = True,
    timeout: int = GIT_TIMEOUT,
) -> subprocess.CompletedProcess:
    cmd = ["git", *args]
    proc = subprocess.run(
        cmd,
        cwd=str(cwd),
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
    )
    if check and proc.returncode != 0:
        _err(
            f"git failed: {' '.join(cmd)}",
            cwd=str(cwd),
            exit_code=proc.returncode,
            stdout=proc.stdout[-2000:],
            stderr=proc.stderr[-2000:],
        )
    return proc


def _parse_shortstat(text: str) -> tuple[int, int, int]:
    """'3 files changed, 42 insertions(+), 8 deletions(-)' 파싱."""
    files = re.search(r"(\d+) files? changed", text)
    ins = re.search(r"(\d+) insertions?\(\+\)", text)
    dels = re.search(r"(\d+) deletions?\(-\)", text)
    return (
        int(files.group(1)) if files else 0,
        int(ins.group(1)) if ins else 0,
        int(dels.group(1)) if dels else 0,
    )


def _detect_npm_scripts(repo_path: Path) -> dict:
    pkg = repo_path / "package.json"
    if not pkg.exists():
        return {}
    try:
        data = json.loads(pkg.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return {}
    scripts = data.get("scripts")
    return scripts if isinstance(scripts, dict) else {}


def _run_check(name: str, cmd: list[str], cwd: Path) -> dict:
    try:
        proc = subprocess.run(
            cmd,
            cwd=str(cwd),
            capture_output=True,
            text=True,
            timeout=CHECK_TIMEOUT,
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        return {
            "name": name,
            "cmd": " ".join(cmd),
            "ok": False,
            "exit_code": -1,
            "stdout_tail": (exc.stdout or "")[-2000:],
            "stderr_tail": f"timeout after {CHECK_TIMEOUT}s",
        }
    return {
        "name": name,
        "cmd": " ".join(cmd),
        "ok": proc.returncode == 0,
        "exit_code": proc.returncode,
        "stdout_tail": proc.stdout[-2000:],
        "stderr_tail": proc.stderr[-2000:],
    }


def cmd_prepare(args: argparse.Namespace) -> None:
    repo_path = _resolve_repo(args.repo)

    porcelain = _git(["status", "--porcelain"], cwd=repo_path)
    if porcelain.stdout.strip():
        _err(
            "working tree has uncommitted changes — 사용자가 직접 정리 후 다시 시도",
            repo=str(repo_path),
            status=porcelain.stdout[:2000],
        )

    _git(["fetch", "origin", TARGET_BRANCH], cwd=repo_path)
    _git(["checkout", TARGET_BRANCH], cwd=repo_path)
    _git(["pull", "--ff-only", "origin", TARGET_BRANCH], cwd=repo_path)

    sha = _git(["rev-parse", "HEAD"], cwd=repo_path).stdout.strip()
    msg = _git(["log", "-1", "--pretty=%s"], cwd=repo_path).stdout.strip()
    branch = _git(["rev-parse", "--abbrev-ref", "HEAD"], cwd=repo_path).stdout.strip()

    _ok(
        {
            "repo": args.repo,
            "repo_path": str(repo_path),
            "branch": branch,
            "head_sha": sha,
            "head_message": msg,
        }
    )


def cmd_diff(args: argparse.Namespace) -> None:
    repo_path = _resolve_repo(args.repo)

    # untracked 파일도 diff 에 포함시키기 위해 -N 으로 인덱스 등록 (실제 stage X)
    _git(["add", "-N", "."], cwd=repo_path, check=False)

    diff_text = _git(["diff"], cwd=repo_path).stdout

    if not diff_text.strip():
        _ok(
            {
                "repo": args.repo,
                "files_changed": 0,
                "insertions": 0,
                "deletions": 0,
                "patch_path": None,
                "summary": "변경 없음",
                "files": [],
            }
        )

    stat_text = _git(["diff", "--shortstat"], cwd=repo_path).stdout.strip()
    files_changed, insertions, deletions = _parse_shortstat(stat_text)

    name_only = _git(["diff", "--name-only"], cwd=repo_path).stdout.strip()
    files = [f for f in name_only.splitlines() if f]

    export_dir = EXPORTS_ROOT / args.rid
    export_dir.mkdir(parents=True, exist_ok=True)
    patch_path = export_dir / f"{args.repo}.patch"
    patch_path.write_text(diff_text, encoding="utf-8")

    _ok(
        {
            "repo": args.repo,
            "files_changed": files_changed,
            "insertions": insertions,
            "deletions": deletions,
            "patch_path": str(patch_path),
            "summary": stat_text or "변경 없음",
            "files": files,
        }
    )


def cmd_apply(args: argparse.Namespace) -> None:
    repo_path = _resolve_repo(args.repo)

    branch = _git(["rev-parse", "--abbrev-ref", "HEAD"], cwd=repo_path).stdout.strip()
    if branch != TARGET_BRANCH:
        _err(
            f"branch must be {TARGET_BRANCH!r}, got {branch!r}",
            branch=branch,
        )

    _git(["add", "-N", "."], cwd=repo_path, check=False)
    diff_text = _git(["diff"], cwd=repo_path).stdout
    if not diff_text.strip():
        _err("nothing to commit (working tree clean)")

    stat_text = _git(["diff", "--shortstat"], cwd=repo_path).stdout.strip()
    files_changed, insertions, deletions = _parse_shortstat(stat_text)
    total_loc = insertions + deletions

    if not args.force_large:
        if files_changed > MAX_FILES_DEFAULT:
            _err(
                f"too many files: {files_changed} > {MAX_FILES_DEFAULT} "
                f"(--force-large 필요)",
                files_changed=files_changed,
                insertions=insertions,
                deletions=deletions,
                summary=stat_text,
            )
        if total_loc > MAX_LOC_DEFAULT:
            _err(
                f"too many LOC: {total_loc} > {MAX_LOC_DEFAULT} "
                f"(--force-large 필요)",
                files_changed=files_changed,
                insertions=insertions,
                deletions=deletions,
                summary=stat_text,
            )

    checks: list[dict] = []
    scripts = _detect_npm_scripts(repo_path)
    if scripts.get("lint"):
        check = _run_check("npm run lint", ["npm", "run", "lint"], repo_path)
        checks.append(check)
        if not check["ok"]:
            _err("lint failed — push 차단", checks=checks)
    if scripts.get("build"):
        check = _run_check("npm run build", ["npm", "run", "build"], repo_path)
        checks.append(check)
        if not check["ok"]:
            _err("build failed — push 차단", checks=checks)

    _git(["add", "-A"], cwd=repo_path)

    commit_proc = subprocess.run(
        ["git", "commit", "-m", args.message],
        cwd=str(repo_path),
        capture_output=True,
        text=True,
        timeout=GIT_TIMEOUT,
        check=False,
    )
    if commit_proc.returncode != 0:
        _err(
            "commit failed",
            stdout=commit_proc.stdout[-2000:],
            stderr=commit_proc.stderr[-2000:],
        )

    sha = _git(["rev-parse", "HEAD"], cwd=repo_path).stdout.strip()

    push_proc = subprocess.run(
        ["git", "push", "origin", TARGET_BRANCH],
        cwd=str(repo_path),
        capture_output=True,
        text=True,
        timeout=PUSH_TIMEOUT,
        check=False,
    )
    if push_proc.returncode != 0:
        _err(
            "push failed (commit 은 로컬에 남음 — 수동 정리 필요할 수 있음)",
            commit_sha=sha,
            stdout=push_proc.stdout[-2000:],
            stderr=push_proc.stderr[-2000:],
        )

    _ok(
        {
            "repo": args.repo,
            "branch": TARGET_BRANCH,
            "commit_sha": sha,
            "files_changed": files_changed,
            "insertions": insertions,
            "deletions": deletions,
            "force_large": bool(args.force_large),
            "checks": checks,
            "push_stdout": (push_proc.stdout + push_proc.stderr).strip()[-1000:],
        }
    )


def cmd_status(args: argparse.Namespace) -> None:
    repo_path = _resolve_repo(args.repo)
    branch = _git(["rev-parse", "--abbrev-ref", "HEAD"], cwd=repo_path).stdout.strip()
    sha = _git(["rev-parse", "HEAD"], cwd=repo_path).stdout.strip()
    porcelain = _git(["status", "--porcelain"], cwd=repo_path).stdout
    _ok(
        {
            "repo": args.repo,
            "repo_path": str(repo_path),
            "branch": branch,
            "head_sha": sha,
            "dirty": bool(porcelain.strip()),
            "status": porcelain.strip().splitlines()[:50],
        }
    )


def main() -> None:
    parser = argparse.ArgumentParser(
        description=(
            "Lane4 oncall patch runner — IdeaProjects 의 lane4-* 레포에 develop push. "
            "Claude 의 유일한 git entrypoint."
        )
    )
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_prepare = sub.add_parser("prepare", help="develop 최신화")
    p_prepare.add_argument("--repo", required=True)
    p_prepare.set_defaults(func=cmd_prepare)

    p_diff = sub.add_parser("diff", help="현재 변경사항 patch 추출")
    p_diff.add_argument("--repo", required=True)
    p_diff.add_argument("--rid", required=True)
    p_diff.set_defaults(func=cmd_diff)

    p_apply = sub.add_parser("apply", help="develop 으로 commit + push")
    p_apply.add_argument("--repo", required=True)
    p_apply.add_argument("--rid", required=True)
    p_apply.add_argument("--message", required=True)
    p_apply.add_argument("--force-large", action="store_true")
    p_apply.set_defaults(func=cmd_apply)

    p_status = sub.add_parser("status", help="현재 상태 조회")
    p_status.add_argument("--repo", required=True)
    p_status.set_defaults(func=cmd_status)

    args = parser.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
