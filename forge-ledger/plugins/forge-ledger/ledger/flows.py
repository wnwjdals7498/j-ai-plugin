from __future__ import annotations

import re
import shutil
import subprocess  # nosec B404 # git 저장소 루트 조회용(shell=False)
from dataclasses import dataclass, replace
from datetime import date
from pathlib import Path
from typing import TYPE_CHECKING, Optional, Sequence

from ledger import oscompat
from ledger.adapters import ProjectInfo, WorkTracker
from ledger.config import LedgerConfig, PlaneProject, load_config, save_config
from ledger.documents import DocumentStore, PlanDoc, PlanStore
from ledger.errors import FlowError as FlowError, SecretFound as SecretFound
from ledger.history import HistoryEntry, format_entry, new_decision_id, parse_history
from ledger.records import AgentMemoryStore, RepoLedgerStore, _safe_field, require_clean
from ledger.secrets import find_secrets
from ledger.profiles import REPO_ENTRY_GUIDE
from ledger.sections import split_md_sections
from ledger.spec import DOC_BY_CODE, METHOD_VERSION, TEMPLATE_FOR

if TYPE_CHECKING:
    from ledger.settings import RepoSettings

_MAX_KEY_LEN = 12


def resolve_path(path: Path) -> Path:
    try:
        try:
            return path.resolve(strict=True)
        except FileNotFoundError:
            return path.resolve(strict=False)
    except (OSError, RuntimeError):
        raise ValueError("저장소 경로를 확인할 수 없습니다") from None


@dataclass
class Repo:
    """로컬 작업 저장소 정보."""

    root: Path
    name: str

    def require_config(self) -> LedgerConfig:
        path = self.root / ".ledger" / "ledger.yml"
        if not path.is_file():
            raise FlowError("초기화되지 않은 저장소: .ledger/ledger.yml 없음")
        return load_config(path)

    @classmethod
    def at(cls, root: Path) -> Repo:
        """root를 그대로 저장소 루트로 쓴다."""
        resolved = resolve_path(root)
        return cls(root=resolved, name=resolved.name)

    @classmethod
    def discover(cls, start: Path, *, strict_config: bool = False) -> Repo:
        """`start`에서 git 최상위까지 올라가며 `.ledger/ledger.yml`이 있는 가장 가까운 폴더를 루트로 쓴다.

        큰 저장소의 하위 폴더가 `.ledger/`를 가질 수 있다. 없으면 git 최상위이고, git 저장소가 아니면 `start`다.
        """
        current = resolve_path(start)
        top = git_toplevel(start)
        if top is None:
            return cls.at(current)
        for folder in (current, *current.parents):
            config = folder / ".ledger" / "ledger.yml"
            if config.is_file() or (strict_config and (config.exists() or config.is_symlink())):
                return cls.at(folder)
            if folder == top:
                break
        return cls.at(top)


def git_toplevel(start: Path) -> Optional[Path]:
    """`start`가 속한 git 작업 트리의 최상위 폴더. git 저장소가 아니면 `None`이다."""
    try:
        proc = subprocess.run(  # nosec B603 B607 # 고정 git rev-parse 명령 실행(shell=False)
            ["git", "rev-parse", "--show-toplevel"],
            cwd=start,
            capture_output=True,
            text=True,
            encoding=oscompat.text_encoding(),
            check=False,
        )
    except OSError:
        return None
    if proc.returncode != 0 or not proc.stdout.strip():
        return None
    return Path(proc.stdout.strip()).resolve()


@dataclass
class PlanNewResult:
    """plan_new 실행 결과."""

    project_id: str
    item_ids: dict[str, str]
    decision_id: str


def maintenance_key(repo_name: str, taken: set[str]) -> str:
    """저장소 이름과 사용 중인 키 집합으로 유지보수 프로젝트 키를 정한다."""
    taken_upper = {k.upper() for k in taken}
    cleaned = re.sub(r"[^A-Z0-9]", "", repo_name.upper())
    prefix = cleaned[:4] or "REPO"
    base = f"{prefix}M"
    if base not in taken_upper:
        return base
    n = 2
    while True:
        suffix = str(n)
        if len(base) + len(suffix) <= _MAX_KEY_LEN:
            candidate = f"{base}{suffix}"
        else:
            keep = _MAX_KEY_LEN - len(suffix)
            candidate = f"{prefix[: keep - 1]}M{suffix}" if keep >= 1 else suffix[:_MAX_KEY_LEN]
        if candidate not in taken_upper:
            return candidate
        n += 1


