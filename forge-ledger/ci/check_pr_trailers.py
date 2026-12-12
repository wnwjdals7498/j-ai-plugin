"""PR 본문(파일·표준 입력)이나 커밋 범위에서 Work:/Doc: 트레일러를 검사한다.

종료 코드: 0 통과(유효한 Work: 1건 이상 및 모든 Work:/Doc: 형식 정상),
1 실패(Work: 없음 또는 형식 오류), 2 사용법·환경 오류.
"""

from __future__ import annotations

import argparse
import subprocess  # nosec B404 # 고정 git 하위 명령을 인자 목록으로 실행(shell=False)
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import NoReturn, Optional

_PLUGIN_ROOT = str(Path(__file__).resolve().parent.parent / "plugins" / "forge-ledger")
if _PLUGIN_ROOT not in sys.path:
    sys.path.insert(0, _PLUGIN_ROOT)

from ledger import locations, stdio, trailers  # noqa: E402


class UsageError(Exception):
    """잘못된 인자, 읽을 수 없는 파일, 유효하지 않은 커밋 범위."""


class _Parser(argparse.ArgumentParser):
    def error(self, message: str) -> NoReturn:
        raise UsageError(f"사용 오류: {message}")


def _build_parser() -> argparse.ArgumentParser:
    parser = _Parser(
        prog="check_pr_trailers.py",
        description="PR 본문 또는 커밋 범위에서 Work:/Doc: 트레일러를 검사한다.",
        allow_abbrev=False,
    )
    body = parser.add_mutually_exclusive_group()
    body.add_argument("--body-file", metavar="PATH", help="PR 본문 파일 경로")
    body.add_argument("--stdin", action="store_true", help="표준 입력으로 PR 본문 읽기")
    parser.add_argument("--range", metavar="BASE..HEAD", dest="commit_range", help="검사할 커밋 범위")
    parser.add_argument("--repo", metavar="PATH", default=None, help="커밋 범위를 조회할 git 저장소 경로")
    return parser


def _read_stdin() -> str:
    buffer = getattr(sys.stdin, "buffer", None)
    if buffer is None:
        return sys.stdin.read()
    data: bytes = buffer.read()
    return data.decode("utf-8", errors="replace")


def _run_git(cwd: Optional[Path], *args: str) -> bytes:
    try:
        proc = subprocess.run(  # nosec B603 B607 # 고정 git 하위 명령을 인자 목록으로 실행(shell=False)
            ["git", *args],
            cwd=cwd,
            check=False,
            capture_output=True,
        )
    except OSError as exc:
        raise UsageError(f"git 실행 실패: {exc.strerror or exc}") from exc
    if proc.returncode != 0:
        detail = proc.stderr.decode("utf-8", errors="replace").strip()
        raise UsageError(f"git {args[0]} 실패: {detail}")
    return proc.stdout


def _resolve_commit(cwd: Optional[Path], rev: str) -> str:
    return _run_git(cwd, "rev-parse", "--verify", f"{rev}^{{commit}}").decode("ascii").strip()


def _resolve_range(cwd: Optional[Path], spec: str) -> tuple[str, str]:
    base, sep, head = spec.partition("..")
    if not sep or not base or not head or base.startswith("-") or head.startswith(("-", ".")):
        raise UsageError("--range 값은 BASE..HEAD 형식이어야 함")
    return _resolve_commit(cwd, base), _resolve_commit(cwd, head)


def _range_messages(cwd: Optional[Path], base_sha: str, head_sha: str) -> list[tuple[str, str]]:
    out = _run_git(cwd, "log", "--format=%H%x1f%B%x00", f"{base_sha}..{head_sha}")
    items: list[tuple[str, str]] = []
    for chunk in out.split(b"\x00"):
        if not chunk:
            continue
        raw_sha, sep, raw_body = chunk.partition(b"\x1f")
        if not sep:
            continue
        sha = raw_sha.decode("ascii", errors="replace").strip()
        body = raw_body.decode("utf-8", errors="replace")
        items.append((sha, body))
    return items


def check_sources(
    *,
    body_text: Optional[str] = None,
    commits: Sequence[tuple[str, str]] = (),
    cwd: Optional[Path] = None,
) -> tuple[list[str], list[str], list[str]]:
    """본문과 커밋 목록을 검사해 (유효 Work 목록, 유효 Doc 목록, 오류 목록)을 돌려준다."""
    works: list[str] = []
    docs: list[str] = []
    errors: list[str] = []

    if body_text is not None:
        parsed = trailers.parse_pr_body_trailers(body_text)
        works.extend(w for w in parsed.works if w not in works)
        docs.extend(d for d in parsed.docs if d not in docs)
        for err in parsed.errors:
            errors.append(f"body:{err.line}: {err.reason}")

    for sha, message in commits:
        parsed = trailers.parse_commit_trailers(message, cwd=cwd)
        works.extend(w for w in parsed.works if w not in works)
        docs.extend(d for d in parsed.docs if d not in docs)
        label = sha[:7] or "commit"
        for err in parsed.errors:
            errors.append(f"{label}: {err.reason}")

    return works, docs, errors


def main(argv: Optional[Sequence[str]] = None) -> int:
    """CLI 진입점. 통과 0, 누락·형식 오류 1, 사용법 오류 2."""
    try:
        args = _build_parser().parse_args(argv)
        if not args.stdin and args.body_file is None and args.commit_range is None:
            raise UsageError("--body-file, --stdin, --range 중 하나 이상을 지정하세요")
        if args.repo is not None and args.commit_range is None:
            raise UsageError("--repo는 --range와 함께만 쓸 수 있음")

        body_text: Optional[str] = None
        if args.stdin:
            body_text = _read_stdin()
        elif args.body_file is not None:
            body_path = Path(locations.native_path(args.body_file))
            body_text = body_path.read_bytes().decode("utf-8", errors="replace")

        commits: list[tuple[str, str]] = []
        repo_cwd: Optional[Path] = None
        if args.commit_range is not None:
            repo_cwd = Path(locations.native_path(args.repo)) if args.repo is not None else None
            base_sha, head_sha = _resolve_range(repo_cwd, args.commit_range)
            commits = _range_messages(repo_cwd, base_sha, head_sha)
        works, docs, errors = check_sources(body_text=body_text, commits=commits, cwd=repo_cwd)
    except (UsageError, trailers.GitTrailerError, OSError, ValueError) as exc:
        print(str(exc), file=sys.stderr)
        return 2
    if errors:
        print("\n".join(errors))
        return 1
    if not works:
        print("유효한 Work: 트레일러가 없음 (예: Work: PROJ-12)")
        return 1
    print(f"검사 통과: Work {len(works)}건, Doc {len(docs)}건")
    return 0


if __name__ == "__main__":
    stdio.configure()
    raise SystemExit(main())
