from __future__ import annotations

import argparse
import os
import subprocess  # nosec B404 # git HEAD 조회와 `work verify --run`
import sys
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Mapping, NoReturn, Optional

from ledger import flows, oscompat, privacy, proc, trailers, work
from ledger.adapters import DocWatch, WorkTracker
from ledger.check import CheckReport, run_check
from ledger.doccli import add_doc_parser, run_doc
from ledger.errors import ConflictError, ServiceError, UnsupportedError, redact_connection_error
from ledger.hubcli import HUB_COMMANDS, add_hub_parsers, hub_doc_titles, run_hub
from ledger.locations import native_path
from ledger.logcli import add_log_parser, run_log
from ledger.migrate_apply import load_checked, run_apply, run_preview
from ledger.miniyaml import MiniYamlError
from ledger.factory import make_doc_watch, make_tracker
from ledger.documents import UnitDocSource
from ledger.profiles import REPO_ENTRY_GUIDE, Connection
from ledger.records import make_record_store
from ledger.secrets import find_secrets
from ledger.settings import RepoSettings, guard_command, resolve_settings

_TEMPLATES_DIR = Path(__file__).resolve().parent.parent / "skills" / "ledger-plan" / "templates"
# 파일·경로를 받는 인자의 dest. 자유 문장과 날짜(`log show --from`)는 넣지 않는다.
_PATH_ARGS = ("repo", "from_file", "body_file", "file", "out_file")


class _CliInputError(Exception):
    """CLI 인자 파싱 오류."""


class _ArgumentParser(argparse.ArgumentParser):
    def error(self, message: str) -> NoReturn:
        raise _CliInputError(message)


def _sanitize_error(message: str, token: Optional[str]) -> str:
    single = " ".join(message.splitlines()).strip()
    if token and token in single:
        single = single.replace(token, "[REDACTED]")
    if find_secrets(single):
        return "오류 메시지에 민감 정보가 포함되어 생략함"
    return single or "알 수 없는 오류"


def _emit_error(message: str, token: Optional[str]) -> None:
    print(_sanitize_error(message, token), file=sys.stderr)