def _ledger_dir(repo: Repo) -> Path:
    return repo.root / ".ledger"


def _require_registered_key(cfg: LedgerConfig, key: str) -> None:
    if not any(p.key == key for p in cfg.projects):
        raise FlowError(f"등록되지 않은 프로젝트 키: {key}")


def _existing_history_ids(history_path: Path) -> set[str]:
    if not history_path.is_file():
        return set()
    return {entry.ref_id for entry in parse_history(history_path.read_text(encoding="utf-8"))}


def default_project(repo: Repo, tracker: WorkTracker) -> ProjectInfo:
    """설정된 기본 프로젝트를 작업 관리 도구에서 찾는다."""
    cfg = repo.require_config()
    try:
        key = cfg.default_project().key
    except LookupError as exc:
        raise FlowError("기본 프로젝트가 설정되지 않음") from exc
    project = tracker.find_project(key)
    if project is None:
        raise FlowError(f"{tracker.display_name} 프로젝트 없음: {key}")
    return project


def project_from_settings(settings: RepoSettings, tracker: WorkTracker) -> ProjectInfo:
    """판정된 설정의 기본 프로젝트를 작업 관리 도구에서 찾는다."""
    key = next((project.key for project in settings.projects if project.default), None)
    if key is None:
        raise FlowError("기본 프로젝트가 설정되지 않음")
    project = tracker.find_project(key)
    if project is None:
        raise FlowError(f"{tracker.display_name} 프로젝트 없음: {key}")
    return project


def _copy_ledger_templates(templates: Path, ledger_dir: Path) -> None:
    src_root = templates / "ledger"
    for src in sorted(src_root.rglob("*")):
        if not src.is_file():
            continue
        rel = src.relative_to(src_root)
        dst = ledger_dir / rel
        if not dst.exists():
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(src, dst)


def _check_secrets(*texts: str) -> None:
    found: set[str] = set()
    for text in texts:
        found.update(find_secrets(text))
    if found:
        raise SecretFound(f"비밀값 감지: {', '.join(sorted(found))}")


def _append_error_note(exc: Exception, note: str) -> Exception:
    message = f"{exc}{note}"
    try:
        return type(exc)(message)
    except Exception:
        exc.args = (message,)
        return exc


def _restore_ledger_yml(cfg_path: Path, previous_bytes: bytes, key: str, exc: Exception) -> Exception:
    try:
        cfg_path.write_bytes(previous_bytes)
    except Exception:
        return _append_error_note(exc, f" (ledger.yml 복원 실패: {key} 항목 수동 삭제 필요)")
    return exc


def _rollback_project(store: PlanStore, project_id: str, key: str, exc: Exception) -> Exception:
    try:
        store.delete_project(project_id)
    except Exception:
        return _append_error_note(exc, f" (정리 실패: {store.display_name} 프로젝트 {key} 수동 삭제 필요)")
    return exc


def init_repo(
    repo: Repo,
    store: PlanStore,
    workspace: str,
    templates: Path,
    today: date,
    *,
    forge: str = "gitea",
) -> LedgerConfig:
    """Plane 유지보수 프로젝트를 먼저 만든 뒤 로컬 .ledger/ 뼈대와 설정을 쓴다."""
    _ = today
    ledger_dir = _ledger_dir(repo)
    cfg_path = ledger_dir / "ledger.yml"
    if cfg_path.exists():
        raise FlowError("이미 초기화된 저장소입니다: .ledger/ledger.yml")

    title = store.normalize_title(f"{repo.name} 유지보수")
    _check_secrets(repo.name, title, workspace)

    store.check_scaffold(["DECISION"])

    existing_projects = store.list_project_infos()
    taken = {p.identifier.upper() for p in existing_projects}
    key = maintenance_key(repo.name, taken)

    project = store.create_project(title, key)
    project_id = project.id
    try:
        store.create_plan_scaffold(project_id, ["DECISION"], start_cycle=False)

        _copy_ledger_templates(templates, ledger_dir)
        RepoLedgerStore(repo.root).ensure_history()

        cfg = LedgerConfig(
            method_version=METHOD_VERSION,
            forge=forge,
            workspace=workspace,
            projects=[PlaneProject(key=key, title=title, default=True)],
        )
        save_config(cfg, cfg_path)
    except Exception as exc:
        rolled = _rollback_project(store, project_id, key, exc)
        if rolled is exc:
            raise
        raise rolled from exc
    return cfg


