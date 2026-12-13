"""S1 수치 계산과 글 출력. 화면·API·`status`·SessionStart가 함께 쓰며 HubStore만 읽는다(설계 6.4)."""

from __future__ import annotations

import re
from datetime import date, datetime, timedelta, timezone
from typing import Any, Optional, Sequence

from ledger.hubstore import WORKSPACE_REPO_ID, HubStore, RepoRow, RunRow

CI_WINDOW = 50
PENDING_1ST = ("missing_docs", "penpot_changes", "open_alerts", "unclassified")
STATE_LABELS = {
    "ok": "정상",
    "stale": "수집 지연",
    "failed": "연결 실패",
    "partial": "일부 실패",
    "skipped": "토큰 없음",
    "never": "수집 전",
    "running": "수집 중",
}

_PATH_MISSING_LABEL = "경로 없음"  # `skipped`의 다른 이유(error_kind=path_missing)
_STALE_GRACE_SECONDS = 300
_SOURCE_NAMES = {"gitea": "Gitea", "gitlab": "GitLab", "plane": "Plane", "outline": "Outline"}
_PENDING_NAMES = {
    "missing_docs": "빠진 문서",
    "penpot_changes": "Penpot 변경",
    "open_alerts": "열린 알림",
    "unclassified": "미분류",
}
_EMPTY_TEXT = "등록된 저장소 없음 — ledger sync로 등록하세요"
_DONE_KINDS = ("completed", "canceled")
_PRIORITY_RANK = {"urgent": 0, "high": 1, "medium": 2, "low": 3}
_READY_SHOWN = 5  # 글 출력에 보이는 병렬 시작 가능 작업 수
_WORK_CODE_RE = re.compile(r"^[A-Z0-9]{1,12}-[1-9][0-9]*$")
_HEX_RE = re.compile(r"^[0-9a-f]{7,64}$")


def _stamp(moment: datetime) -> str:
    return moment.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _moment(stamp: str) -> datetime:
    return datetime.strptime(stamp, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)


def count_ci_failures(runs: Sequence[dict[str, Any]], open_pulls: set[int], default_branch: str) -> int:
    """(대상, 워크플로)마다 최신 완료 실행이 실패면 1로 센다. 대상은 열린 PR과 기본 브랜치 push다."""
    latest: dict[tuple[Optional[int], str], str] = {}  # (PR 번호, 기본 브랜치는 None; 워크플로) → conclusion
    for run in sorted(runs, key=lambda item: item["run_number"], reverse=True)[:CI_WINDOW]:
        if run["status"] != "completed":
            continue
        targets: list[Optional[int]] = [number for number in run["pull_numbers"] if number in open_pulls]
        if run["event"] == "push" and run["ref"] == f"refs/heads/{default_branch}":
            targets.append(None)
        for target in targets:
            latest.setdefault((target, run["workflow"]), run["conclusion"])
    return sum(1 for conclusion in latest.values() if conclusion == "failure")


def source_state(last: Optional[RunRow], last_good: Optional[RunRow], now: datetime, interval_s: int) -> str:
    """수집 상태. `last_good`은 결과가 ok·partial인 마지막 실행이다.

    결과 없는 실행이 대조 주기 + 여유 안에 시작했으면 지금 도는 중이므로 `running`이다. 그보다 오래 결과 없이 남은
    행(비정상 종료)은 도는 중으로 보지 않고, 결과가 없으므로 직전 성공으로 판단한다.
    """
    if last is not None and not last.result:
        if now - _moment(last.started_at) <= timedelta(seconds=interval_s + _STALE_GRACE_SECONDS):
            return "running"
        last = last_good
    if last is None:
        return "never"
    if last.result in ("failed", "skipped"):
        return last.result
    if last_good is not None and last_good.finished_at is not None:
        if now - _moment(last_good.finished_at) > timedelta(seconds=interval_s + _STALE_GRACE_SECONDS):
            return "stale"
    return "partial" if last.result == "partial" else "ok"


def _source_status(store: HubStore, repo_id: int, source: str, now: datetime, interval_s: int) -> dict[str, Any]:
    last = store.last_run(repo_id, source)
    last_good = store.last_good_run(repo_id, source)
    state = source_state(last, last_good, now, interval_s)
    label = STATE_LABELS[state]
    if state == "skipped" and last is not None and last.error_kind == "path_missing":
        label = _PATH_MISSING_LABEL
    return {
        "state": state,
        "label": label,
        "last_ok_at": None if last_good is None else last_good.finished_at,
        "last_result": None if last is None else last.result,
        "api_calls": 0 if last is None else last.api_calls,
    }


def _sources_of(store: HubStore, repo: RepoRow) -> tuple[tuple[str, str], ...]:
    """저장소가 모으는 소스. `ledger.yml`이 없으면 Plane 상태를 보이지 않는다(토큰 문제로 오해되지 않게).

    문서(Outline) 소스는 한 번이라도 대조한 저장소에만 있다.
    """
    sources = [("forge", repo.forge)]
    if repo.tracker_workspace:
        sources.append(("tracker", repo.tracker))
    if store.last_run(repo.id, "docs") is not None:
        sources.append(("docs", "outline"))
    return tuple(sources)


