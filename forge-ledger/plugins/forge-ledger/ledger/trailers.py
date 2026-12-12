"""커밋 트레일러(`Work:`·`Doc:`) 파싱·삽입·검사와 작업 폴더별 활성 작업 저장."""

from __future__ import annotations

import json
import os
import re
import subprocess  # nosec B404 # 고정 git 하위 명령을 인자 목록으로 실행(shell=False)
import sys
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Optional
from urllib.parse import urlsplit

_PLUGIN_ROOT = str(Path(__file__).resolve().parent.parent)
if _PLUGIN_ROOT not in sys.path:
    sys.path.insert(0, _PLUGIN_ROOT)

from ledger import filelock, locations, newlines, oscompat, privacy, profiles, secrets, stdio  # noqa: E402

# 기존 프로젝트 키 규칙([A-Z0-9]{1,12})과 같은 정식 코드 형식(앞의 0 없음).
WORK_CODE_RE = re.compile(r"^[A-Z0-9]{1,12}-[1-9][0-9]*$")
_WORK_CODE_INPUT_RE = re.compile(r"^([A-Z0-9]{1,12})-0*([1-9][0-9]*)$")
DOC_REF_RE = re.compile(r"^[A-Za-z0-9]{10,15}@[1-9][0-9]*$")
_PR_TRAILER_LINE_RE = re.compile(r"^(Work|Doc):[ \t]*(.*)$")
_HTML_COMMENT_RE = re.compile(r"<!--[\s\S]*?-->")
_SCISSOR_SUFFIX = " ------------------------ >8 ------------------------"
_AUTOSQUASH_PREFIXES: tuple[str, ...] = ("fixup! ", "squash! ", "amend! ")
# git revert가 만드는 문구. sha 형식까지 봐서 평범한 문장에 걸리지 않게 한다.
# 기본: `This reverts commit <전체 sha>.`(합병 되돌리기는 `, reversing`), `--reference`: `<줄인 sha> (<제목>, <날짜>).`
_REVERT_LINE_RE = re.compile(
    r"^This reverts commit (?:(?:[0-9a-f]{40}|[0-9a-f]{64})(?:\.|,|$)|[0-9a-f]{7,64} \(.*, \d{4}-\d{2}-\d{2}\)\.$)"
)
_GIT_OP_PATHS: tuple[str, ...] = (
    "rebase-merge",
    "rebase-apply",
    "CHERRY_PICK_HEAD",
    "REVERT_HEAD",
    "sequencer",
)

ACTIVE_WORK_GIT_PATH = "forge-ledger/active-work.json"
ACTIVE_WORK_LOCK_NAME = "active-work.lock"
ACTIVE_WORK_VERSION = 1

_URL_ENV_KEYS: tuple[str, ...] = (
    "FORGE_LEDGER_PLANE_URL",
    "FORGE_LEDGER_GITEA_URL",
    "FORGE_LEDGER_GITLAB_URL",
    "FORGE_LEDGER_OUTLINE_URL",
)
_SAFE_HOSTS = frozenset({"localhost", "127.0.0.1", "::1", "github.com", "gitlab.com"})
_SAFE_HOST_SUFFIXES: tuple[str, ...] = (".localhost", ".github.com", ".gitlab.com")
_KEEP_COMMENT_CLEANUPS = frozenset({"whitespace", "verbatim", "scissors"})


class ActiveWorkError(Exception):
    """활성 작업 파일을 찾거나 저장·삭제하지 못했을 때 발생한다."""


class ProfileLoadError(Exception):
    """프로필 파일이 존재하지만 읽거나 해석하지 못했을 때 발생한다."""


class GitTrailerError(Exception):
    """git interpret-trailers 실행이 실패했을 때 발생한다."""


@dataclass(frozen=True)
class ActiveWork:
    """작업 폴더별 활성 작업 상태(주소·계정·토큰 금지)."""

    code: str
    docs: tuple[str, ...] = ()


@dataclass(frozen=True)
class TrailerError:
    """트레일러 문법 오류(민감값 노출 방지를 위해 원문 값은 담지 않는다)."""

    line: int
    key: str
    reason: str