def plan_new(
    repo: Repo,
    store: PlanStore,
    title: str,
    key: str,
    templates: Path,
    today: date,
) -> PlanNewResult:
    """단위 프로젝트를 Plane에 만들고 ledger.yml과 history.md에 기록한다."""
    if not store.valid_key(key):
        raise FlowError(f"프로젝트 키 규칙 위반: {key}")
    raw_title = title
    title = store.normalize_title(raw_title)
    _check_secrets(raw_title, title)
    if not title:
        raise FlowError(f"제목에 {store.display_name} 프로젝트 이름으로 쓸 수 있는 글자가 없습니다")
    cfg = repo.require_config()
    _check_secrets(cfg.workspace)
    if any(p.key == key for p in cfg.projects):
        raise FlowError(f"이미 붙은 키: {key}")

    containers = list(TEMPLATE_FOR)
    store.check_scaffold(containers)

    project = store.create_project(title, key)
    project_id = project.id
    ledger_dir = _ledger_dir(repo)
    cfg_path = ledger_dir / "ledger.yml"
    previous_cfg_bytes: Optional[bytes] = None
    try:
        docs = store.create_plan_scaffold(project_id, containers, start_cycle=True)
        item_ids = {container: doc.item_id for container, doc in docs.items()}
        prd_item = docs.get("PRD")
        if prd_item is None:
            raise FlowError("PRD 항목 생성 실패")

        previous_cfg_bytes = cfg_path.read_bytes()
        cfg.projects.append(PlaneProject(key=key, title=title, default=False))
        save_config(cfg, cfg_path)

        history_path = ledger_dir / "history.md"
        decision_id = new_decision_id(today, _existing_history_ids(history_path))
        detail = store.history_ref(key, prd_item)
        entry = HistoryEntry(
            date=today.isoformat(),
            kind="decision",
            ref_id=decision_id,
            projects=key,
            title=f"단위 프로젝트 {key} 시작",
            detail=detail,
        )
        RepoLedgerStore(repo.root).add_history(entry)
    except Exception as exc:
        rolled = exc
        if previous_cfg_bytes is not None:
            rolled = _restore_ledger_yml(cfg_path, previous_cfg_bytes, key, rolled)
        rolled = _rollback_project(store, project_id, key, rolled)
        if rolled is exc:
            raise
        raise rolled from exc
    return PlanNewResult(project_id=project_id, item_ids=item_ids, decision_id=decision_id)


def plan_get(repo: Repo, docs: DocumentStore, key: str, code: str) -> str:
    """문서 코드에 해당하는 절 본문을 읽는다."""
    doc = DOC_BY_CODE.get(code)
    if doc is None:
        raise FlowError(f"알 수 없는 문서 코드: {code}")

    if doc.scope == "repo":
        path = repo.root / doc.container
        if not path.is_file():
            raise FlowError(f"파일 없음: {doc.container}")
        md_sections = split_md_sections(path.read_text(encoding="utf-8"))
        if code not in md_sections:
            raise FlowError(f"절 없음: {code}")
        return md_sections[code]

    cfg = repo.require_config()
    _require_registered_key(cfg, key)
    section = docs.require_container(key, doc.container).section(code)
    if section is None:
        raise FlowError(f"절 없음: {code}")
    return section.source


def plan_put(repo: Repo, docs: DocumentStore, key: str, code: str, body_html: str) -> str:
    """단위 문서의 지정 절을 갱신하고 새 updated_at을 돌려준다."""
    doc = DOC_BY_CODE.get(code)
    if doc is None:
        raise FlowError(f"알 수 없는 문서 코드: {code}")
    if doc.scope == "repo":
        raise FlowError(f"저장소 문서는 .ledger/ 파일을 직접 고친다: {doc.container}")

    found = find_secrets(body_html)
    if found:
        raise SecretFound(f"비밀값 감지: {', '.join(found)}")

    cfg = repo.require_config()
    _require_registered_key(cfg, key)
    document = docs.require_container(key, doc.container)
    try:
        updated = docs.replace_section(document, code, body_html)
    except KeyError:
        raise FlowError(f"절 없음: {code}") from None
    return updated.revision


