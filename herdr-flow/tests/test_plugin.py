import json
import os
from pathlib import Path
import shutil
import sys
import unittest

import support
from support import spawn
from support import PLUGIN

REPO = support.TESTS.parent.parent


def load(path):
    return json.loads(Path(path).read_text(encoding='utf-8'))


class ManifestTest(unittest.TestCase):
    def test_manifests(self):
        claude = load(PLUGIN / '.claude-plugin/plugin.json')
        codex = load(PLUGIN / '.codex-plugin/plugin.json')
        self.assertEqual((claude['name'], codex['name']), ('herdr-flow', 'herdr-flow'))
        self.assertEqual(claude['version'], codex['version'])
        self.assertIn('python_path', claude['userConfig'])
        self.assertTrue((PLUGIN / codex['hooks']).is_file())
        self.assertTrue((PLUGIN / codex['skills']).is_dir())

    def test_marketplaces_point_to_plugin(self):
        claude = next(p for p in load(REPO / '.claude-plugin/marketplace.json')['plugins'] if p['name'] == 'herdr-flow')
        codex = next(p for p in load(REPO / '.agents/plugins/marketplace.json')['plugins'] if p['name'] == 'herdr-flow')
        self.assertEqual((REPO / claude['source']).resolve(), PLUGIN.resolve())
        self.assertEqual((REPO / codex['source']['path']).resolve(), PLUGIN.resolve())
        self.assertEqual(claude['version'], load(PLUGIN / '.claude-plugin/plugin.json')['version'])

    def test_claude_hooks_use_the_configured_python_without_user_config_substitution(self):
        # `${user_config.*}`는 값을 저장하지 않은 플러그인(--plugin-dir)에서 훅 자체를 실패시킨다. 환경 변수로 읽는다.
        for event, name in (('SessionStart', 'session_start.py'), ('PreToolUse', 'pre_tool_use.py')):
            hook = load(PLUGIN / 'hooks/hooks.json')['hooks'][event][0]['hooks'][0]
            self.assertEqual(hook['shell'], 'bash')
            self.assertEqual(hook['onFailure'], 'continue')  # Git Bash가 없는 Windows에서 일반 세션을 막지 않는다
            self.assertNotIn('args', hook)
            self.assertNotIn('${user_config', hook['command'])
            self.assertIn('CLAUDE_PLUGIN_OPTION_PYTHON_PATH', hook['command'])
            self.assertIn('"${CLAUDE_PLUGIN_ROOT}/hooks/%s" claude' % name, hook['command'])
            self.assertTrue((PLUGIN / 'hooks' / name).is_file())

    def test_codex_hook_has_windows_command_without_python3(self):
        hook = load(PLUGIN / 'hooks/codex.json')['hooks']['SessionStart'][0]['hooks'][0]
        self.assertIn('commandWindows', hook)
        for key in ('command', 'commandWindows'):
            self.assertNotIn('python3', hook[key])
            self.assertIn('session_start.py', hook[key])
        self.assertIn('codex_hook.cmd', hook['commandWindows'])   # 실제 실행은 test_codex_hook_windows.py
        self.assertIn('py -3', (PLUGIN / 'hooks/codex_hook.cmd').read_text(encoding='ascii'))

    def test_skill_files_exist_with_frontmatter(self):
        for name in ('herdr-flow-main', 'herdr-flow-sub'):
            text = (PLUGIN / 'skills' / name / 'SKILL.md').read_text(encoding='utf-8')
            self.assertTrue(text.startswith('---\nname: ' + name + '\n'), name)
        for ref in ('rules', 'hosts', 'resume'):
            self.assertTrue((PLUGIN / 'skills/herdr-flow-main/references' / (ref + '.md')).is_file(), ref)
        self.assertTrue((PLUGIN / 'skills/herdr-flow-main/INSTALL.md').is_file())

    def test_queue_docs_are_wired_into_skills(self):
        main = (PLUGIN / 'skills/herdr-flow-main/SKILL.md').read_text(encoding='utf-8')
        sub = (PLUGIN / 'skills/herdr-flow-sub/SKILL.md').read_text(encoding='utf-8')
        queue = (PLUGIN / 'skills/herdr-flow-main/references/queue.md').read_text(encoding='utf-8')
        self.assertIn('references/queue.md', main)
        self.assertIn('queue.md', sub)
        for command in ('finish', 'fail', 'handoff', 'human', 'propose', 'add', 'accept', 'reject', 'requeue', 'cancel',
                        'permit', 'deny', 'snapshot', 'log'):
            self.assertIn('Q ' + command, queue, command)

    def test_seed_has_no_host_specific_values(self):
        seed = load(PLUGIN / 'seed-tiers.json')
        self.assertNotIn('hosts', seed['agents']['opencode'])