@dataclass(frozen=True)
class ParsedTrailers:
    """메시지에서 추출한 Work/Doc 트레일러와 오류 목록."""

    works: tuple[str, ...]
    docs: tuple[str, ...]
    errors: tuple[TrailerError, ...]
    has_work_line: bool


@dataclass(frozen=True)
class CommitCheckResult:
    """commit-msg 검사 결과."""

    errors: tuple[str, ...]
    warnings: tuple[str, ...]
    trailers: ParsedTrailers


@dataclass(frozen=True)
class HostConfigResult:
    """설정 호스트 조회 결과."""

    hosts: tuple[str, ...]
    warnings: tuple[str, ...]


def normalize_work_code(raw: str) -> str:
    """`FL-012`·`2024-12` 같은 작업 코드를 앞의 0을 뺀 정식 코드(`FL-12`)로 정규화한다."""
    match = _WORK_CODE_INPUT_RE.fullmatch(raw.strip())
    if match is None:
        raise ActiveWorkError("잘못된 작업 코드 형식")
    return f"{match.group(1)}-{match.group(2)}"


def _normalize_text(text: str) -> str:
    return text.replace("\r\n", "\n").replace("\r", "\n")


def _split_scissor(text: str, *, comment_prefix: str = "#") -> tuple[list[tuple[int, str]], list[tuple[int, str]]]:
    """가위선 위 줄과 가위선 포함 아래 줄을 (1기반 줄 번호, 줄 내용)으로 나눈다."""
    normalized = _normalize_text(text)
    scissor = f"{comment_prefix}{_SCISSOR_SUFFIX}" if comment_prefix else ""
    above: list[tuple[int, str]] = []
    below: list[tuple[int, str]] = []
    in_below = False
    for lineno, line in enumerate(normalized.split("\n"), start=1):
        if not in_below and scissor and line.startswith(scissor):
            in_below = True
        if in_below:
            below.append((lineno, line))
        else:
            above.append((lineno, line))
    return above, below


def _visible_lines(text: str, *, comment_prefix: str = "#") -> list[tuple[int, str]]:
    """가위선 아래와 주석 줄을 뺀 (1기반 줄 번호, 줄 내용) 목록."""
    above, _ = _split_scissor(text, comment_prefix=comment_prefix)
    if not comment_prefix:
        return above
    return [(lineno, line) for lineno, line in above if not line.startswith(comment_prefix)]


def strip_git_comments(text: str, *, comment_char: str = "#") -> str:
    """주석 줄과 가위선 아래를 제거한 커밋 메시지 본문."""
    return "\n".join(line for _, line in _visible_lines(text, comment_prefix=comment_char))


def _strip_html_comments(text: str) -> str:
    """HTML 주석(`<!-- ... -->`)을 줄 수 유지하며 공백으로 치환한다."""
    return _HTML_COMMENT_RE.sub(lambda m: "\n" * m.group(0).count("\n"), text)


def parse_pr_body_trailers(text: str) -> ParsedTrailers:
    """PR 본문에서 HTML 주석·코드 블록을 제외하고 `Work:`·`Doc:` 트레일러를 추출한다."""
    cleaned = _strip_html_comments(_normalize_text(text))
    works: list[str] = []
    docs: list[str] = []
    errors: list[TrailerError] = []
    has_work_line = False
    in_fence = False

    for lineno, line in enumerate(cleaned.split("\n"), start=1):
        if line.lstrip().startswith("```"):
            in_fence = not in_fence
            continue
        if in_fence:
            continue
        match = _PR_TRAILER_LINE_RE.match(line)
        if match is None:
            continue
        key = match.group(1)
        value = match.group(2).strip()
        if key == "Work":
            has_work_line = True
            if WORK_CODE_RE.fullmatch(value):
                if value not in works:
                    works.append(value)
            else:
                errors.append(TrailerError(lineno, "Work", "Work: 형식 오류 (예: PROJ-12)"))
        elif key == "Doc":
            if DOC_REF_RE.fullmatch(value):
                if value not in docs:
                    docs.append(value)
            else:
                errors.append(TrailerError(lineno, "Doc", "Doc: 형식 오류 (예: <urlId>@<revision>)"))

    return ParsedTrailers(tuple(works), tuple(docs), tuple(errors), has_work_line)