def _projects(store: HubStore, repo_id: int, today: date) -> list[dict[str, Any]]:
    cycles: dict[Optional[str], dict[str, Any]] = {}
    for view in store.entities(repo_id, "cycle"):
        end_date = view.attrs["end_date"]
        cycles[view.parent_ext_key] = {
            "name": view.attrs["name"],
            "start_date": view.attrs["start_date"],
            "end_date": end_date,
            "completed": view.attrs["completed_issues"],
            "total": view.attrs["total_issues"],
            "gate_days": (date.fromisoformat(end_date[:10]) - today).days if end_date else None,
        }
    return [
        {
            "key": view.attrs["key"],
            "title": view.attrs["title"],
            "default": view.attrs["default"],
            "found": view.attrs["found"],
            "cycle": cycles.get(view.ext_key),
        }
        for view in store.entities(repo_id, "tracker_project")
    ]


def _work_items(store: HubStore, repo_id: int) -> dict[str, dict[str, Any]]:
    return {view.ext_key: view.attrs for view in store.entities(repo_id, "work_item")}


def started_items(store: HubStore, repo_id: int) -> list[str]:
    """진행 중(`started`) 작업을 `- <코드> <제목>` 줄로 낸다. 프로젝트·번호 순이다. 점유자·인계는 DB에 없다."""
    rows = [attrs for attrs in _work_items(store, repo_id).values() if attrs["state"] == "started"]

    def order(attrs: dict[str, Any]) -> tuple[str, int]:
        number = str(attrs["code"]).rpartition("-")[2]
        return (str(attrs["project"]), int(number) if number.isdecimal() else 0)

    return [f"- {attrs['code']} {attrs['title']}".rstrip() for attrs in sorted(rows, key=order)]


def doc_titles(store: HubStore, repo_id: int) -> dict[str, str]:
    """문서 `urlId` → 제목. 허브가 수집한 문서가 없으면 비어 있다."""
    return {view.ext_key: str(view.attrs.get("title", "")) for view in store.entities(repo_id, "doc")}


def parallel_ready(store: HubStore, repo_id: int) -> list[dict[str, Any]]:
    """지금 병렬로 시작할 수 있는 작업. `blocks` 선행이 모두 끝났고 `paused`·하위 항목이 없는 `unstarted` 작업이다.

    DB에 없는 선행(다른 프로젝트·읽지 못한 항목)은 끝나지 않은 것으로 본다. 선행이 하나도 없는데 `blocked`
    라벨이 있으면 사람이 막아 둔 것이므로 뺀다. 우선순위(urgent → low → none), 프로젝트, 번호 순이다.
    """
    items = _work_items(store, repo_id)
    blockers: dict[str, list[str]] = {}
    for link in store.links(repo_id, kind="blocks", to_kind="work_item"):
        blockers.setdefault(link.to_key, []).append(link.from_key)
    parents = {attrs["parent"] for attrs in items.values() if attrs.get("parent")}
    ready: list[dict[str, Any]] = []
    for code, attrs in items.items():
        labels = attrs.get("labels", [])
        if attrs["state"] != "unstarted" or "paused" in labels or code in parents:
            continue
        if not attrs.get("relations_at"):
            continue  # 관계 API를 아직 읽지 못한 항목은 선행을 알 수 없다(복원·전수 수집 중)
        before = blockers.get(code, [])
        if any(items.get(blocker, {}).get("state") not in _DONE_KINDS for blocker in before):
            continue
        if not before and "blocked" in labels:
            continue
        ready.append({"code": code, "title": attrs["title"], "priority": attrs["priority"]})

    def order(row: dict[str, Any]) -> tuple[int, str, int]:
        project, _, number = row["code"].rpartition("-")
        return (
            _PRIORITY_RANK.get(row["priority"], len(_PRIORITY_RANK)),
            project,
            int(number) if number.isdecimal() else 0,
        )

    return sorted(ready, key=order)


def doc_changes(store: HubStore, repo_id: int) -> list[dict[str, Any]]:
    """D8: 끝나지 않은 작업에 고정한 문서의 본문이 그 뒤 바뀐 것. 본문이 같으면 넣지 않는다."""
    docs = {view.ext_key: view.attrs for view in store.entities(repo_id, "doc")}
    items = _work_items(store, repo_id)
    rows = []
    for link in store.links(repo_id, kind="work_doc"):
        if items.get(link.from_key, {}).get("state") in _DONE_KINDS:
            continue
        url_id, _, pinned = link.to_key.partition("@")
        latest = docs.get(url_id)
        pinned_sha = link.extra.partition("sha256=")[2]
        if latest is None or not latest["sha256"] or not pinned.isdecimal():
            continue
        if latest["revision"] > int(pinned) and not latest["sha256"].startswith(pinned_sha):
            rows.append(
                {
                    "code": link.from_key,
                    "url_id": url_id,
                    "pinned": int(pinned),
                    "latest": latest["revision"],
                    "title": str(latest["title"]),
                }
            )
    return rows