def _build_parser() -> _ArgumentParser:
    repo_parent = _ArgumentParser(add_help=False)
    repo_parent.add_argument("--repo", default=argparse.SUPPRESS, help="작업 저장소 경로")

    parser = _ArgumentParser(prog="ledger", description="forge-ledger 계획서 관리 CLI")
    parser.add_argument("--repo", default=None, help="작업 저장소 경로")
    sub = parser.add_subparsers(dest="command", required=True)

    p_init = sub.add_parser("init", parents=[repo_parent], help="저장소와 유지보수 프로젝트 초기화")
    p_init.add_argument("--forge", choices=("gitea", "gitlab"), default=None)

    profile_parser = sub.add_parser("profile", parents=[repo_parent], help="프로필 판정 조회")
    profile_sub = profile_parser.add_subparsers(dest="profile_command", required=True)
    profile_sub.add_parser("show", parents=[repo_parent], help="적용되는 프로필 표시")

    plan_parser = sub.add_parser("plan", parents=[repo_parent], help="계획서 관리 명령")
    plan_sub = plan_parser.add_subparsers(dest="plan_command", required=True)

    p_new = plan_sub.add_parser("new", parents=[repo_parent], help="단위 프로젝트 생성")
    p_new.add_argument("title", help="단위 프로젝트 제목")
    p_new.add_argument("--key", required=True, help="프로젝트 키")

    p_check = plan_sub.add_parser("check", parents=[repo_parent], help="계획서 형식·비밀값 검사")
    p_check.add_argument("--project", default=None, help="검사할 프로젝트 키")
    p_check.add_argument("--json", action="store_true", dest="as_json", help="JSON 형식으로 출력")

    p_get = plan_sub.add_parser("get", parents=[repo_parent], help="문서 절 본문 조회")
    p_get.add_argument("key", help="프로젝트 키")
    p_get.add_argument("doc", help="문서 코드")

    p_put = plan_sub.add_parser("put", parents=[repo_parent], help="문서 절 본문 갱신")
    p_put.add_argument("key", help="프로젝트 키")
    p_put.add_argument("doc", help="문서 코드")
    p_put.add_argument("--from", required=True, dest="from_file", help="본문 HTML 파일 경로")

    p_decide = sub.add_parser("decide", parents=[repo_parent], help="결정 항목 기록")
    p_decide.add_argument("title", help="결정 제목")
    p_decide.add_argument("--project", required=True, help="대상 프로젝트 키 또는 *")
    p_decide.add_argument("--body-file", required=True, dest="body_file", help="결정 본문 HTML 파일 경로")

    migrate_parser = sub.add_parser("migrate", parents=[repo_parent], help="PMT 이전 명령")
    migrate_sub = migrate_parser.add_subparsers(dest="migrate_command", required=True)
    m_check = migrate_sub.add_parser("check", parents=[repo_parent], help="매니페스트 형식·노출 검사")
    m_check.add_argument("file", help="매니페스트 JSON 경로")
    m_preview = migrate_sub.add_parser("preview", parents=[repo_parent], help="적용 계획 미리 보기(쓰지 않음)")
    m_preview.add_argument("file", help="매니페스트 JSON 경로")
    m_apply = migrate_sub.add_parser("apply", parents=[repo_parent], help="매니페스트를 Plane과 .ledger/에 적용")
    m_apply.add_argument("file", help="매니페스트 JSON 경로")

    sub.add_parser("next", parents=[repo_parent], help="작업 이어받기 요약")
    fact_parser = sub.add_parser("fact", parents=[repo_parent], help="사실 기록")
    fact_sub = fact_parser.add_subparsers(dest="fact_command", required=True)
    fact_add = fact_sub.add_parser("add", parents=[repo_parent], help="사실 추가")
    fact_add.add_argument("text", help="사실 내용")
    fact_add.add_argument("--ref", default="", help="출처")

    _add_work_parsers(sub, repo_parent)
    add_doc_parser(sub, repo_parent)
    add_hub_parsers(sub, repo_parent)
    add_log_parser(sub)

    return parser


def _add_work_parsers(sub: argparse._SubParsersAction[_ArgumentParser], repo_parent: _ArgumentParser) -> None:
    work_parser = sub.add_parser("work", parents=[repo_parent], help="작업 착수·인계·검증·종료")
    work_sub = work_parser.add_subparsers(dest="work_command", required=True)

    def command(name: str, help_text: str) -> argparse.ArgumentParser:
        added = work_sub.add_parser(name, parents=[repo_parent], help=help_text)
        added.add_argument("code", help="작업 항목 코드(예: FL-12)")
        return added

    w_start = command("start", "착수")
    w_start.add_argument("--take", action="store_true", help="30분 넘게 기록이 없는 점유를 넘겨받음")

    w_note = command("note", "인계 메모")
    w_note.add_argument("--did", required=True, help="한 일")
    w_note.add_argument("--next", required=True, dest="next_step", help="다음 할 일")

    w_verify = command("verify", "검증 기록")
    w_verify.add_argument("--cmd", required=True, help="검증 명령")
    how = w_verify.add_mutually_exclusive_group(required=True)
    how.add_argument("--exit", type=int, dest="exit_code", help="이미 실행한 명령의 종료 코드")
    how.add_argument("--run", action="store_true", help="명령을 셸(sh -c)로 실행하고 종료 코드를 기록")
    w_verify.add_argument("--limits", default=None, help="검증이 확인하지 못한 범위")

    w_end = command("end", "종료")
    modes = w_end.add_mutually_exclusive_group(required=True)
    for mode in ("done", "pause", "fail", "skip"):
        modes.add_argument(f"--{mode}", action="store_const", const=mode, dest="mode")
    w_end.add_argument("--result", help="--done의 결과")
    w_end.add_argument("--unverified", help="--done에 현재 HEAD의 검증 기록이 없는 사유")
    w_end.add_argument("--cause", help="--fail의 원인")
    w_end.add_argument("--fix", help="--fail의 조치")
    w_end.add_argument("--reason", help="--skip의 사유")


