"""Replay the frozen baseline with valid profiles that do not match."""

from tests import test_baseline
from ledger.flows import Repo
from ledger.profiles import load_profiles, profiles_path
from ledger.settings import select_profile


def prepare(test, remote):
    path = test.tmp / "profiles.yml"
    rules = f'  - path: "{test.tmp / "unmatched"}"\n    profile: other\n'
    if remote:
        rules += '  - remote: "host.invalid/*"\n    profile: other\n'
    path.write_text(
        "profiles:\n  other:\n    storage: repo-ledger\n    worklog: plane\n"
        "    tracker:\n      kind: plane\n    forge:\n      kind: gitea\n"
        "rules:\n" + rules,
        encoding="utf-8",
    )
    test.env["FORGE_LEDGER_PROFILES_FILE"] = str(path)
    test.assertEqual(profiles_path(test.env), path)
    test.assertTrue(path.is_file())
    profiles = load_profiles(test.env)
    test.assertEqual(len(profiles.rules), 2 if remote else 1)
    selected = select_profile(Repo.at(test.repo), profiles, test.env)
    test.assertEqual((selected.name, selected.reason), ("default", "default"))


class PathUnmatchedBaseline(test_baseline.BaselineTest):
    def setUp(self):
        super().setUp()
        prepare(self, False)


class RemoteUnmatchedBaseline(test_baseline.BaselineTest):
    def setUp(self):
        super().setUp()
        prepare(self, True)