def _change_line(row: dict[str, Any]) -> str:
    title = f" ({row['title']})" if row["title"] else ""
    return f"고정 문서 변경됨: {row['code']} {row['url_id']}@{row['pinned']} → 최신 @{row['latest']}{title}"


def doc_change_warnings(store: HubStore, repo_id: int) -> list[str]:
    """D8 경고 줄. 끝나지 않은 작업에 고정한 문서의 본문이 그 뒤 바뀌었으면 알린다."""
    return [_change_line(row) for row in doc_changes(store, repo_id)]


def sync_warnings(store: HubStore, repo: RepoRow) -> list[str]:
    """불완전 수집 경고(상한에 닿아 일부를 읽지 못한 소스)."""
    lines = []
    for role, text in (
        (
            "forge",
            "커밋 일부를 읽지 못함(상한) — ledger sync --full-commits 또는 outline.links_since_commit으로 시작 지점 지정",
        ),
        ("tracker", "작업 상세(관계·댓글)를 일부만 읽음 — ledger sync를 다시 실행하면 이어서 읽음"),
        ("docs", "문서 본문을 일부만 읽음 — ledger sync를 다시 실행하면 이어서 읽음"),
    ):
        last = store.last_good_run(repo.id, role)
        if last is not None and last.truncated:
            lines.append(f"불완전 동기화: {text}")
    return lines


def repo_summary(store: HubStore, repo: RepoRow, now: datetime, interval_s: int = 600) -> dict[str, Any]:
    pulls = store.entities(repo.id, "pull")
    waiting = [view.attrs for view in pulls if not view.attrs["draft"]]
    ages = [(now - _moment(attrs["created_at"])).days for attrs in waiting if attrs["created_at"]]
    runs = [view.attrs for view in store.entities(repo.id, "ci_run")]
    sources: dict[str, dict[str, Any]] = {}
    for role, source in _sources_of(store, repo):
        status = _source_status(store, repo.id, role, now, interval_s)
        sources[source] = {key: status[key] for key in ("state", "label", "last_ok_at")}
    return {
        "repo": f"{repo.owner}/{repo.name}",
        "html_url": repo.html_url,
        "projects": _projects(store, repo.id, now.astimezone(timezone.utc).date()),
        "open_issues": len(store.entities(repo.id, "issue")),
        "review_prs": {"count": len(waiting), "oldest_days": max(ages, default=None)},
        "ci_failures": count_ci_failures(runs, {int(view.ext_key) for view in pulls}, repo.default_branch),
        "ci_window": CI_WINDOW,
        "sources": sources,
        "last_sync_at": max((item["last_ok_at"] for item in sources.values() if item["last_ok_at"]), default=None),
        "parallel": parallel_ready(store, repo.id),
        "warnings": [*sync_warnings(store, repo), *doc_change_warnings(store, repo.id)],
        "pending": list(PENDING_1ST),
    }


def summary(store: HubStore, now: datetime, interval_s: int = 600) -> dict[str, Any]:
    return {
        "generated_at": _stamp(now),
        "interval_s": interval_s,
        "repos": [repo_summary(store, repo, now, interval_s) for repo in store.repos()],
    }


def health(store: HubStore, now: datetime, interval_s: int = 600) -> dict[str, Any]:
    return {
        "generated_at": _stamp(now),
        "sources": [
            {
                "repo": f"{repo.owner}/{repo.name}",
                "source": source,
                **_source_status(store, repo.id, role, now, interval_s),
            }
            for repo in store.repos()
            for role, source in _sources_of(store, repo)
        ],
    }


def _project_line(project: dict[str, Any]) -> str:
    head = f"  {project['key']} {project['title']}".rstrip()
    if not project["found"]:
        return f"{head}: 프로젝트 없음"
    cycle = project["cycle"]
    if cycle is None:
        return f"{head}: cycle 없음, 게이트 1 예정: -"
    gate = "-" if cycle["gate_days"] is None else f"{cycle['gate_days']}일"
    return f"{head}: {cycle['name']} {cycle['completed']}/{cycle['total']}, 게이트 1 예정: {gate}"


def _source_line(source: str, status: dict[str, Any]) -> str:
    line = f"  {_SOURCE_NAMES[source]}: {status['label']}"
    if status["last_ok_at"] is None:
        return line
    return f"{line} (마지막 성공 {status['last_ok_at']})"


def _parallel_lines(ready: list[dict[str, Any]]) -> list[str]:
    if not ready:
        return []
    shown = ", ".join(f"{row['code']} {row['title']}".rstrip() for row in ready[:_READY_SHOWN])
    more = f" 외 {len(ready) - _READY_SHOWN}건" if len(ready) > _READY_SHOWN else ""
    return [f"  병렬 시작 가능 {len(ready)}건: {shown}{more}"]