def _native_args(args: argparse.Namespace) -> None:
    """경로 인자를 한 번만 Windows 형식으로 바꾼다(D98). `log add --repo`는 경로가 아니라 저장소 이름표다."""
    for name in _PATH_ARGS:
        value = getattr(args, name, None)
        if value and not (name == "repo" and args.command == "log"):
            setattr(args, name, native_path(value))


def _git_head(path: Path) -> str:
    try:
        proc = subprocess.run(  # nosec B603 B607 # 고정 git rev-parse 명령(shell=False)
            ["git", "rev-parse", "--verify", "HEAD"],
            cwd=path,
            capture_output=True,
            text=True,
            encoding=oscompat.text_encoding(),
            check=False,
        )
    except OSError:
        proc = None
    if proc is None or proc.returncode != 0:
        raise work.WorkError("git HEAD를 읽을 수 없음. 커밋이 있는 git 저장소에서 실행하세요")
    return proc.stdout.strip()


def _run_shell(command: str, cwd: Path) -> int:
    """사용자가 준 검증 명령을 그대로 실행한다. 출력은 터미널로 보낸다. 신호로 끝나면 셸처럼 128+번호다."""
    shell = [proc.find_sh(os.environ), "-c", command]
    # work verify --run은 사용자가 준 검증 명령을 일부러 `sh -c`로 실행한다. 셸 경로는 사용자 자신의 환경 변수
    # CLAUDE_CODE_GIT_BASH_PATH(Git for Windows 위치)에서 온다. 환경을 바꿀 수 있는 사람은 이미 실행을 통제한다.
    # nosemgrep: opt.semgrep-rules.python.lang.security.audit.dangerous-subprocess-use-tainted-env-args.dangerous-subprocess-use-tainted-env-args -- 의도된 사용자 명령 실행
    done = subprocess.run(shell, cwd=cwd, check=False)  # nosec B603 B607 # 사용자가 입력한 명령
    return done.returncode if done.returncode >= 0 else 128 - done.returncode


def _sync_active_work(here: Path, code: str, *, clear: bool) -> None:
    try:
        if clear:
            trailers.clear_active_work(here, code)
        else:
            trailers.save_active_work(here, code)
    except (trailers.ActiveWorkError, OSError) as exc:
        action = "삭제" if clear else "저장"
        print(f"경고: 활성 작업 {action} 실패 ({exc})", file=sys.stderr)
        if not clear:
            try:
                trailers.remove_active_work(here)
            except (trailers.ActiveWorkError, OSError):
                print("경고: 이전 활성 작업을 지우지 못해 이전 작업이 남아 있을 수 있습니다", file=sys.stderr)


def _doc_watch(settings: RepoSettings, env: Mapping[str, str]) -> Optional[DocWatch]:
    """고정 문서 경고용 조회기. 설정이 모자라면 경고만 건너뛴다(작업 기록은 막지 않는다)."""
    try:
        return make_doc_watch(settings, env)
    except ServiceError:
        print("경고: 문서 확인을 건너뜀 (Outline 설정을 확인하세요)", file=sys.stderr)
        return None


def _git_run(path: Path, *args: str) -> Optional[tuple[int, str]]:
    """git을 실행해 (종료 코드, 표준 출력)을 돌려준다. 실행하지 못하면 `None`이다."""
    try:
        proc = subprocess.run(  # nosec B603 B607 # 고정 git 명령(shell=False)
            ["git", *args],
            cwd=path,
            capture_output=True,
            text=True,
            encoding=oscompat.text_encoding(),
            errors="replace",
            check=False,
        )
    except OSError:
        return None
    return proc.returncode, proc.stdout.strip()


def _git_out(path: Path, *args: str) -> Optional[str]:
    done = _git_run(path, *args)
    return done[1] if done is not None and done[0] == 0 else None