def _run_git(
    cwd: Path, args: Sequence[str], *, stdin_bytes: Optional[bytes] = None
) -> subprocess.CompletedProcess[bytes]:
    return subprocess.run(  # nosec B603 B607 # 고정 git 하위 명령을 인자 목록으로 실행(shell=False)
        ["git", *args],
        cwd=cwd,
        input=stdin_bytes,
        capture_output=True,
        check=False,
    )


def parse_commit_trailers(text: str, *, cwd: Optional[Path] = None) -> ParsedTrailers:
    """`git interpret-trailers --parse --unfold --no-divider` 판정으로 `Work`/`Doc` 트레일러를 해석한다."""
    normalized = _normalize_text(text)
    work_dir = cwd or Path.cwd()
    try:
        proc = _run_git(
            work_dir,
            ["interpret-trailers", "--parse", "--unfold", "--no-divider"],
            stdin_bytes=normalized.encode("utf-8"),
        )
    except OSError as exc:
        raise GitTrailerError(f"git 실행 실패: {exc.strerror or exc}") from exc
    if proc.returncode != 0:
        detail = proc.stderr.decode("utf-8", errors="replace").strip()
        raise GitTrailerError(f"git interpret-trailers 실패: {detail or proc.returncode}")

    works: list[str] = []
    docs: list[str] = []
    errors: list[TrailerError] = []
    has_work_line = False
    for idx, line in enumerate(proc.stdout.decode("utf-8", errors="replace").splitlines(), start=1):
        key, sep, raw_val = line.partition(":")
        if not sep:
            continue
        value = raw_val.strip()
        if key == "Work":
            has_work_line = True
            if WORK_CODE_RE.fullmatch(value):
                if value not in works:
                    works.append(value)
            else:
                errors.append(TrailerError(idx, "Work", "Work: 형식 오류 (예: PROJ-12)"))
        elif key == "Doc":
            if DOC_REF_RE.fullmatch(value):
                if value not in docs:
                    docs.append(value)
            else:
                errors.append(TrailerError(idx, "Doc", "Doc: 형식 오류 (예: <urlId>@<revision>)"))

    return ParsedTrailers(tuple(works), tuple(docs), tuple(errors), has_work_line)


def git_comment_prefix(cwd: Path) -> str:
    """`core.commentString`을 먼저 읽고 없으면 `core.commentChar`를 읽는다. `auto`·미설정은 `#`."""
    for key in ("core.commentString", "core.commentChar"):
        try:
            proc = _run_git(cwd, ["config", "--get", key])
        except OSError:
            return "#"
        if proc.returncode != 0:
            continue
        value = proc.stdout.decode("utf-8", errors="replace").strip()
        if not value:
            continue
        if value == "auto":
            return "#"
        return value
    return "#"


def git_commit_cleanup(cwd: Path) -> str:
    """저장소의 `commit.cleanup` 설정을 소문자로 돌려준다. 미설정은 `default`."""
    try:
        proc = _run_git(cwd, ["config", "--get", "commit.cleanup"])
    except OSError:
        return "default"
    if proc.returncode != 0:
        return "default"
    value = proc.stdout.decode("utf-8", errors="replace").strip().lower()
    return value or "default"


def _resolve_git_path(cwd: Path, raw: str) -> Path:
    candidate = Path(locations.native_path(raw))
    return candidate if candidate.is_absolute() else (cwd / candidate)


def active_work_path(cwd: Path) -> Optional[Path]:
    """`git rev-parse --git-path forge-ledger/active-work.json` 경로. git 저장소가 아니면 None."""
    try:
        proc = _run_git(cwd, ["rev-parse", "--git-path", ACTIVE_WORK_GIT_PATH])
    except OSError:
        return None
    if proc.returncode != 0:
        return None
    raw = proc.stdout.decode("utf-8", errors="replace").strip()
    if not raw:
        return None
    return _resolve_git_path(cwd, raw)