def _repo_lines(repo_sum: dict[str, Any]) -> list[str]:
    """저장소 하나의 본문. 잘려도 수치가 남도록 길이가 늘어나는 프로젝트 줄을 뒤에 둔다."""
    review = repo_sum["review_prs"]
    gitlab = "gitlab" in repo_sum["sources"]
    forge_name = "GitLab" if gitlab else "Gitea"
    review_name = "MR" if gitlab else "PR"
    oldest = "" if review["oldest_days"] is None else f" (가장 오래된 {review['oldest_days']}일)"
    return [
        f"  열린 결함 ({forge_name}): {repo_sum['open_issues']}",
        f"  리뷰 대기 {review_name}: {review['count']}{oldest}",
        f"  CI 실패: {repo_sum['ci_failures']} (최근 실행 {repo_sum['ci_window']}건 기준)",
        *(_source_line(source, status) for source, status in repo_sum["sources"].items()),
        *(_project_line(project) for project in repo_sum["projects"]),
        *_parallel_lines(repo_sum["parallel"]),
        *(f"  경고: {text}" for text in repo_sum["warnings"]),
        f"  1차에서 제공: {', '.join(_PENDING_NAMES[key] for key in repo_sum['pending'])}",
    ]


def render_text(summary: dict[str, Any]) -> str:
    if not summary["repos"]:
        return _EMPTY_TEXT
    return "\n\n".join("\n".join([repo["repo"], *_repo_lines(repo)]) for repo in summary["repos"])


