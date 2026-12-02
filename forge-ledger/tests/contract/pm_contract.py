from typing import Protocol

from ledger.adapters import PmAdapter, ProjectInfo


class PmEnv(Protocol):
    pm: PmAdapter
    project: ProjectInfo

    def sync(self, *keys: str) -> tuple[str, str]: ...
    def fail_cycle(self) -> None: ...
    def project_keys(self) -> set[str]: ...


class PmContract:
    def test_unknown_project_key_is_partial_not_found(self):
        key = self.env.project.identifier
        self.assertEqual(self.env.sync(key, "MISSING"), ("partial", "not_found"))
        self.assertEqual(self.env.project_keys(), {key, "MISSING"})

    def test_no_current_cycle_is_none(self):
        project = self.env.pm.list_project_infos()[0]
        self.assertIsNone(self.env.pm.current_cycle(project.id))
        self.assertEqual(self.env.sync(self.env.project.identifier), ("ok", ""))
        self.assertEqual(self.env.sync(self.env.project.identifier, "MISSING"), ("partial", "not_found"))

    def test_cycle_failure_keeps_projects(self):
        self.assertEqual(self.env.sync(self.env.project.identifier), ("ok", ""))
        self.env.fail_cycle()
        self.assertEqual(self.env.sync(self.env.project.identifier), ("partial", "unavailable"))
        self.assertEqual(self.env.project_keys(), {self.env.project.identifier})
