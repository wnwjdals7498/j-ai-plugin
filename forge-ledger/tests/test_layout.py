from __future__ import annotations

import json
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PLUGIN = ROOT / "plugins" / "forge-ledger"


class LayoutTest(unittest.TestCase):
    def test_pre_tool_use_registration(self) -> None:
        hooks = json.loads((PLUGIN / "hooks/hooks.json").read_text(encoding="utf-8"))
        [registration] = hooks["hooks"]["PreToolUse"]
        installed_matcher = registration["matcher"]
        [hook] = registration["hooks"]
        installed_hook_command = hook["command"]
        expected_pre_tool_use_command = 'python3 "${CLAUDE_PLUGIN_ROOT}"/hooks/pre_tool_use.py'
        self.assertEqual(installed_matcher, "Write|Edit|MultiEdit|mcp__.*")
        self.assertEqual(installed_hook_command, expected_pre_tool_use_command)
        self.assertTrue((PLUGIN / "hooks/pre_tool_use.py").is_file())

    def test_migration_skill_and_command_exist(self) -> None:
        self.assertTrue((PLUGIN / "skills/ledger-migrate/SKILL.md").is_file())
        self.assertTrue((PLUGIN / "commands/migrate.md").is_file())

    def test_plugin_manifest_user_config(self) -> None:
        m = json.loads((PLUGIN / ".claude-plugin/plugin.json").read_text())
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
            },
        )
        optional_names = {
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
        self.assertEqual(uc["dashboard_bind"]["default"], "127.0.0.1")
        self.assertTrue(uc["plane_api_key"]["sensitive"])
        self.assertEqual(uc["plane_workspace"]["default"], "forge")
        for v in uc.values():
            self.assertTrue({"type", "title", "description"} <= set(v))
        plane = json.loads((PLUGIN / ".mcp.json").read_text())["mcpServers"]["plane"]
        self.assertEqual(plane["url"], "${user_config.plane_mcp_url}")
        self.assertEqual(plane["headers"]["Authorization"], "Bearer ${user_config.plane_api_key}")
        self.assertEqual(plane["headers"]["X-Workspace-slug"], "${user_config.plane_workspace}")

    def test_marketplace_points_to_plugin(self) -> None:
        mk = json.loads((ROOT / ".claude-plugin/marketplace.json").read_text())
        self.assertEqual(mk["plugins"][0]["source"], "./plugins/forge-ledger")