def render_session(repo_sum: dict[str, Any], now: datetime, limit: int = 1500) -> str:
    synced = repo_sum["last_sync_at"]
    if synced is None:
        age = "수집 전"
    else:
        minutes = max(0, int((now - _moment(synced)).total_seconds() // 60))
        age = f"마지막 수집 {minutes}분 전"
    text = "\n".join([f"forge-ledger 허브: {repo_sum['repo']} ({age})", *_repo_lines(repo_sum)])
    if len(text) <= limit:
        return text
    return text[: limit - 1] + "…"


def worklog_view(store: HubStore, from_: date, to: date, user: Optional[str]) -> dict[str, Any]:
    keys = ("at", "date", "month", "author", "host", "source", "repo", "item", "text")
    entries = [
        {key: row.attrs[key] for key in keys}
        for row in store.entities(WORKSPACE_REPO_ID, "worklog")
        if from_.isoformat() <= row.attrs["date"] <= to.isoformat() and (user is None or row.attrs["author"] == user)
    ]
    entries.sort(key=lambda row: datetime.fromisoformat(row["at"]))
    return {"from": from_.isoformat(), "to": to.isoformat(), "entries": entries}


# --- 작업판: 대시보드 화면용 분류. 허브 DB의 work_item·link·doc·pull·ci_run만 읽는다. 네트워크 호출이 없다 ---

IDLE_HOURS = 24  # 진행 중 작업이 이 시간 넘게 Plane에서 갱신되지 않으면 "오래 멈춤"
_STARTED = "started"
_UNSTARTED = "unstarted"
_LANES = ("started", "ready", "blocked")


def _order_key(row: dict[str, Any]) -> tuple[int, str, int]:
    project, _, number = row["code"].rpartition("-")
    return (_PRIORITY_RANK.get(row["priority"], len(_PRIORITY_RANK)), project, int(number) if number.isdecimal() else 0)


def _age_seconds(stamp: str, now: datetime) -> Optional[int]:
    """Plane `updated_at`(소수 초가 붙은 UTC ISO)로부터 지난 초. 읽지 못하면 None."""
    try:
        moment = datetime.fromisoformat(stamp.replace("Z", "+00:00"))
    except ValueError:
        return None
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return max(0, int((now - moment).total_seconds()))


def _blockers_of(items: dict[str, dict[str, Any]], store: HubStore, repo_id: int) -> dict[str, list[dict[str, Any]]]:
    """작업 코드 → 선행 목록. 본문 `차단:`과 관계 API가 남긴 같은 관계는 한 번만 센다. 허브에 없는 선행은 `known`이 거짓이고 안 끝난 것으로 본다."""
    found: dict[str, dict[str, dict[str, Any]]] = {}
    for link in store.links(repo_id, kind="blocks", from_kind="work_item", to_kind="work_item"):
        attrs = items.get(link.from_key)
        found.setdefault(link.to_key, {})[link.from_key] = {
            "code": link.from_key,
            "title": "" if attrs is None else str(attrs["title"]),
            "state": "" if attrs is None else str(attrs["state"]),
            "known": attrs is not None,
            "open": attrs is None or attrs["state"] not in _DONE_KINDS,
        }
    return {code: sorted(rows.values(), key=lambda row: row["code"]) for code, rows in found.items()}


def _pull_ci(runs: Sequence[dict[str, Any]], number: int) -> str:
    """PR의 실행 결과: failure·pending·success·other, 실행이 없으면 빈 문자열.

    `count_ci_failures`와 같이 워크플로마다 따로 본다. 워크플로 하나라도 최신 완료 실행이 실패면 failure,
    아니면 아직 도는 실행이 있으면 pending, 모두 success면 success다.
    """
    latest: dict[str, dict[str, Any]] = {}  # 워크플로 → 최신 실행
    latest_done: dict[str, str] = {}  # 워크플로 → 최신 완료 실행의 conclusion
    for run in sorted((run for run in runs if number in run["pull_numbers"]), key=lambda run: run["run_number"]):
        latest[run["workflow"]] = run
        if run["status"] == "completed":
            latest_done[run["workflow"]] = str(run["conclusion"])
    if not latest:
        return ""
    if "failure" in latest_done.values():
        return "failure"
    if any(run["status"] != "completed" for run in latest.values()):
        return "pending"
    return "success" if all(value == "success" for value in latest_done.values()) else "other"


def _pulls_by_code(store: HubStore, repo_id: int, codes: Sequence[str]) -> dict[str, list[dict[str, Any]]]:
    """작업 코드 → 제목에 그 코드가 들어간 열린 PR. DB에 작업-PR 관계가 없어 제목으로만 잇는다."""
    pulls = [view.attrs for view in store.entities(repo_id, "pull")]
    if not pulls:
        return {}
    runs = [view.attrs for view in store.entities(repo_id, "ci_run")]
    found: dict[str, list[dict[str, Any]]] = {}
    for code in codes:
        pattern = re.compile(rf"(?<![A-Za-z0-9-]){re.escape(code)}(?![A-Za-z0-9])")
        rows = [
            {
                "number": pull["number"],
                "title": str(pull["title"]),
                "draft": bool(pull["draft"]),
                "ci": _pull_ci(runs, pull["number"]),
            }
            for pull in pulls
            if pattern.search(str(pull["title"]))
        ]
        if rows:
            found[code] = rows
    return found


def _board_card(
    attrs: dict[str, Any],
    blockers: list[dict[str, Any]],
    docs: list[dict[str, Any]],
    pulls: list[dict[str, Any]],
    now: datetime,
) -> dict[str, Any]:
    age = _age_seconds(str(attrs.get("updated_at", "")), now)
    started = attrs["state"] == _STARTED
    return {
        "code": attrs["code"],
        "title": str(attrs["title"]),
        "state": attrs["state"],
        "priority": attrs["priority"],
        "labels": list(attrs.get("labels", [])),
        "updated_age_s": age,
        "idle": started and age is not None and age > IDLE_HOURS * 3600,
        "blockers": blockers,
        "label_blocked": not blockers and "blocked" in attrs.get("labels", []),
        "docs": docs,
        "pulls": pulls,
    }


def _classify(attrs: dict[str, Any], blockers: list[dict[str, Any]], parents: set[str]) -> str:
    """`started`·`ready`·`blocked` 중 칸을, 어디에도 넣지 않을 작업은 빈 문자열을 낸다."""
    labels = attrs.get("labels", [])
    if attrs["state"] == _STARTED:
        return "started"
    if attrs["state"] != _UNSTARTED:
        return ""
    if "paused" in labels or attrs["code"] in parents:
        return ""  # 보류·하위 항목이 있는 상위 작업은 선행이 있어도 세 칸에 넣지 않는다
    if any(row["open"] for row in blockers) or (not blockers and "blocked" in labels):
        return "blocked"
    if not attrs.get("relations_at"):
        return ""  # 관계를 아직 읽지 못한 작업은 시작 가능하다고 말할 수 없다
    return "ready"


def _doc_pins(store: HubStore, repo_id: int) -> dict[str, list[dict[str, Any]]]:
    """작업 코드 → 고정한 문서(고정판·최신판). `changed`는 D8과 같은 기준(본문이 달라졌을 때만)이다."""
    docs = {view.ext_key: view.attrs for view in store.entities(repo_id, "doc")}
    pins: dict[str, list[dict[str, Any]]] = {}
    for link in store.links(repo_id, kind="work_doc", from_kind="work_item"):
        url_id, _, pinned = link.to_key.partition("@")
        latest = docs.get(url_id)
        revision = None if latest is None else latest["revision"]
        number = int(pinned) if pinned.isdecimal() else None
        pinned_sha = link.extra.partition("sha256=")[2]
        changed = (
            latest is not None
            and number is not None
            and bool(latest["sha256"])
            and latest["revision"] > number
            and not latest["sha256"].startswith(pinned_sha)
        )
        pins.setdefault(link.from_key, []).append(
            {
                "ref": link.to_key,
                "url_id": url_id,
                "title": "" if latest is None else str(latest["title"]),
                "pinned": number,
                "latest": revision,
                "changed": changed,
            }
        )
    return pins


def repos_overview(store: HubStore) -> dict[str, Any]:
    """사이드바용: 저장소와 끝나지 않은(진행 중·미착수) 작업 수."""
    return {
        "repos": [
            {
                "repo": f"{repo.owner}/{repo.name}",
                "owner": repo.owner,
                "name": repo.name,
                "open_work": sum(
                    1 for attrs in _work_items(store, repo.id).values() if attrs["state"] in (_STARTED, _UNSTARTED)
                ),
            }
            for repo in store.repos()
        ]
    }


def _board_sources(store: HubStore, repo: RepoRow, now: datetime, interval_s: int) -> list[dict[str, Any]]:
    roles = list(_sources_of(store, repo))
    if store.last_run(WORKSPACE_REPO_ID, "worklog") is not None:
        roles.append(("worklog", "worklog"))
    rows = []
    for role, source in roles:
        repo_id = WORKSPACE_REPO_ID if role == "worklog" else repo.id
        status = _source_status(store, repo_id, role, now, interval_s)
        rows.append(
            {
                "source": source,
                "name": "작업 일지" if role == "worklog" else _SOURCE_NAMES[source],
                **{key: status[key] for key in ("state", "label", "last_ok_at")},
            }
        )
    return rows


def board_view(store: HubStore, repo: RepoRow, now: datetime, interval_s: int = 600) -> dict[str, Any]:
    """대시보드 작업판: 진행 중·바로 시작 가능·막힘 세 칸, 숫자 타일, 선후 관계 그래프.

    진행 중 작업자·브랜치·마지막 하트비트·미푸시 여부는 허브 DB에 없어 담지 않는다(화면이 값이 있을 때만 보인다).
    "오래 멈춤"은 Plane 항목의 `updated_at`이 `IDLE_HOURS`시간보다 오래된 진행 중 작업이다.
    """
    items = _work_items(store, repo.id)
    blockers = _blockers_of(items, store, repo.id)
    pins = _doc_pins(store, repo.id)
    parents = {attrs["parent"] for attrs in items.values() if attrs.get("parent")}
    lanes_of = {code: _classify(attrs, blockers.get(code, []), parents) for code, attrs in items.items()}
    listed = [code for code, lane in lanes_of.items() if lane]
    pulls = _pulls_by_code(store, repo.id, listed)
    lanes: dict[str, list[dict[str, Any]]] = {name: [] for name in _LANES}
    for code in listed:
        lanes[lanes_of[code]].append(
            _board_card(items[code], blockers.get(code, []), pins.get(code, []), pulls.get(code, []), now)
        )
    for rows in lanes.values():
        rows.sort(key=lambda row: _order_key({"code": row["code"], "priority": row["priority"]}))
    overview = repo_summary(store, repo, now, interval_s)
    open_codes = {code for code, attrs in items.items() if attrs["state"] in (_STARTED, _UNSTARTED)}
    nodes_of = set(open_codes)
    edges = []
    for code in sorted(open_codes):
        for row in blockers.get(code, []):
            if row["known"]:
                nodes_of.add(row["code"])
                edges.append({"from": row["code"], "to": code, "done": not row["open"]})
    nodes = [
        {
            "code": code,
            "title": str(items[code]["title"]),
            "state": items[code]["state"],
            "lane": lanes_of.get(code, "") or ("done" if items[code]["state"] in _DONE_KINDS else ""),
        }
        for code in sorted(
            nodes_of, key=lambda value: _order_key({"code": value, "priority": items[value]["priority"]})
        )
    ]
    return {
        "repo": overview["repo"],
        "generated_at": _stamp(now),
        "html_url": overview["html_url"],
        "sources": _board_sources(store, repo, now, interval_s),
        "last_sync_at": overview["last_sync_at"],
        # 세 칸 카드에 배지로 보이지 않는 작업(보류·상위·관계 미수집·백로그)의 D8 변경은 여기서 알린다.
        "warnings": [
            *sync_warnings(store, repo),
            *(_change_line(row) for row in doc_changes(store, repo.id) if not lanes_of.get(row["code"])),
        ],
        "stats": {
            "started": len(lanes["started"]),
            "doc_changes": len({row["code"] for row in doc_changes(store, repo.id)}),
            "review_prs": overview["review_prs"],
            "ci_failures": overview["ci_failures"],
            "ci_window": overview["ci_window"],
        },
        "lanes": lanes,
        "unlisted": sum(1 for code, attrs in items.items() if attrs["state"] == _UNSTARTED and not lanes_of[code]),
        "graph": {"nodes": nodes, "edges": edges},
    }


def trace_view(store: HubStore, repo: RepoRow, target: str) -> list[dict[str, Any]]:
    """대시보드 추적: `trace` 결과에 작업 항목의 문서 최신판·변경 여부(D8)와 제목에 코드가 든 열린 PR을 더한다.

    작업 항목이 세 칸 안에 있든 밖(완료·보류·백로그)이든 같은 값을 낸다. `ledger trace` 출력은 `trace`를 그대로 쓴다.
    """
    results = trace(store, repo, target)
    works = [result for result in results if result["kind"] == "work_item"]
    if not works:
        return results
    latest = {view.ext_key: view.attrs for view in store.entities(repo.id, "doc")}
    pins = _doc_pins(store, repo.id)
    pulls = _pulls_by_code(store, repo.id, [result["key"] for result in works])
    for result in works:
        changed = {pin["ref"] for pin in pins.get(result["key"], []) if pin["changed"]}
        for row in result["docs"]:
            doc = latest.get(row["ref"].partition("@")[0])
            row["latest"] = None if doc is None else doc["revision"]
            row["changed"] = row["source"] == "pinned" and row["ref"] in changed and result["state"] not in _DONE_KINDS
        result["pulls"] = pulls.get(result["key"], [])
    return results


# --- ledger trace: 문서·작업·커밋 중 하나에서 연결된 나머지를 DB(entity·link)만으로 찾는다. 네트워크 호출이 없다 ---


def _short(sha: str) -> str:
    return sha[:7]


def _doc_ref(ref: str, titles: dict[str, str]) -> dict[str, Any]:
    url_id = ref.partition("@")[0]
    return {"ref": ref, "title": titles.get(url_id, "")}


def _commit_row(store: HubStore, repo_id: int, sha: str) -> dict[str, Any]:
    found = store.find_entities(repo_id, "commit", sha)
    exact = next((view for view in found if view.ext_key == sha), None)
    return {"sha": sha, "subject": "" if exact is None else str(exact.attrs.get("subject", ""))}


def _work_row(items: dict[str, dict[str, Any]], code: str, unresolved: bool = False) -> dict[str, Any]:
    attrs = items.get(code)
    return {
        "code": code,
        "title": "" if attrs is None else str(attrs["title"]),
        "state": "" if attrs is None else str(attrs["state"]),
        "unresolved": unresolved and attrs is None,
    }


def _uniq(rows: list[dict[str, Any]], key: str) -> list[dict[str, Any]]:
    seen: set[str] = set()
    out = []
    for row in rows:
        if row[key] not in seen:
            seen.add(row[key])
            out.append(row)
    return out


def _trace_work(store: HubStore, repo: RepoRow, code: str, titles: dict[str, str]) -> dict[str, Any]:
    items = _work_items(store, repo.id)
    commits = [link.from_key for link in store.links(repo.id, kind="implements", to_kind="work_item", to_key=code)]
    docs = [
        {**_doc_ref(link.to_key, titles), "source": "pinned"}
        for link in store.links(repo.id, kind="work_doc", from_kind="work_item", from_key=code)
    ]
    for sha in commits:
        docs.extend(
            {**_doc_ref(link.to_key, titles), "source": "commit"}
            for link in store.links(repo.id, kind="for_doc", from_kind="commit", from_key=sha)
        )
    return {
        "kind": "work_item",
        "key": code,
        "title": "" if code not in items else items[code]["title"],
        "state": "" if code not in items else items[code]["state"],
        "known": code in items,
        "commits": [_commit_row(store, repo.id, sha) for sha in commits],
        "docs": _uniq(docs, "ref"),
        # 본문 `차단:`과 관계 API가 같은 선후 관계를 각각 남기므로 작업 코드로 한 번만 보인다(확인된 쪽 우선).
        "blocked_by": _uniq(
            sorted(
                (
                    _work_row(items, link.from_key, link.extra == "unresolved")
                    for link in store.links(repo.id, kind="blocks", to_kind="work_item", to_key=code)
                ),
                key=lambda row: row["unresolved"],
            ),
            "code",
        ),
        "blocks": _uniq(
            [_work_row(items, link.to_key) for link in store.links(repo.id, kind="blocks", from_key=code)], "code"
        ),
    }


def _trace_doc(store: HubStore, repo: RepoRow, url_id: str, titles: dict[str, str]) -> dict[str, Any]:
    items = _work_items(store, repo.id)
    docs = [view for view in store.entities(repo.id, "doc", None) if view.ext_key == url_id]
    # 서버 주소가 바뀌면 옛 소스의 닫힌 행이 남는다. 열린 행을 먼저 쓴다.
    doc = next((view for view in docs if view.state == "open"), docs[0] if docs else None)
    pinned = [
        {**_work_row(items, link.from_key), "ref": link.to_key}
        for link in store.links(repo.id, kind="work_doc", to_kind="doc")
        if link.to_key.partition("@")[0] == url_id
    ]
    by_commit = [
        {**_commit_row(store, repo.id, link.from_key), "ref": link.to_key}
        for link in store.links(repo.id, kind="for_doc", to_kind="doc")
        if link.to_key.partition("@")[0] == url_id
    ]
    works = [
        _work_row(items, link.to_key)
        for row in by_commit
        for link in store.links(repo.id, kind="implements", from_kind="commit", from_key=row["sha"])
    ]
    return {
        "kind": "doc",
        "key": url_id,
        "title": "" if doc is None else str(doc.attrs.get("title", "")),
        "known": doc is not None,
        "revision": None if doc is None else doc.attrs.get("revision"),
        "pinned_by": pinned,
        "commits": by_commit,
        "works": _uniq(works, "code"),
    }


def _trace_commit(store: HubStore, repo: RepoRow, sha: str, titles: dict[str, str]) -> dict[str, Any]:
    items = _work_items(store, repo.id)
    row = _commit_row(store, repo.id, sha)
    return {
        "kind": "commit",
        "key": sha,
        "title": row["subject"],
        "works": [
            _work_row(items, link.to_key)
            for link in store.links(repo.id, kind="implements", from_kind="commit", from_key=sha)
        ],
        "docs": [
            _doc_ref(link.to_key, titles)
            for link in store.links(repo.id, kind="for_doc", from_kind="commit", from_key=sha)
        ],
    }


def trace(store: HubStore, repo: RepoRow, target: str) -> list[dict[str, Any]]:
    """`target`(작업 코드·문서 urlId·커밋 sha 접두어)과 연결된 항목. 찾지 못하면 빈 목록이다."""
    want = target.strip()
    titles = doc_titles(store, repo.id)
    found: list[dict[str, Any]] = []
    if _WORK_CODE_RE.fullmatch(want):
        known = {view.ext_key for view in store.entities(repo.id, "work_item")}
        linked = {link.to_key for link in store.links(repo.id, to_kind="work_item")} | {
            link.from_key for link in store.links(repo.id, from_kind="work_item")
        }
        if want in known or want in linked:
            found.append(_trace_work(store, repo, want, titles))
    url_id = want.partition("@")[0]
    in_docs = any(view.ext_key == url_id for view in store.entities(repo.id, "doc", None))
    in_links = any(
        link.to_key.partition("@")[0] == url_id
        for kind in ("work_doc", "for_doc")
        for link in store.links(repo.id, kind=kind, to_kind="doc")
    )
    if url_id and not _WORK_CODE_RE.fullmatch(want) and (in_docs or in_links):
        found.append(_trace_doc(store, repo, url_id, titles))
    lowered = want.lower()
    if _HEX_RE.fullmatch(lowered):
        shas = [view.ext_key for view in store.find_entities(repo.id, "commit", lowered)]
        shas.extend(
            link.from_key
            for kind in ("implements", "for_doc")
            for link in store.links(repo.id, kind=kind, from_kind="commit")
            if link.from_key.startswith(lowered)
        )
        found.extend(_trace_commit(store, repo, sha, titles) for sha in sorted(set(shas)))
    return found


def _work_text(row: dict[str, Any]) -> str:
    state = f" [{row['state']}]" if row["state"] else ""
    note = " (허브에 없음)" if row.get("unresolved") else ""
    return f"{row['code']} {row['title']}".rstrip() + state + note


def _doc_text(row: dict[str, Any]) -> str:
    return f"{row['ref']} {row['title']}".rstrip()


def _commit_text(row: dict[str, Any]) -> str:
    return f"{_short(row['sha'])} {row['subject']}".rstrip()


def render_trace(repo_name: str, result: dict[str, Any]) -> str:
    kind = result["kind"]
    head = {"work_item": "작업", "doc": "문서", "commit": "커밋"}[kind]
    key = _short(result["key"]) if kind == "commit" else result["key"]
    title = f" {result['title']}" if result["title"] else ""
    lines = [f"{head} {key}{title} ({repo_name})"]

    def section(name: str, rows: list[str]) -> None:
        if rows:
            lines.append(f"  {name}:")
            lines.extend(f"    - {row}" for row in rows)

    if kind == "work_item":
        if result["state"]:
            lines[0] += f" [{result['state']}]"
        section("선행 작업", [_work_text(row) for row in result["blocked_by"]])
        section("후행 작업", [_work_text(row) for row in result["blocks"]])
        section(
            "문서",
            [_doc_text(row) + (" (고정)" if row["source"] == "pinned" else " (커밋)") for row in result["docs"]],
        )
        section("커밋", [_commit_text(row) for row in result["commits"]])
    elif kind == "doc":
        if result["revision"] is not None:
            lines[0] += f" (최신 @{result['revision']})"
        section("고정한 작업", [f"{_work_text(row)} — @{row['ref'].partition('@')[2]}" for row in result["pinned_by"]])
        section("커밋", [f"{_commit_text(row)} — {row['ref']}" for row in result["commits"]])
        section("커밋이 구현한 작업", [_work_text(row) for row in result["works"]])
    else:
        section("구현한 작업", [_work_text(row) for row in result["works"]])
        section("참조한 문서", [_doc_text(row) for row in result["docs"]])
    if len(lines) == 1:
        lines.append("  연결된 항목 없음")
    return "\n".join(lines)
