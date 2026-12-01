from __future__ import annotations

import re
import shutil
import subprocess  # nosec B404 # git 저장소 루트 조회용(shell=False)
from dataclasses import dataclass, replace
from datetime import date
from pathlib import Path
from typing import Any, Optional

from ledger.adapters import ProjectInfo, WorkTracker
from ledger.documents import DocumentStore, PlanStore
from ledger.config import LedgerConfig, PlaneProject, load_config, save_config
from ledger.history import HistoryEntry, append_entry, empty_history, format_entry, new_decision_id, parse_history
from ledger.plane import PlaneLike
from ledger.secrets import find_secrets
from ledger.sections import append_html_section, split_md_sections
from ledger.spec import DOC_BY_CODE, METHOD_VERSION, TEMPLATE_FOR, UNIT_ITEMS

_MAX_KEY_LEN = 12


class FlowError(Exception):
    """작업 흐름 규칙 위반 또는 상태 오류."""


class SecretFound(FlowError):
    """문서 본문에서 비밀값 패턴이 감지되었을 때 발생한다."""


@dataclass
class Repo:
    """로컬 작업 저장소 정보."""

    root: Path
    name: str

    @classmethod
    def at(cls, root: Path) -> Repo:
        """root를 그대로 저장소 루트로 쓴다."""
        resolved = root.resolve()
        return cls(root=resolved, name=resolved.name)

    @classmethod
    def discover(cls, start: Path) -> Repo:
        """`start`에서 git 최상위까지 올라가며 `.ledger/ledger.yml`이 있는 가장 가까운 폴더를 루트로 쓴다.

        큰 저장소의 하위 폴더가 `.ledger/`를 가질 수 있다. 없으면 git 최상위이고, git 저장소가 아니면 `start`다.
        """
        current = start.resolve()
        top = git_toplevel(start)
        if top is None:
            return cls.at(current)
        for folder in (current, *current.parents):
            if (folder / ".ledger" / "ledger.yml").is_file():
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


def _load_repo_config(repo: Repo) -> LedgerConfig:
    path = _ledger_dir(repo) / "ledger.yml"
    if not path.is_file():
        raise FlowError("초기화되지 않은 저장소: .ledger/ledger.yml 없음")
    return load_config(path)


def _require_registered_key(cfg: LedgerConfig, key: str) -> None:
    if not any(p.key == key for p in cfg.projects):
        raise FlowError(f"등록되지 않은 프로젝트 키: {key}")


def _existing_history_ids(history_path: Path) -> set[str]:
    if not history_path.is_file():
        return set()
    return {entry.ref_id for entry in parse_history(history_path.read_text(encoding="utf-8"))}


def _find_project_id(client: PlaneLike, key: str) -> str:
    for proj in client.list_projects():
        if proj.get("identifier") == key:
            return str(proj["id"])
    raise FlowError(f"Plane 프로젝트 없음: {key}")


def default_project(repo: Repo, tracker: WorkTracker) -> ProjectInfo:
    """설정된 기본 프로젝트를 작업 관리 도구에서 찾는다."""
    cfg = _load_repo_config(repo)
    try:
        key = cfg.default_project().key
    except LookupError as exc:
        raise FlowError("기본 프로젝트가 설정되지 않음") from exc
    project = tracker.find_project(key)
    if project is None:
        raise FlowError(f"{tracker.display_name} 프로젝트 없음: {key}")
    return project


def default_project_id(repo: Repo, client: PlaneLike) -> str:
    """`ledger.yml`의 기본 프로젝트(`init`이 만든 유지보수 프로젝트)의 Plane id."""
    cfg = _load_repo_config(repo)
    try:
        key = cfg.default_project().key
    except LookupError as exc:
        raise FlowError("기본 프로젝트가 설정되지 않음") from exc
    return _find_project_id(client, key)


def _find_container_item(client: PlaneLike, project_id: str, container: str) -> dict[str, Any]:
    expected_name = UNIT_ITEMS[container]
    for item in client.list_items(project_id):
        if item.get("name") == expected_name:
            return item
    raise FlowError(f"계획서 항목 없음: {expected_name}")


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
        history_path = ledger_dir / "history.md"
        if not history_path.exists():
            history_path.parent.mkdir(parents=True, exist_ok=True)
            history_path.write_text(empty_history(), encoding="utf-8")

        cfg = LedgerConfig(
            method_version=METHOD_VERSION,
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
    cfg = _load_repo_config(repo)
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
        append_entry(history_path, entry)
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

    cfg = _load_repo_config(repo)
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

    cfg = _load_repo_config(repo)
    _require_registered_key(cfg, key)
    document = docs.require_container(key, doc.container)
    try:
        updated = docs.replace_section(document, code, body_html)
    except KeyError:
        raise FlowError(f"절 없음: {code}") from None
    return updated.revision


def decision_item(repo: Repo, client: PlaneLike, projects: str) -> tuple[str, str, str, dict[str, Any]]:
    """결정이 들어갈 '[계획서] 결정' 항목을 읽는다. `*`는 기본 프로젝트다.

    (프로젝트 키, 프로젝트 id, 항목 id, 방금 읽은 항목)을 돌려준다.
    """
    cfg = _load_repo_config(repo)
    if projects == "*":
        try:
            target_key = cfg.default_project().key
        except LookupError as exc:
            raise FlowError("기본 프로젝트가 설정되지 않음") from exc
    else:
        _require_registered_key(cfg, projects)
        target_key = projects

    project_id = _find_project_id(client, target_key)
    listed = _find_container_item(client, project_id, "DECISION")
    item_id = str(listed["id"])
    return target_key, project_id, item_id, client.get_item(project_id, item_id)


def plane_ref(project_key: str, item: dict[str, Any]) -> str:
    """이력의 상세 칸에 남기는 Plane 참조."""
    return f"plane:{project_key}-{item['sequence_id']}@{item['updated_at']}"


def record_decision(repo: Repo, client: PlaneLike, entry: HistoryEntry, body_html: str) -> HistoryEntry:
    """`entry`의 결정 절을 Plane에 덧붙이고 history.md에 한 줄을 남긴다.

    남긴 줄(상세 칸 뒤에 Plane 참조를 붙인 것)을 돌려준다.
    """
    return append_decision(repo, client, entry, body_html)[0]


def append_decision(repo: Repo, client: PlaneLike, entry: HistoryEntry, body_html: str) -> tuple[HistoryEntry, str]:
    """`record_decision`과 같이 쓰고, Plane이 저장 응답으로 돌려준 항목 HTML도 함께 낸다."""
    _check_secrets(entry.title, entry.detail, body_html)
    format_entry(entry)  # 이력 한 줄로 쓸 수 없는 값은 Plane에 쓰기 전에 거른다.

    target_key, project_id, item_id, item = decision_item(repo, client, entry.projects)
    new_html = append_html_section(str(item.get("description_html", "")), f"{entry.ref_id} {entry.title}", body_html)
    updated = client.update_item_description(
        project_id,
        item_id,
        new_html,
        expected_updated_at=str(item["updated_at"]),
    )

    detail = " · ".join(part for part in (entry.detail, plane_ref(target_key, updated)) if part)
    recorded = replace(entry, detail=detail)
    append_entry(_ledger_dir(repo) / "history.md", recorded)
    return recorded, str(updated.get("description_html") or new_html)


def decide(
    repo: Repo,
    client: PlaneLike,
    title: str,
    project: str,
    body_html: str,
    today: date,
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
    return record_decision(repo, client, entry, body_html)