def _decision_target(projects: Sequence[PlaneProject], project: str) -> str:
    if project == "*":
        target = next((item.key for item in projects if item.default), None)
        if target is None:
            raise FlowError("기본 프로젝트가 설정되지 않음")
        return target
    if not any(item.key == project for item in projects):
        raise FlowError(f"등록되지 않은 프로젝트 키: {project}")
    return project


def decision_item(repo: Repo, docs: DocumentStore, projects: str) -> tuple[str, PlanDoc]:
    """결정이 들어갈 문서와 프로젝트 키를 읽는다."""
    target_key = _decision_target(repo.require_config().projects, projects)
    return target_key, docs.require_container(target_key, "DECISION")


def record_decision(repo: Repo, docs: DocumentStore, entry: HistoryEntry, body: str) -> HistoryEntry:
    return append_decision(repo, docs, entry, body)[0]


def _append_decision(
    repo: Repo, docs: DocumentStore, entry: HistoryEntry, body: str, projects: Optional[Sequence[PlaneProject]]
) -> tuple[HistoryEntry, PlanDoc]:
    # 원격 문서를 바꾸기 전에 입력의 노출과 이력 행 형식을 검사한다.
    _check_secrets(entry.title, entry.detail, body)
    format_entry(entry)
    if projects is None:
        target_key, doc = decision_item(repo, docs, entry.projects)
    else:
        target_key = _decision_target(projects, entry.projects)
        doc = docs.require_container(target_key, "DECISION")
    updated = docs.append_section(doc, f"{entry.ref_id} {entry.title}", body)
    detail = " · ".join(part for part in (entry.detail, docs.history_ref(target_key, updated)) if part)
    recorded = replace(entry, detail=detail)
    RepoLedgerStore(repo.root).add_history(recorded)
    return recorded, updated


def append_decision(repo: Repo, docs: DocumentStore, entry: HistoryEntry, body: str) -> tuple[HistoryEntry, PlanDoc]:
    return _append_decision(repo, docs, entry, body, None)


def decide(
    repo: Repo,
    docs: DocumentStore,
    title: str,
    project: str,
    body_html: str,
    today: date,
    *,
    _projects: Optional[Sequence[PlaneProject]] = None,
) -> HistoryEntry:
    """결정 항목을 Plane '[계획서] 결정'에 추가하고 history.md에 한 줄을 남긴다."""
    found = find_secrets(f"{title}\n{body_html}")
    if found:
        raise SecretFound(f"비밀값 감지: {', '.join(found)}")
    if any(ch in title for ch in ("|", "\n", "\r")):
        raise FlowError("제목에 사용할 수 없는 문자가 있음")

    ref_id = new_decision_id(today, _existing_history_ids(_ledger_dir(repo) / "history.md"))
    entry = HistoryEntry(
        date=today.isoformat(),
        kind="decision",
        ref_id=ref_id,
        projects=project,
        title=title,
        detail="",
    )
    if _projects is None:
        return record_decision(repo, docs, entry, body_html)
    return _append_decision(repo, docs, entry, body_html, _projects)[0]


def decide_for_settings(
    settings: RepoSettings, docs: DocumentStore, title: str, project: str, body: str, today: date
) -> str:
    if settings.storage != "agent-memory":
        # 설정을 읽지 못한 경우 기존 오류와 우선순위를 유지한다.
        projects = settings.projects if settings.projects else None
        entry = decide(settings.repo, docs, title, project, body, today, _projects=projects)
        return f"결정 기록 완료: {entry.ref_id} ({entry.projects})"
    require_clean(title, body, project, settings.repo.name)
    _safe_field(project)
    if any(ch in title for ch in ("|", "\n", "\r")):
        raise FlowError("제목에 사용할 수 없는 문자가 있음")
    if not settings.has_repo_entry:
        raise FlowError(REPO_ENTRY_GUIDE)
    target = _decision_target(settings.projects, project)
    memory = AgentMemoryStore(
        settings.repo.name, settings.instructions, search_line=settings.search_line, decision_body=body
    )
    doc = docs.require_container(target, "DECISION")
    existing = set(re.findall(r"D-\d{6}-[0-9a-fA-F]{4}", doc.raw))
    entry = HistoryEntry(today.isoformat(), "decision", new_decision_id(today, existing), project, title, "")
    # 기록 안내의 형식 오류는 원격 문서를 갱신하기 전에 검사한다.
    memory.add_history(entry)
    updated = docs.append_section(doc, f"{entry.ref_id} {title}", body)
    return memory.add_history(replace(entry, detail=docs.history_ref(target, updated)))