def _git_pushed(path: Path, head: str, branch: Optional[str]) -> Optional[bool]:
    """로컬 HEAD가 원격에 올라갔는가. 확인하지 못하면 `None`이다.

    브랜치 이름이 있으면 같은 이름의 원격 추적 브랜치(`refs/remotes/*/<브랜치>`) 중 HEAD를 포함한 것이 있어야
    올라간 것이다. 업스트림은 쓰지 않는다. `origin/master`처럼 다른 이름이 업스트림인 새 브랜치는 분기 직후
    HEAD가 이미 그 안에 있어 올라간 것처럼 보이고, `-u` 없이 같은 이름으로 push해도 업스트림은 그대로이기 때문이다.
    브랜치 이름이 없는 detached HEAD(`branch`가 `None`)는 어떤 원격 추적 브랜치든 포함하면 올라간 것으로 본다.
    """
    pattern = "refs/remotes" if branch is None else f"refs/remotes/*/{branch}"
    found = _git_run(path, "for-each-ref", "--contains", head, "--format=%(refname)", pattern)
    if found is None or found[0] != 0:
        return None
    return bool(found[1])


def _git_state(path: Path) -> Optional[work.GitState]:
    """작업 브랜치·HEAD·push 여부. git 저장소가 아니거나 커밋이 없으면 `None`이다(인계는 그대로 남긴다).

    원격이 하나도 없는 저장소는 올릴 곳이 없으므로 push 판정도 경고도 하지 않는다(`None`, 인계는 첫 줄만 남는다).
    원격 목록을 읽지 못한 경우는 원격이 없다고 단정하지 않고 판정을 이어 간다.
    브랜치 이름을 읽지 못하면 detached HEAD와 구분해 `(unknown)`, push 여부 `None`(확인 못함)으로 둔다.
    """
    head = _git_out(path, "rev-parse", "--verify", "HEAD")
    if not head:
        return None
    if _git_out(path, "remote") == "":
        return None
    named = _git_out(path, "rev-parse", "--abbrev-ref", "HEAD")
    if not named:
        return work.GitState("(unknown)", head, None)
    if named == "HEAD":
        return work.GitState("(detached)", head, _git_pushed(path, head, None))
    return work.GitState(named, head, _git_pushed(path, head, named))


def _run_work(args: argparse.Namespace, client: WorkTracker, docs: Optional[DocWatch] = None) -> int:
    now = datetime.now(timezone.utc).astimezone()
    here = Path(args.repo) if args.repo else Path.cwd()
    if args.work_command == "start":
        print(work.start(client, args.code, work.short_host(), now, take=args.take))
        _sync_active_work(here, args.code, clear=False)
    elif args.work_command == "note":
        print(work.note(client, args.code, args.did, args.next_step, now, _git_state(here)))
    elif args.work_command == "verify":
        head = _git_head(here)
        exit_code = args.exit_code
        if args.run:
            work.require_clean(args.cmd, args.limits or "")  # 기록하지 못할 명령은 실행하지도 않는다.
            exit_code = _run_shell(args.cmd, here)
            after = _git_head(here)
            if after != head:
                raise work.WorkError(f"검증 중 HEAD 변경: {head[:7]} → {after[:7]}. 기록하지 않았습니다")
        print(work.verify(client, args.code, args.cmd, exit_code, head, now, limits=args.limits, docs=docs))
        return 1 if args.run and exit_code != 0 else 0
    else:
        head = _git_head(here) if args.mode == "done" else ""
        message = work.end(
            client,
            args.code,
            args.mode,
            now,
            head,
            result=args.result,
            unverified=args.unverified,
            cause=args.cause,
            fix=args.fix,
            reason=args.reason,
            docs=docs,
        )
        print(message)
        _sync_active_work(here, args.code, clear=True)
    return 0


def _render_check_table(report: CheckReport) -> str:
    lines = ["문서 | 상태 | 이유", "--- | --- | ---"]
    for row in report.results:
        reason = ", ".join(row.reasons) if row.reasons else "-"
        lines.append(f"{row.scope}:{row.code} | {row.state} | {reason}")
    return "\n".join(lines)