def _in_git_operation(cwd: Path) -> bool:
    """rebase·cherry-pick·revert·sequencer 진행 중인지 `git rev-parse --git-path`로 확인한다."""
    args: list[str] = ["rev-parse"]
    for name in _GIT_OP_PATHS:
        args.extend(["--git-path", name])
    try:
        proc = _run_git(cwd, args)
    except OSError:
        return False
    if proc.returncode != 0:
        return False
    for raw in proc.stdout.decode("utf-8", errors="replace").splitlines():
        cleaned = raw.strip()
        if cleaned and _resolve_git_path(cwd, cleaned).exists():
            return True
    return False


def _dedupe_valid_docs(docs: Sequence[str]) -> tuple[str, ...]:
    seen: list[str] = []
    for item in docs:
        value = item.strip()
        if not DOC_REF_RE.fullmatch(value):
            raise ActiveWorkError("잘못된 문서 버전 표기")
        if value not in seen:
            seen.append(value)
    return tuple(seen)


def _parse_active_work_bytes(data: bytes) -> Optional[ActiveWork]:
    try:
        parsed = json.loads(data.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return None
    if not isinstance(parsed, dict):
        return None
    code = parsed.get("code")
    if not isinstance(code, str) or not WORK_CODE_RE.fullmatch(code):
        return None
    raw_docs = parsed.get("docs", [])
    if not isinstance(raw_docs, list):
        return None
    valid_docs: list[str] = []
    for item in raw_docs:
        if isinstance(item, str) and DOC_REF_RE.fullmatch(item) and item not in valid_docs:
            valid_docs.append(item)
    return ActiveWork(code=code, docs=tuple(valid_docs))


def load_active_work(cwd: Path) -> Optional[ActiveWork]:
    """현재 작업 폴더의 활성 작업을 읽는다. 없거나 손상됐으면 None."""
    path = active_work_path(cwd)
    if path is None or not path.is_file():
        return None
    try:
        data = path.read_bytes()
    except OSError:
        return None
    return _parse_active_work_bytes(data)


def save_active_work(cwd: Path, code: str, docs: Sequence[str] = ()) -> Path:
    """작업 폴더별 `active-work.json`에 정식 작업 코드와 고정 문서 목록을 원자적으로 저장한다."""
    clean_code = normalize_work_code(code)
    clean_docs = _dedupe_valid_docs(docs)
    path = active_work_path(cwd)
    if path is None:
        raise ActiveWorkError("git 저장소가 아님")
    try:
        privacy.make_dir(path.parent)
        lock_path = path.with_name(ACTIVE_WORK_LOCK_NAME)
        with filelock.locked(lock_path, blocking=True):
            payload = {
                "version": ACTIVE_WORK_VERSION,
                "code": clean_code,
                "docs": list(clean_docs),
            }
            content = (json.dumps(payload, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
            fd, temp_name = privacy.make_temp(path.parent, ".active-work-", ".tmp")
            temp_path = Path(temp_name)
            try:
                with os.fdopen(fd, "wb") as handle:
                    handle.write(content)
                oscompat.replace_file(temp_path, path)
            except BaseException:
                oscompat.discard_temp(temp_path)
                raise
    except ActiveWorkError:
        raise
    except OSError as exc:
        raise ActiveWorkError(f"활성 작업 파일 쓰기 실패: {exc.strerror or exc}") from exc
    return path


def clear_active_work(cwd: Path, code: str) -> bool:
    """저장된 활성 작업이 `code`(정규화 후)와 같을 때만 `active-work.json`을 지운다."""
    try:
        clean_code = normalize_work_code(code)
    except ActiveWorkError:
        clean_code = code.strip()
    path = active_work_path(cwd)
    if path is None:
        raise ActiveWorkError("git 저장소가 아님")
    if not path.exists():
        return False
    try:
        lock_path = path.with_name(ACTIVE_WORK_LOCK_NAME)
        with filelock.locked(lock_path, blocking=True):
            if not path.is_file():
                return False
            current = _parse_active_work_bytes(path.read_bytes())
            if current is None or current.code != clean_code:
                return False
            path.unlink(missing_ok=True)
            return True
    except OSError as exc:
        raise ActiveWorkError(f"활성 작업 파일 삭제 실패: {exc.strerror or exc}") from exc


def remove_active_work(cwd: Path) -> bool:
    """저장 실패 시 이전 활성 작업이 남지 않도록 `active-work.json`을 무조건 지운다."""
    path = active_work_path(cwd)
    if path is None or not path.exists():
        return False
    try:
        lock_path = path.with_name(ACTIVE_WORK_LOCK_NAME)
        with filelock.locked(lock_path, blocking=True):
            if not path.exists():
                return False
            path.unlink(missing_ok=True)
            return True
    except OSError as exc:
        raise ActiveWorkError(f"이전 활성 작업 삭제 실패: {exc.strerror or exc}") from exc


def insert_trailers(
    text: str,
    trailers: Sequence[str],
    *,
    comment_prefix: str = "#",
    empty_template: bool = False,
    cwd: Optional[Path] = None,
) -> str:
    """`git interpret-trailers --no-divider` 규칙에 맞는 위치에 트레일러를 삽입한다."""
    if not trailers:
        return text
    normalized = _normalize_text(text)

    if empty_template:
        # 편집기가 열리는 새 커밋 빈 템플릿: 첫 줄은 제목 자리로 비워 두고 빈 줄 뒤에 트레일러를 둔다.
        lines = normalized.split("\n")
        comment_idx = next(
            (idx for idx, line in enumerate(lines) if comment_prefix and line.startswith(comment_prefix)),
            len(lines),
        )
        tail = "\n".join(lines[comment_idx:])
        block = "\n".join(trailers)
        if tail:
            return f"\n\n{block}\n\n{tail}"
        return f"\n\n{block}\n"

    args = ["interpret-trailers", "--no-divider", "--if-exists", "addIfDifferent"]
    for item in trailers:
        args.extend(["--trailer", item])
    proc = _run_git(cwd or Path.cwd(), args, stdin_bytes=normalized.encode("utf-8"))
    if proc.returncode != 0:
        raise OSError("git interpret-trailers 실행 실패")
    return proc.stdout.decode("utf-8")


def _is_autosquash_message(text: str) -> bool:
    for line in _normalize_text(text).split("\n"):
        stripped = line.strip()
        if stripped:
            return stripped.startswith(_AUTOSQUASH_PREFIXES)
    return False


def _is_revert_message(text: str) -> bool:
    """`git revert`(`--reference` 포함)가 만든 `This reverts commit <sha>` 줄이 있는지."""
    return any(_REVERT_LINE_RE.match(line) for line in _normalize_text(text).split("\n"))


def _all_nonblank_lines_are_comments(text: str, comment_prefix: str) -> bool:
    """비어 있지 않은 줄이 하나 이상 있고 그 줄이 모두 주석 문자로 시작하는지(가위선 위만 본다)."""
    if not comment_prefix:
        return False
    above, _ = _split_scissor(text, comment_prefix=comment_prefix)
    lines = [line for _, line in above if line.strip()]
    return bool(lines) and all(line.startswith(comment_prefix) for line in lines)


def prepare_commit_message(
    msg_path: Path,
    source: str = "",
    *,
    cwd: Optional[Path] = None,
    env: Optional[Mapping[str, str]] = None,
) -> Optional[str]:
    """`prepare-commit-msg` 동작: 활성 작업의 `Work:`/`Doc:`을 삽입한다.

    `Work:`를 새로 넣었으면 그 작업 코드를, 아니면 None을 돌려준다.
    """
    if source in ("merge", "commit", "squash"):
        return None
    work_dir = cwd or Path.cwd()
    effective_env = os.environ if env is None else env
    if _in_git_operation(work_dir):
        return None
    active = load_active_work(work_dir)
    if active is None:
        return None
    raw_bytes = msg_path.read_bytes()
    text = raw_bytes.decode("utf-8")
    if _is_autosquash_message(text) or _is_revert_message(text):
        return None

    comment_prefix = git_comment_prefix(work_dir)
    editor_opens = source == "" and effective_env.get("GIT_EDITOR") != ":"
    # -m/-F 메시지가 전부 주석처럼 보이면 git이 --cleanup=strip으로 모두 지울 수 있다. 트레일러만 남지 않게 넣지 않는다.
    if not editor_opens and _all_nonblank_lines_are_comments(text, comment_prefix):
        return None
    visible = _visible_lines(text, comment_prefix=comment_prefix)
    is_empty_template = editor_opens and not any(line.strip() for _, line in visible)

    parsed = parse_commit_trailers(text, cwd=work_dir)
    to_add: list[str] = []
    added_work: Optional[str] = None
    if not parsed.has_work_line:
        to_add.append(f"Work: {active.code}")
        added_work = active.code
    # 메시지에 이미 다른 작업의 Work:가 있으면 이 작업의 문서도 붙이지 않는다.
    other_work = parsed.has_work_line and active.code not in parsed.works
    for doc_ref in active.docs:
        if not other_work and doc_ref not in parsed.docs:
            to_add.append(f"Doc: {doc_ref}")
    if not to_add:
        return None

    updated = insert_trailers(
        text,
        to_add,
        comment_prefix=comment_prefix,
        empty_template=is_empty_template,
        cwd=work_dir,
    )
    if updated == _normalize_text(text):
        return None
    newlines.write_like_existing(msg_path, updated)
    return added_work


def _is_safe_host(host: str) -> bool:
    lower = host.lower().rstrip(".")
    if lower in _SAFE_HOSTS:
        return True
    return lower.endswith(_SAFE_HOST_SUFFIXES)


def _extract_hosts_from_urls(urls: Sequence[str]) -> tuple[str, ...]:
    hosts: list[str] = []
    for raw in urls:
        cleaned = raw.strip()
        if not cleaned:
            continue
        try:
            parsed = urlsplit(cleaned)
        except ValueError:
            continue
        hostname = (parsed.hostname or "").strip().lower()
        if not hostname or _is_safe_host(hostname):
            continue
        if hostname not in hosts:
            hosts.append(hostname)
        netloc = parsed.netloc.strip().lower()
        if netloc and netloc not in hosts and not _is_safe_host(netloc):
            hosts.append(netloc)
    return tuple(hosts)


def configured_hosts_with_warnings(env: Mapping[str, str]) -> HostConfigResult:
    """설정된 서버 호스트 목록과 건너뜀 경고를 돌려준다.

    프로필 파일이 있는데 읽거나 해석하지 못하면 `ProfileLoadError`를 낸다.
    """
    urls: list[str] = [env.get(key, "") for key in _URL_ENV_KEYS]
    explicit_profile = bool(env.get("FORGE_LEDGER_PROFILES_FILE", "").strip())
    warnings: list[str] = []
    try:
        raw_mapping = profiles.read_profile_mapping(env)
    except ValueError as exc:
        raise ProfileLoadError(str(exc)) from exc

    if raw_mapping is None:
        if explicit_profile:
            warnings.append("경고: 지정한 프로필 파일이 없어 서버 주소 검사를 건너뜀")
    else:
        try:
            loaded = profiles.load_profiles(env)
        except ValueError as exc:
            raise ProfileLoadError(str(exc)) from exc
        for profile in loaded.profiles.values():
            urls.append(profile.tracker_conn.url)
            urls.append(profile.forge_conn.url)
            docs_conn = getattr(profile, "docs_conn", None)
            docs_url = getattr(docs_conn, "url", None)
            if isinstance(docs_url, str):
                urls.append(docs_url)

    hosts = _extract_hosts_from_urls(urls)
    if not hosts and not warnings:
        warnings.append("경고: 설정된 서버 주소가 없어 서버 주소 검사를 건너뜀")
    return HostConfigResult(hosts=hosts, warnings=tuple(warnings))


def configured_hosts(env: Mapping[str, str]) -> tuple[str, ...]:
    """프로필과 환경 변수에 설정된 사설·자체 호스트 목록(localhost·github.com·gitlab.com 제외)."""
    return configured_hosts_with_warnings(env).hosts


def _contains_host(line: str, host: str) -> bool:
    pattern = rf"(?<![\w.-])(?i:{re.escape(host)})(?![\w-]|\.\w)"
    return re.search(pattern, line) is not None


def _is_valid_work_or_doc_line(line: str) -> bool:
    match = _PR_TRAILER_LINE_RE.match(line.strip())
    if match is None:
        return False
    key, value = match.group(1), match.group(2).strip()
    if key == "Work":
        return WORK_CODE_RE.fullmatch(value) is not None
    return DOC_REF_RE.fullmatch(value) is not None


def _has_only_trailers_no_title(
    text: str,
    *,
    comment_prefix: str,
    editor_skipped: bool,
    cleanup: str,
) -> bool:
    """실제 남는 메시지에 제목 없이 Work/Doc 트레일러만 있는지 판정한다."""
    above, below = _split_scissor(text, comment_prefix=comment_prefix)
    if editor_skipped:
        if cleanup == "strip":
            kept = [(n, s) for n, s in above if not (comment_prefix and s.startswith(comment_prefix))]
        else:
            kept = above + below
    elif cleanup in _KEEP_COMMENT_CLEANUPS:
        kept = above
    else:
        kept = [(n, s) for n, s in above if not (comment_prefix and s.startswith(comment_prefix))]

    non_empty = [line.strip() for _, line in kept if line.strip()]
    return bool(non_empty) and all(_is_valid_work_or_doc_line(line) for line in non_empty)


def _scan_line_sensitive(
    lineno: int,
    line: str,
    hosts: Sequence[str],
    target: list[str],
    *,
    as_warning: bool,
) -> None:
    prefix = "경고: commit-msg" if as_warning else "commit-msg"
    exposures = secrets.find_exposures(line)
    if exposures:
        target.append(f"{prefix}:{lineno}: 민감값 노출 감지 ({', '.join(exposures)})")
    if any(_contains_host(line, host) for host in hosts):
        target.append(f"{prefix}:{lineno}: 설정된 서버 호스트가 커밋 메시지에 포함됨")


def check_commit_message(
    text: str,
    *,
    env: Mapping[str, str],
    comment_prefix: str = "#",
    cleanup: str = "default",
    cwd: Optional[Path] = None,
) -> CommitCheckResult:
    """`commit-msg` 검사: 빈 제목·트레일러(git 판정)·노출·설정 호스트를 검사한다(값 자체 출력 금지)."""
    work_dir = cwd or Path.cwd()
    editor_skipped = env.get("GIT_EDITOR") == ":"
    parsed = parse_commit_trailers(text, cwd=work_dir)
    errors: list[str] = []
    warnings: list[str] = []

    if _has_only_trailers_no_title(
        text,
        comment_prefix=comment_prefix,
        editor_skipped=editor_skipped,
        cleanup=cleanup,
    ):
        errors.append("제목이 없어 커밋을 취소함")

    for err in parsed.errors:
        errors.append(f"commit-msg: {err.reason}")

    if not parsed.works and not any(err.key == "Work" for err in parsed.errors):
        warnings.append("경고: 커밋 메시지에 Work: 트레일러가 없습니다 (예: Work: PROJ-12)")

    host_cfg = configured_hosts_with_warnings(env)
    warnings.extend(host_cfg.warnings)
    hosts = host_cfg.hosts

    above, below = _split_scissor(text, comment_prefix=comment_prefix)
    if editor_skipped:
        # -m / -F 경로(GIT_EDITOR=:)는 주석 줄과 가위선 아래도 최종 메시지에 남을 수 있어 전부 막는다.
        for lineno, line in above + below:
            _scan_line_sensitive(lineno, line, hosts, errors, as_warning=False)
    else:
        # 편집기 경로: 가위선 아래(verbose diff)는 검사하지 않는다.
        keep_comments = cleanup in _KEEP_COMMENT_CLEANUPS
        for lineno, line in above:
            is_comment = bool(comment_prefix) and line.startswith(comment_prefix)
            if is_comment and not keep_comments:
                _scan_line_sensitive(lineno, line, hosts, warnings, as_warning=True)
            else:
                _scan_line_sensitive(lineno, line, hosts, errors, as_warning=False)

    return CommitCheckResult(tuple(errors), tuple(warnings), parsed)


def _safe_profile_error_text(exc: ProfileLoadError) -> str:
    reason = " ".join(str(exc).splitlines()).strip()
    if not reason or secrets.find_exposures(reason):
        return "프로필 파일을 읽을 수 없음"
    return reason


def run_prepare_commit_msg(
    argv: Sequence[str],
    *,
    cwd: Optional[Path] = None,
    env: Optional[Mapping[str, str]] = None,
) -> int:
    """`prepare-commit-msg` 훅 진입점. 어떤 실패도 커밋을 막지 않는다(항상 0 반환)."""
    try:
        if not argv:
            return 0
        msg_path = Path(locations.native_path(argv[0]))
        source = argv[1] if len(argv) >= 2 else ""
        added_work = prepare_commit_message(msg_path, source, cwd=cwd, env=env)
        if added_work is not None:
            print(
                f"Work: {added_work} 자동 추가. 다른 작업이면 ledger work start로 바꿀 것",
                file=sys.stderr,
            )
    except Exception:
        return 0
    return 0


def run_commit_msg(
    argv: Sequence[str],
    *,
    env: Optional[Mapping[str, str]] = None,
    cwd: Optional[Path] = None,
) -> int:
    """`commit-msg` 훅 진입점. 검사 통과 0, 차단 1."""
    if not argv:
        print("commit-msg: 커밋 메시지 파일 인자가 필요합니다", file=sys.stderr)
        return 1
    work_dir = cwd or Path.cwd()
    effective_env = os.environ if env is None else env
    msg_path = Path(locations.native_path(argv[0]))
    try:
        text = msg_path.read_bytes().decode("utf-8", errors="replace")
    except OSError as exc:
        print(f"commit-msg: 커밋 메시지 파일을 읽을 수 없음 ({exc.strerror or exc})", file=sys.stderr)
        return 1

    comment_prefix = git_comment_prefix(work_dir)
    cleanup = git_commit_cleanup(work_dir)
    try:
        result = check_commit_message(
            text,
            env=effective_env,
            comment_prefix=comment_prefix,
            cleanup=cleanup,
            cwd=work_dir,
        )
    except ProfileLoadError as exc:
        print(
            f"commit-msg: 프로필 파일을 읽을 수 없어 커밋을 막았습니다 ({_safe_profile_error_text(exc)})",
            file=sys.stderr,
        )
        return 1
    except GitTrailerError as exc:
        print(f"commit-msg: 트레일러 검사 실패 ({exc})", file=sys.stderr)
        return 1

    for warning in result.warnings:
        print(warning, file=sys.stderr)
    if result.errors:
        for err in result.errors:
            print(err, file=sys.stderr)
        return 1
    return 0


def main(argv: Optional[Sequence[str]] = None) -> int:
    """훅 래퍼에서 호출하는 CLI 진입점 (`prepare-commit-msg` | `commit-msg`)."""
    args = list(sys.argv[1:] if argv is None else argv)
    if not args:
        return 2
    mode, rest = args[0], args[1:]
    if mode == "prepare-commit-msg":
        return run_prepare_commit_msg(rest)
    if mode == "commit-msg":
        return run_commit_msg(rest)
    print(f"지원하지 않는 모드: {mode}", file=sys.stderr)
    return 2


if __name__ == "__main__":
    stdio.configure()
    stdio.restore_wrapper_env(os.environ)
    raise SystemExit(main())
