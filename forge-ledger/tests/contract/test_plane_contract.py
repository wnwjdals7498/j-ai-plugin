import html
import tempfile
import unittest
from pathlib import Path

from ledger.adapters import MIGRATION_SOURCE, ProjectInfo
from ledger.hubstore import HubStore
from ledger.hubsync import RepoRef, sync_repo
from ledger.plane import PlaneClient, PlaneSettings, PlaneUnavailable
from ledger.plane_tracker import PlaneTracker, state_kind
from ledger.worklog_plane import EXTERNAL_SOURCE, PlaneWorklog, format_comment
from tests.contract.pm_contract import PmContract
from tests.contract.tracker_contract import TrackerContract, NOW
from tests.contract.worklog_contract import WorklogContract
from tests.fakes import FakePlane, FakePlaneServer


class PlaneEnv:
    def __init__(self):
        self.server = FakePlaneServer()
        self.client = PlaneClient(
            PlaneSettings(self.server.base_url, "workspace", "test"),
            per_minute=100000,
            sleep=lambda _: None,
            notify=lambda _: None,
        )
        self.server.projects["p"] = {"id": "p", "identifier": "FL", "name": "프로젝트"}
        self.server.states["p"] = [
            {"id": k, "group": k} for k in ("backlog", "unstarted", "started", "completed", "cancelled")
        ]
        self.tracker = PlaneTracker(self.client)
        self.project = ProjectInfo("p", "FL", "프로젝트")
        self.me = self.server.me["id"]
        self.pm = self.client
        self.tmp = tempfile.TemporaryDirectory()
        self.hub = HubStore(Path(self.tmp.name) / "state")

    def close(self):
        self.server.close()
        self.tmp.cleanup()

    def seed_item(self, title, kind, *, labels=(), assignees=(), parent=None, blocked_by=None):
        names = {x["name"]: x["id"] for x in self.server.labels.get("p", [])}
        for name in labels:
            if name not in names:
                names[name] = self.client.create_label("p", name, "#6b7280")["id"]
        description = "" if blocked_by is None else "<p>차단: " + ", ".join(blocked_by) + "</p>"
        item = self.client.create_item(
            "p",
            title,
            description,
            [names[x] for x in labels],
            parent=self.tracker.find_item(parent).id if parent else None,
            state="cancelled" if kind == "canceled" else kind,
            external_source=MIGRATION_SOURCE,
            external_id="FL-" + str(len(self.server.items.get("p", {})) + 1),
        )
        self.server.items["p"][item["id"]]["assignees"] = list(assignees)
        return "FL-" + str(item["sequence_id"])

    def seed_comment(self, code, author, lines, at):
        ref = self.tracker.find_item(code)
        comments = self.server.comments.setdefault(ref.id, [])
        comments.append(
            {
                "id": "seed-" + str(len(comments)),
                "actor": author,
                "created_at": at.isoformat(),
                "comment_html": "".join("<p>" + html.escape(line, quote=False) + "</p>" for line in lines),
            }
        )

    def inject_rival_start(self, item, actor, at):
        self.seed_comment(item, actor, [f"[착수] rival {at.isoformat()}"], at)

    def remove_state(self, kind):
        self.server.states["p"] = [s for s in self.server.states["p"] if state_kind(s["group"]) != kind]

    def item_state(self, code):
        ref = self.tracker.find_item(code)
        return next((state_kind(s["group"]) for s in self.server.states["p"] if s["id"] == ref.state_id), None)

    def item_labels(self, code):
        ref = self.tracker.find_item(code)
        item = self.server.items["p"][ref.id]
        return {x["name"] for x in self.server.labels.get("p", []) if x["id"] in item.get("labels", [])}

    def item_assignees(self, code):
        return self.tracker.find_item(code).assignee_ids

    def comment_count(self, code):
        return len(self.server.comments.get(self.tracker.find_item(code).id, []))

    def fail_requests(self, status):
        self.server.status_queue = [status] * (4 if status >= 500 else 1)

    def sync(self, *keys):
        ref = RepoRef(self.tmp.name, "o", "n", "workspace", keys)
        result = sync_repo(self.hub, ref, None, "", self.pm, self.server.base_url, lambda: NOW, lambda _: None)[-1]
        return result.result, result.error_kind

    def fail_cycle(self):
        self.server.status_queue = [200, 500, 500, 500, 500]

    def project_keys(self):
        repo = self.hub.repos()[0]
        return {e.ext_key for e in self.hub.entities(repo.id, "tracker_project")}


class TrackerTests(TrackerContract, unittest.TestCase):
    def setUp(self):
        self.env = PlaneEnv()
        self.addCleanup(self.env.close)
        self.tmp = self.env.tmp


class PmTests(PmContract, unittest.TestCase):
    def setUp(self):
        self.env = PlaneEnv()
        self.addCleanup(self.env.close)


class LostPlane(FakePlane):
    lose = False

    def create_comment(self, *args, **kwargs):
        result = super().create_comment(*args, **kwargs)
        if self.lose:
            self.lose = False
            raise PlaneUnavailable("응답 유실")
        return result


class WorklogEnv:
    def __init__(self):
        self.client = LostPlane()
        self.store = PlaneWorklog(self.client, "WLOG", "workspace")

    def lose_response(self):
        self.client.lose = True

    def foreign_comment(self, entry):
        project = self.store.ensure_project()
        item = self.store.ensure_month_item(entry.month())
        self.client.as_user("other", "다른 사람").create_comment(
            project, item, format_comment(entry), external_source=EXTERNAL_SOURCE, external_id=entry.id
        )

    def offline(self):
        self.client.fail_on["list_projects"] = PlaneUnavailable("연결 실패")

    def comment_count(self):
        project = self.store.ensure_project()
        item = self.store.ensure_month_item("2026-11")
        return len(self.client.list_comments(project, item))


class WorklogTests(WorklogContract, unittest.TestCase):
    def setUp(self):
        self.env = WorklogEnv()