def _run_plan_check(
    repo: flows.Repo,
    source: UnitDocSource,
    project: Optional[str],
    as_json: bool,
    token: Optional[str],
) -> int:
    cfg = repo.require_config()

    if project is not None:
        if not any(p.key == project for p in cfg.projects):
            raise flows.FlowError(f"등록되지 않은 프로젝트 키: {project}")
        project_keys = [project]
    else:
        project_keys = [p.key for p in cfg.projects if not p.default]

    report = run_check(repo.root, project_keys, source)
    if as_json:
        print(report.to_json())
    elif report.exit_code == 2:
        if report.error == "auth":
            _emit_error("Plane 토큰 확인 필요", token)
        else:
            _emit_error("Plane 연결 실패", token)
    else:
        print(_render_check_table(report))
    return report.exit_code


def _run_migrate_check(path: Path, env: Mapping[str, str]) -> int:
    """매니페스트만 읽는다. Plane 설정이나 작업 저장소가 필요 없다."""
    manifest = load_checked(path, env)
    if manifest is None:
        return 1
    print(f"검사 통과: 레코드 {len(manifest.records)}건")
    return 0


def main(
    argv: Optional[list[str]] = None,
    env: Optional[Mapping[str, str]] = None,
) -> int:
    effective_env: Mapping[str, str] = os.environ if env is None else env
    token = effective_env.get("FORGE_LEDGER_PLANE_TOKEN", "").strip() or None

    parser = _build_parser()
    try:
        args = parser.parse_args(argv)
    except SystemExit as exc:
        return int(exc.code) if isinstance(exc.code, int) else 0
    except _CliInputError:
        _emit_error("명령 인자가 잘못되었습니다. --help로 사용법을 확인하세요", token)
        return 1

    try:
        _native_args(args)
    except ValueError as exc:
        _emit_error(str(exc), token)
        return 1

    if args.command == "log":
        return run_log(args, effective_env, out=sys.stdout, err=sys.stderr)

    if args.command in HUB_COMMANDS:
        return run_hub(args, effective_env, out=sys.stdout, err=sys.stderr)

    if args.command == "migrate" and args.migrate_command == "check":
        try:
            return _run_migrate_check(Path(args.file), effective_env)
        except (OSError, ValueError) as exc:
            _emit_error(str(exc), token)
            return 1

    connections: list[Connection] = []

    def emit(message: str) -> None:
        _emit_error(redact_connection_error(message, effective_env, connections), token)

    try:
        if args.command == "profile":
            settings = resolve_settings(Path(args.repo) if args.repo else Path.cwd(), effective_env)
            reason = {"repo": "저장소 항목", "rule": "규칙", "default": "기본"}[settings.reason]
            print(f"프로필: {settings.profile} ({reason})")
            print(f"저장 방식: {settings.storage}")
            print(f"추적 도구: {settings.tracker}")
            print(f"저장소 도구: {settings.forge}")
            print(f"일지 대상: {settings.worklog}")
            for name in ("session_summary", "auto_sync", "stop_worklog"):
                print(f"{name}: {'on' if getattr(settings.hooks, name) else 'off'}")
            print(f"추가 검사 목록: {', '.join(settings.secret_check_mcp) or '없음'}")
            print(f"설정 파일: {settings.config_path if settings.config_path is not None else '미지정'}")
            print(f"상태 폴더: {settings.state_dir}")
            notice = privacy.warning(settings.state_dir)
            if notice:
                print(notice)
            return 0
        start = Path(args.repo) if args.repo else Path.cwd()
        settings = resolve_settings(
            start,
            effective_env,
            exact_root=args.command == "init" and bool(args.repo),
            strict_config=args.command == "work",
            defer_default_config_errors=args.command != "work",
        )
        connections = [settings.tracker_conn, settings.forge_conn, settings.docs_conn]
        repo = settings.repo
        subcommand = getattr(args, f"{args.command}_command", "")
        if args.command == "init" and settings.storage == "agent-memory":
            raise ValueError(REPO_ENTRY_GUIDE)
        if args.command == "init" and settings.tracker == "linear" and (repo.root / ".ledger" / "ledger.yml").exists():
            raise flows.FlowError("이미 초기화된 저장소입니다: .ledger/ledger.yml")
        guard_command(settings, args.command, subcommand)
        if args.command == "init" and args.forge and settings.profile != "default" and args.forge != settings.forge:
            raise ValueError("repository forge conflicts with profile")
        if settings.storage == "agent-memory" and args.command == "next" and not settings.has_repo_entry:
            raise flows.FlowError(REPO_ENTRY_GUIDE)
        if args.command == "doc":
            return run_doc(
                args,
                settings,
                effective_env,
                lambda: make_tracker(settings, effective_env, templates=_TEMPLATES_DIR, check_workspace=True).tracker,
                out=sys.stdout,
                err=sys.stderr,
            )
        if args.command == "fact":
            print(make_record_store(settings).add_fact(args.text, args.ref, date.today()))
            return 0
        if args.command == "decide" and settings.storage == "agent-memory" and not settings.has_repo_entry:
            raise flows.FlowError(REPO_ENTRY_GUIDE)
        bundle = make_tracker(settings, effective_env, templates=_TEMPLATES_DIR, check_workspace=True)
        today = date.today()

        if args.command == "next":
            tracker: WorkTracker = bundle.tracker
            project = (
                flows.default_project(repo, tracker)
                if settings.storage == "repo-ledger"
                else flows.project_from_settings(settings, tracker)
            )
            print(
                work.render_next(
                    tracker,
                    project,
                    make_record_store(settings),
                    datetime.now(timezone.utc),
                    docs=_doc_watch(settings, effective_env),
                    doc_titles=hub_doc_titles(repo.root, effective_env),
                )
            )
            return 0

        if args.command == "work":
            watch = _doc_watch(settings, effective_env) if args.work_command in ("verify", "end") else None
            return _run_work(args, bundle.tracker, watch)

        if args.command == "init":
            cfg = flows.init_repo(
                repo,
                bundle.documents,
                settings.tracker_conn.workspace,
                _TEMPLATES_DIR,
                today,
                forge=args.forge or settings.forge,
            )
            print(f"초기화 완료: {cfg.default_project().key} ({cfg.workspace})")
            return 0

        if args.command == "migrate":
            run_migrate = run_preview if args.migrate_command == "preview" else run_apply
            return run_migrate(
                Path(args.file),
                repo,
                bundle.documents,
                bundle.migration,
                lambda: flows.default_project(repo, bundle.tracker).id,
                effective_env,
            )

        if args.command == "plan":
            if args.plan_command == "new":
                res = flows.plan_new(repo, bundle.documents, args.title, args.key, _TEMPLATES_DIR, today)
                print(f"생성 완료: {args.key} ({res.decision_id})")
                return 0
            if args.plan_command == "check":
                return _run_plan_check(repo, bundle.documents, args.project, args.as_json, token)
            if args.plan_command == "get":
                body = flows.plan_get(repo, bundle.documents, args.key, args.doc)
                sys.stdout.write(body)
                return 0
            if args.plan_command == "put":
                body_html = Path(args.from_file).read_text(encoding="utf-8")
                updated_at = flows.plan_put(repo, bundle.documents, args.key, args.doc, body_html)
                print(f"갱신 완료: {args.key} {args.doc} ({updated_at})")
                return 0

        if args.command == "decide":
            body_html = Path(args.body_file).read_text(encoding="utf-8")
            print(flows.decide_for_settings(settings, bundle.documents, args.title, args.project, body_html, today))
            return 0

        _emit_error("지원하지 않는 명령", token)
        return 1
    except flows.SecretFound as exc:
        emit(str(exc))
        return 4
    except ConflictError as exc:
        emit(str(exc))
        return 3
    except UnsupportedError as exc:
        emit(str(exc))
        return 5
    except ServiceError as exc:
        emit(str(exc))
        return 2
    except OSError as exc:
        emit(str(exc) if connections else "설정을 읽을 수 없습니다")
        return 1
    except (flows.FlowError, work.WorkError, MiniYamlError, ValueError) as exc:
        emit(str(exc))
        return 1
