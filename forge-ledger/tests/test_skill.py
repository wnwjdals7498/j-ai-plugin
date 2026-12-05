from __future__ import annotations

import io
import json
import re
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

from hooks import pre_tool_use, session_start
from ledger import cli, hubstore, privacy, proc
from ledger.profiles import load_profiles
from ledger.secrets import find_secrets
from tests.platform_support import home_env, nt_rules

ROOT = Path(__file__).resolve().parent.parent
PLUGIN = ROOT / "plugins" / "forge-ledger"
SKILL = PLUGIN / "skills" / "ledger-plan"
COMMANDS = PLUGIN / "commands"


class SkillTest(unittest.TestCase):
    def test_gitlab_guide_profile_is_loadable(self) -> None:
        guide = (PLUGIN / "docs/gitlab.md").read_text(encoding="utf-8")
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            repo = root / "sample-repo"
            repo.mkdir()
            path = root / "profiles.yml"
            path.write_text(guide.split("```yaml\n", 1)[1].split("```", 1)[0], encoding="utf-8")
            env = {**home_env(Path(tmp)), "FORGE_LEDGER_PROFILES_FILE": str(path)}
            p = load_profiles(env).profiles["sample-gitlab"]
            self.assertEqual((p.storage, p.tracker_conn.kind, p.forge_conn.kind), ("repo-ledger", "plane", "gitlab"))
            self.assertEqual(p.forge_conn.token_env, "SAMPLE_GITLAB_READ")
            out, err = io.StringIO(), io.StringIO()
            with redirect_stdout(out), redirect_stderr(err):
                rc = cli.main(["profile", "show", "--repo", str(repo)], env)
            self.assertEqual((rc, err.getvalue()), (0, ""))
            for line in (
                "프로필: sample-gitlab (규칙)",
                "저장 방식: repo-ledger",
                "추적 도구: plane",
                "저장소 도구: gitlab",
            ):
                self.assertIn(line, out.getvalue().splitlines())
        self.assertIn("read_api", guide)
        self.assertIn("ledger sync", guide)
        for needle in ("모든 컴퓨터", "상대 HOME", "hub.sqlite3", "여러 그룹"):
            self.assertIn(needle, guide)
        for needle in ("failed (error)", "sync --repo <실패한 경로>", "hub-worklog.json", "XDG_STATE_HOME"):
            self.assertIn(needle, guide)

    def test_shared_hub_recovery_stops_all_writers_before_backup(self) -> None:
        recovery = (PLUGIN / "docs/gitlab.md").read_text(encoding="utf-8").split("## 저장소 충돌과 허브 복구")[1]
        for phrase in ("같은 상태 폴더를 쓰는 모든 등록 저장소", "자동·수동 대조", "진행 중인 대조가 모두 끝난 뒤"):
            self.assertIn(phrase, recovery.split("같은 백업 위치")[0])

    def test_skills_guard_storage_and_decide_accepts_memory(self) -> None:
        plan_skill = (SKILL / "SKILL.md").read_text(encoding="utf-8")
        migrate_skill = (PLUGIN / "skills/ledger-migrate/SKILL.md").read_text(encoding="utf-8")
        for text in (plan_skill, migrate_skill):
            self.assertIn("profile show", text)
            self.assertIn("agent-memory", text)
            self.assertIn("${CLAUDE_PLUGIN_ROOT}/docs/profiles.md", text)
        fact_command, log_command, decide_command, plan_command, migrate_command = (
            (COMMANDS / f"{name}.md").read_text(encoding="utf-8")
            for name in ("fact", "log", "decide", "plan", "migrate")
        )
        for command, verb in ((fact_command, "fact"), (log_command, "log")):
            self.assertIn('${CLAUDE_PLUGIN_ROOT}/scripts/ledger.py" ' + verb + " $ARGUMENTS", command)
            self.assertIn("저장하지 못", command)
        self.assertIn("저장하지 못", decide_command)
        stop_on_failure = "종료 코드가 0이 아니거나 저장 방식이 `agent-memory`이면"
        for command, skill_step in (
            (plan_command, "`ledger-plan` 스킬을 실행한다"),
            (migrate_command, "`ledger-migrate` 스킬을 실행한다"),
        ):
            self.assertLess(
                command.index('${CLAUDE_PLUGIN_ROOT}/scripts/ledger.py" profile show'), command.index(stop_on_failure)
            )
            self.assertLess(command.index(stop_on_failure), command.index(skill_step))
        self.assertNotIn("`ledger-plan` 스킬의 절차와 규칙을 따른다", decide_command)
        for command in (fact_command, log_command, decide_command):
            self.assertLess(
                command.index("경계 안의 내용만 지시문에 따라 저장한다"), command.index("실제 도구 결과를 확인한다")
            )
            self.assertLess(
                command.index("실제 도구 결과를 확인한다"), command.index("성공 또는 저장하지 못한 사실을 보고한다")
            )
            self.assertIn("도구를 사용할 수 없으면 저장하지 못했다고 보고한다", command)
            self.assertIn("----- 기록할 내용 시작 -----", command)
            self.assertIn("----- 기록할 내용 끝 -----", command)

    def test_profile_guidance_and_release_version(self) -> None:
        plugin_version = json.loads((PLUGIN / ".claude-plugin/plugin.json").read_text(encoding="utf-8"))["version"]
        marketplace = json.loads((ROOT.parent / ".claude-plugin/marketplace.json").read_text(encoding="utf-8"))
        marketplace_plugin_version = next(p["version"] for p in marketplace["plugins"] if p["name"] == "forge-ledger")
        self.assertEqual(plugin_version, "0.4.0")
        self.assertEqual(marketplace_plugin_version, plugin_version)
        guide = (PLUGIN / "docs/profiles.md").read_text(encoding="utf-8")
        self.assertIn("ledger profile show", guide)
        self.assertIn("example-memory", guide)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "profiles.yml"
            path.write_text(guide.split("```yaml\n", 1)[1].split("```", 1)[0], encoding="utf-8")
            first_yaml_env = {"FORGE_LEDGER_PROFILES_FILE": str(path), **home_env(Path(tmp))}
            profiles = load_profiles(first_yaml_env)
            self.assertEqual(load_profiles(first_yaml_env).repos[0].projects[0].key, "APP")
        profile = profiles.profiles["sample"]
        self.assertEqual((profile.storage, profile.worklog), ("agent-memory", "agent-memory"))
        self.assertEqual((profile.tracker_conn.kind, profile.forge_conn.kind), ("plane", "gitea"))
        self.assertEqual(profile.secret_check_mcp, ("example-memory",))
        self.assertEqual((profiles.rules[0].path, profiles.rules[0].profile), ("~/profile-test", "sample"))
        repo = profiles.repos[0]
        self.assertEqual(
            (repo.path, repo.profile, repo.tracker, repo.forge), ("~/profile-test/sample", "sample", "plane", "gitea")
        )
        self.assertEqual((repo.projects[0].title, repo.projects[0].default), ("계획", True))

    def test_windows_guide(self) -> None:
        guide = (PLUGIN / "docs/windows.md").read_text(encoding="utf-8")
        for row in (
            "| 프로필 파일 | `~/.config/forge-ledger/profiles.yml` | `%APPDATA%\\forge-ledger\\profiles.yml` |",
            "| 상태 폴더(허브 DB, 일지, 호출 한도, 4단계 토큰) | `~/.local/state/forge-ledger/` "
            "| `%LOCALAPPDATA%\\forge-ledger\\` |",
            "| 이전 매니페스트 | `~/.local/state/forge-ledger/migrations/` "
            "| `%LOCALAPPDATA%\\forge-ledger\\migrations\\` |",
        ):
            self.assertIn(row, guide.splitlines())
        for needle in (
            "CLAUDE_CODE_GIT_BASH_PATH",
            "FORGE_LEDGER_PYTHON",
            "C:/Users/<사용자>",
            "Bash 도구",
            "v2.1.295",
            '"onFailure": "continue"',
            "PowerShell 도구로 `.ledger/`에 쓴 내용은 비밀값 검사를 하지 않습니다",
        ):
            self.assertIn(needle, guide)
        # 사용자에게 보이는 문구는 코드에서 가져와 안내와 어긋나지 않게 한다.
        wrapper = (PLUGIN / "scripts/py.sh").read_text(encoding="utf-8")
        wrapper_failure = re.search(r"echo '([^']+)' >&2", wrapper)
        assert wrapper_failure is not None
        with tempfile.TemporaryDirectory() as tmp, nt_rules(), patch("ledger._windacl.is_private", return_value=False):
            folder_warning = privacy.warning(Path(tmp))
        assert folder_warning is not None
        for message in (
            wrapper_failure.group(1),
            folder_warning.replace(str(Path(tmp)), "<폴더>"),
            proc._NO_SH,
            hubstore._IN_USE_TEXT,
            session_start._HOOK_SELF_CHECK_WARNING.format(cause="<원인>"),
            pre_tool_use._UNDECODABLE_MESSAGE,
        ):
            self.assertIn(f"`{message}`", guide)

    def test_skill_frontmatter(self) -> None:
        text = (SKILL / "SKILL.md").read_text(encoding="utf-8")
        fm = text.split("---")[1]
        self.assertIn("name: ledger-plan", fm)
        self.assertIn("description:", fm)
        self.assertLess(len(text.splitlines()), 120)

    def test_skill_mentions_each_command_and_reference(self) -> None:
        text = (SKILL / "SKILL.md").read_text(encoding="utf-8")
        for s in (
            "${CLAUDE_PLUGIN_ROOT}/scripts/ledger.py",
            "plan new",
            "plan get",
            "plan put",
            "plan check",
            "decide",
            "references/docs.md",
            "references/flows.md",
            "references/gates.md",
            "references/review-prompt.md",
            "examples/forge-ledger-design.html",
        ):
            self.assertIn(s, text)

    def test_question_order(self) -> None:
        text = (SKILL / "SKILL.md").read_text(encoding="utf-8")
        self.assertIn("PRD 1 → 2 → 9 → 3 → 5 → 4 → 6 → 7", text)

    def test_example_section_ids_match_doc_codes(self) -> None:
        html = (SKILL / "examples/forge-ledger-design.html").read_text(encoding="utf-8")
        for sid in ("prd-goals", "prd-out", "impl-data", "impl-security", "impl-phases"):
            self.assertIn(f'id="{sid}"', html)

    def test_migration_skill_contract(self) -> None:
        path = PLUGIN / "skills" / "ledger-migrate" / "SKILL.md"
        text = path.read_text(encoding="utf-8")
        fm = text.split("---")[1]
        self.assertIn("name: ledger-migrate", fm)
        self.assertIn("description:", fm)
        for value in (
            "migrate check",
            "migrate preview",
            "migrate apply",
            "redactions",
            "pmt end",
            "source_dir",
            "body_html",
            "description_html",
            "blocked_by",
            "replaced_by",
            "link_to",
            "migrate/<slug>",
            "pmt --project <slug> resume <slug>",
            "pmt --project <slug> lock list",
        ):
            self.assertIn(value, text)
        self.assertEqual(find_secrets(text), [])

    def test_migration_command_references_skill(self) -> None:
        path = COMMANDS / "migrate.md"
        text = path.read_text(encoding="utf-8")
        self.assertIn("description:", text.split("---")[1])
        self.assertIn("ledger-migrate", text)
        self.assertEqual(find_secrets(text), [])

    def test_mcp_config_uses_user_config(self) -> None:
        mcp = json.loads((PLUGIN / ".mcp.json").read_text(encoding="utf-8"))
        s = json.dumps(mcp)
        for k in (
            "${user_config.plane_mcp_url}",
            "Bearer ${user_config.plane_api_key}",
            "${user_config.plane_workspace}",
        ):
            self.assertIn(k, s)

    def test_commands_and_references_exist(self) -> None:
        for rel in ("references/flows.md", "references/gates.md", "references/review-prompt.md"):
            content = (SKILL / rel).read_text(encoding="utf-8")
            self.assertTrue(content.strip(), rel)

        plan_cmd = (COMMANDS / "plan.md").read_text(encoding="utf-8")
        plan_fm = plan_cmd.split("---")[1]
        self.assertIn("description:", plan_fm)
        self.assertIn("argument-hint:", plan_fm)
        self.assertIn(
            'sh "${CLAUDE_PLUGIN_ROOT}/scripts/py.sh" "${CLAUDE_PLUGIN_ROOT}/scripts/ledger.py" plan $ARGUMENTS',
            plan_cmd,
        )

        decide_cmd = (COMMANDS / "decide.md").read_text(encoding="utf-8")
        decide_fm = decide_cmd.split("---")[1]
        self.assertIn("description:", decide_fm)
        self.assertIn("argument-hint:", decide_fm)
        self.assertIn(
            'sh "${CLAUDE_PLUGIN_ROOT}/scripts/py.sh" "${CLAUDE_PLUGIN_ROOT}/scripts/ledger.py" decide $ARGUMENTS',
            decide_cmd,
        )

    def test_no_secrets_in_plugin_docs(self) -> None:
        paths = [
            SKILL / "SKILL.md",
            SKILL / "references/flows.md",
            SKILL / "references/gates.md",
            SKILL / "references/review-prompt.md",
            COMMANDS / "plan.md",
            COMMANDS / "decide.md",
            PLUGIN / ".mcp.json",
        ]
        for path in paths:
            text = path.read_text(encoding="utf-8")
            self.assertEqual(find_secrets(text), [], str(path))
