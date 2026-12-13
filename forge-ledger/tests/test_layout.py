from __future__ import annotations

import json
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PLUGIN = ROOT / "plugins" / "forge-ledger"
WRAPPER_LINE = 'sh "${CLAUDE_PLUGIN_ROOT}/scripts/py.sh" "${CLAUDE_PLUGIN_ROOT}/scripts/ledger.py" '


class LayoutTest(unittest.TestCase):
    def test_pre_tool_use_registration(self) -> None:
        hooks = json.loads((PLUGIN / "hooks/hooks.json").read_text(encoding="utf-8"))
        [registration] = hooks["hooks"]["PreToolUse"]
        installed_matcher = registration["matcher"]
        [hook] = registration["hooks"]
        installed_hook_command = hook["command"]
        expected_pre_tool_use_command = (
            'sh "${CLAUDE_PLUGIN_ROOT}"/scripts/py.sh "${CLAUDE_PLUGIN_ROOT}"/hooks/pre_tool_use.py'
        )
        self.assertEqual(installed_matcher, "Write|Edit|MultiEdit|mcp__.*")
        self.assertEqual(installed_hook_command, expected_pre_tool_use_command)
        self.assertTrue((PLUGIN / "hooks/pre_tool_use.py").is_file())

    def test_every_hook_runs_through_wrapper(self) -> None:
        hooks = json.loads((PLUGIN / "hooks/hooks.json").read_text(encoding="utf-8"))["hooks"]
        events = {"SessionStart": "session_start", "PreToolUse": "pre_tool_use", "Stop": "stop"}
        self.assertEqual(set(hooks), set(events))
        for event, name in events.items():
            with self.subTest(event=event):
                [registration] = hooks[event]
                [hook] = registration["hooks"]
                self.assertEqual(
                    hook["command"],
                    f'sh "${{CLAUDE_PLUGIN_ROOT}}"/scripts/py.sh "${{CLAUDE_PLUGIN_ROOT}}"/hooks/{name}.py',
                )
                self.assertEqual(hook.get("onFailure"), "continue" if event == "PreToolUse" else None)
                self.assertNotIn("onFailure", registration)
        self.assertTrue((PLUGIN / "scripts/py.sh").is_file())

    def test_documents_run_ledger_through_wrapper(self) -> None:
        counts = {"commands": 0, "skills": 0, "docs": 0}
        for path in sorted(PLUGIN.rglob("*.md")):
            text = path.read_text(encoding="utf-8")
            self.assertNotIn('python3 "${CLAUDE_PLUGIN_ROOT}', text, str(path))
            top = path.relative_to(PLUGIN).parts[0]
            lines = [line for line in text.splitlines() if "scripts/py.sh" in line]
            for line in lines:
                self.assertTrue(line.startswith(WRAPPER_LINE), f"{path}: {line}")
            if lines:
                counts[top] += len(lines)
        self.assertEqual(counts, {"commands": 10, "skills": 11, "docs": 5})

    def test_command_and_skill_blocks_name_the_bash_tool(self) -> None:
        checked = 0
        for path in sorted([*(PLUGIN / "commands").rglob("*.md"), *(PLUGIN / "skills").rglob("*.md")]):
            lines = [line for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
            fence = None
            for index, line in enumerate(lines):
                if line.startswith("```"):
                    fence = None if fence is not None else index
                elif fence is not None and line.startswith(WRAPPER_LINE):
                    with self.subTest(path=path.name, line=line):
                        self.assertIn("Bash 도구로 실행한다(PowerShell 도구 아님)", lines[fence - 1])
                    checked += 1
        self.assertEqual(checked, 21)

    def test_migration_skill_and_command_exist(self) -> None:
        self.assertTrue((PLUGIN / "skills/ledger-migrate/SKILL.md").is_file())
        self.assertTrue((PLUGIN / "commands/migrate.md").is_file())

    def test_plugin_manifest_user_config(self) -> None:
        m = json.loads((PLUGIN / ".claude-plugin/plugin.json").read_text(encoding="utf-8"))
        self.assertEqual(m["name"], "forge-ledger")
        uc = m["userConfig"]
        self.assertEqual(
            set(uc),
            {
                "plane_url",
                "plane_workspace",
                "plane_api_key",
                "plane_mcp_url",
                "gitea_url",
                "gitea_token",
                "gitlab_url",
                "gitlab_token",
                "dashboard_bind",
                "worklog_project_key",
                "worklog_host_label",
                "worklog_auto",
                "outline_url",
                "outline_api_key",
            },
        )
        optional_names = {
            "outline_url",
            "outline_api_key",
            "plane_url",
            "plane_api_key",
            "plane_mcp_url",
            "gitea_url",
            "gitea_token",
            "gitlab_url",
            "gitlab_token",
        }
        self.assertEqual(
            {name for name in uc if name in optional_names and not uc[name].get("required", False)}, optional_names
        )
        self.assertIs(uc["gitea_token"]["sensitive"], True)
        self.assertIs(uc["gitlab_token"]["sensitive"], True)
        self.assertIs(uc["outline_api_key"]["sensitive"], True)
        self.assertEqual(uc["dashboard_bind"]["default"], "127.0.0.1")
        self.assertTrue(uc["plane_api_key"]["sensitive"])
        self.assertEqual(uc["plane_workspace"]["default"], "forge")
        for v in uc.values():
            self.assertTrue({"type", "title", "description"} <= set(v))
        # 비운 선택 항목을 참조하는 MCP 서버를 등록하면 Claude Code가 불러올 때마다 오류를 낸다. 자동 등록은 두지 않는다.
        self.assertFalse((PLUGIN / ".mcp.json").exists())
        self.assertNotIn("mcpServers", m)
        mcp_url = uc["plane_mcp_url"]["description"]
        self.assertIn("mcp__plane__*", mcp_url)
        self.assertIn("직접 등록", mcp_url)
        self.assertIn("경고가 사라진다", mcp_url)
        self.assertIn("영향 없음", mcp_url)
        self.assertIn("/http/api-key/mcp", mcp_url)
        self.assertIn("claude mcp add", mcp_url)
        self.assertIn("MCP", uc["plane_api_key"]["description"])

    def test_marketplace_points_to_plugin(self) -> None:
        mk = json.loads((ROOT / ".claude-plugin/marketplace.json").read_text(encoding="utf-8"))
        self.assertEqual(mk["plugins"][0]["source"], "./plugins/forge-ledger")