class HookTest(unittest.TestCase):
    SCRIPT = str(PLUGIN / 'hooks/session_start.py')

    def run_hook(self, args, env):
        base = {k: os.environ[k] for k in ('PATH', 'SYSTEMROOT') if k in os.environ}
        return spawn.run([sys.executable] + args, capture_output=True, env=dict(base, **env), check=True).stdout.decode('utf-8')

    def test_session_start(self):
        main = self.run_hook([self.SCRIPT, 'claude'], {'HERDR_ENV': '1'})
        self.assertTrue(main.startswith('[herdr-flow] 이 세션은 herdr 안의 메인 세션이다(HERDR_ENV=1).'))
        self.assertIn('호스트: claude', main)
        self.assertIn('herdr-flow-main 스킬을 읽고 따른다', main)
        self.assertIn('hflow 폴더: ', main)
        self.assertIn('호스트: codex', self.run_hook([self.SCRIPT, 'codex'], {'HERDR_ENV': '1'}))
        sub = self.run_hook([self.SCRIPT, 'codex'], {'HERDR_ENV': '1', 'HERDR_CREW_ROLE': 'sub'})
        self.assertIn('서브 세션', sub)
        self.assertNotIn('읽고 따른다', sub)
        self.assertEqual(self.run_hook([self.SCRIPT, 'claude'], {}), '')
        self.assertEqual(self.run_hook([self.SCRIPT, 'nope'], {'HERDR_ENV': '1'}), '')
        agy = json.loads(self.run_hook([self.SCRIPT, 'agy'], {'HERDR_ENV': '1'}))
        message = agy['injectSteps'][0]['systemMessage']['systemMessage']
        self.assertTrue(message.startswith('[herdr-flow] 이 세션은 herdr 안의 메인 세션이다(HERDR_ENV=1).'))
        self.assertIn('호스트: agy', message)
        self.assertEqual(json.loads(self.run_hook([self.SCRIPT, 'agy'], {})), {})
        self.assertIn('호스트: opencode', self.run_hook([self.SCRIPT, 'opencode'], {'HERDR_ENV': '1'}))


class LauncherTest(unittest.TestCase):
    """bin 진입점이 Windows PowerShell(cmd)·Git Bash·POSIX에서 --help와 crew status를 돌린다."""

    def run_bin(self, args):
        env = {k: v for k, v in os.environ.items() if k not in ('HERDR_WORKSPACE_ID', 'HERDR_ENV')}
        env['HERDR_CREW_HOME'] = str(Path(os.environ.get('TEMP', '/tmp')) / 'hflow-test-nohome')
        if os.name == 'nt':
            command = ['cmd', '/c', str(PLUGIN / 'bin' / 'hflow.cmd')] + args
        else:
            sh = shutil.which('sh')
            if not sh:
                self.skipTest('sh 없음')
            command = [sh, str(PLUGIN / 'bin' / 'hflow')] + args
        return spawn.run(command, capture_output=True, env=env, timeout=60)

    def test_help(self):
        proc = self.run_bin(['--help'])
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn('crew', proc.stdout.decode('utf-8', 'replace'))

    def test_crew_status(self):
        proc = self.run_bin(['crew', 'status'])
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn('main:', proc.stdout.decode('utf-8', 'replace'))

    def test_posix_launcher_with_sh(self):
        sh = shutil.which('sh')
        if not sh:
            self.skipTest('sh 없음')
        proc = spawn.run([sh, str(PLUGIN / 'bin' / 'hflow'), '--version'], capture_output=True, timeout=60)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn('hflow', proc.stdout.decode('utf-8', 'replace'))


if __name__ == '__main__':
    unittest.main()
