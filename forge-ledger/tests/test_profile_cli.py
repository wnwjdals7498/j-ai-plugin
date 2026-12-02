import io
import secrets
import subprocess
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

from ledger import cli


class ProfileCliTests(unittest.TestCase):
    def test_profile_show_reports_selection_without_credentials(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            repo = root / "repo"
            repo.mkdir()
            url = "https://example.invalid/tracker"
            remote = "https://example.invalid/group/project.git"
            subprocess.run(["git", "init", "-q", str(repo)], check=True)
            subprocess.run(["git", "-C", str(repo), "remote", "add", "origin", remote], check=True)
            other = root / "other"
            other.mkdir()
            config = root / "profiles.yml"
            state_dir = root / "state"
            (token,) = (secrets.token_hex(16),)
            env = {
                "FORGE_LEDGER_PROFILES_FILE": str(config),
                "FORGE_LEDGER_STATE_DIR": str(state_dir),
                "SAMPLE_TOKEN": token,
            }
            profile = f"""profiles:
  future:
    storage: repo-ledger
    worklog: off
    tracker:
      kind: linear
      workspace: sample
      url: {url}
      token_env: SAMPLE_TOKEN
    forge:
      kind: gitlab
      token_env: SAMPLE_TOKEN
    instructions:
      record: [private-instruction]
      search: private-search
    hooks:
      session_summary: off
      auto_sync: on
      stop_worklog: off
    secret_check_mcp: [example-memory]
  extra:
    storage: repo-ledger
    worklog: plane
    tracker:
      kind: plane
    forge:
      kind: gitea
    secret_check_mcp: [example-extra]
rules:
  - path: {repo}
    profile: future
  - remote: example.invalid/group/*
    profile: future
"""
            config.write_text(profile, encoding="utf-8")
            requests = []

            def run(args, supplied_env=env):
                stdout, stderr = io.StringIO(), io.StringIO()
                with redirect_stdout(stdout), redirect_stderr(stderr):
                    rc = cli.main(args, supplied_env)
                return rc, stdout.getvalue(), stderr.getvalue()

            with patch("urllib.request.urlopen", side_effect=lambda *a, **kw: requests.append(a)):
                rc, out, err = run(["profile", "show", "--repo", str(repo)])
                future_out = out
                self.assertEqual(rc, 0)
                self.assertEqual(err, "")
                self.assertIn("linear", future_out)
                self.assertIn("gitlab", out)
                self.assertIn("future", out)
                self.assertIn("규칙", out)
                for expected in (
                    "repo-ledger",
                    "example-memory",
                    "example-extra",
                    str(config),
                    str(state_dir),
                ):
                    self.assertIn(expected, out)
                for line in ("일지 대상: off", "session_summary: off", "auto_sync: on", "stop_worklog: off"):
                    self.assertIn(line, out.splitlines())
                self.assertNotIn(token, out)
                self.assertNotIn(url, out)
                self.assertNotIn(remote, out)
                self.assertNotIn("private-instruction", out)
                self.assertNotIn("private-search", out)
                rc, out, _ = run(["--repo", str(other), "profile", "show"])
                self.assertEqual(rc, 0)
                self.assertIn("default", out)
                self.assertIn("기본", out)
                rc, out, _ = run(["profile", "--repo", str(repo), "show"])
                self.assertEqual(rc, 0)
                self.assertIn("future", out)
                config.write_text(profile + f"  - path: {repo}\n    profile: extra\n", encoding="utf-8")
                conflict_rc, _, _ = run(["profile", "show", "--repo", str(repo)])
                config.write_text("profiles: [", encoding="utf-8")
                invalid_rc, _, _ = run(["profile", "show", "--repo", str(repo)])
                self.assertEqual((conflict_rc, invalid_rc, requests), (1, 1, []))
                config.write_text(profile + f"repos:\n  - path: {repo}\n    profile: future\n", encoding="utf-8")
                rc, out, _ = run(["profile", "show", "--repo", str(repo)])
                self.assertEqual(rc, 0)
                self.assertIn("저장소 항목", out)
                rc, out, _ = run(["profile", "show", "--repo", str(repo)], {"FORGE_LEDGER_STATE_DIR": str(state_dir)})
                self.assertEqual(rc, 0)
                self.assertIn("미지정", out)


if __name__ == "__main__":
    unittest.main()
