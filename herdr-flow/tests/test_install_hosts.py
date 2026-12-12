import io
import json
import os
from pathlib import Path
import stat
import shutil
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from unittest.mock import patch

import support  # noqa: F401
from hflow import install_hosts as ih
from hflow import util

PYTHON = Path(sys.executable).as_posix()


def shells():
    """이 컴퓨터에서 훅 명령이 실행될 수 있는 셸: {이름: 명령 문자열을 실행하는 함수}."""
    if not util.WINDOWS:
        return {'sh': lambda cmd, env: subprocess.run(['/bin/sh', '-c', cmd], capture_output=True, env=env, timeout=60)}
    found = {'cmd': lambda cmd, env: subprocess.run(cmd, shell=True, capture_output=True, env=env, timeout=60)}
    git = shutil.which('git')
    bash = next((p / 'bin' / 'bash.exe' for p in (Path(git).resolve().parents if git else ())
                 if (p / 'bin' / 'bash.exe').is_file()), None)
    if bash:
        found['bash'] = lambda cmd, env: subprocess.run([str(bash), '-c', cmd], capture_output=True, env=env, timeout=60)
    powershell = shutil.which('powershell')
    if powershell:
        found['powershell'] = lambda cmd, env: subprocess.run([powershell, '-NoProfile', '-NonInteractive', '-Command', cmd],
                                                              capture_output=True, env=env, timeout=60)
    return found


def which_of(*names):
    return lambda name: '/bin/' + name if name in names else None


class InstallHostsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.home = Path(self.tmp.name)
        # Windows의 Path.home()은 HOME이 아니라 USERPROFILE을 본다. SYSTEMROOT·COMSPEC은 Windows 하위 프로세스에 필요하다.
        env = {'HOME': self.tmp.name, 'USERPROFILE': self.tmp.name, 'HERDR_CREW_HOME': self.tmp.name + '/config'}
        env.update({k: os.environ[k] for k in ('PATH', 'PATHEXT', 'SYSTEMROOT', 'COMSPEC', 'PROGRAMFILES', 'LOCALAPPDATA') if k in os.environ})
        patcher = patch.dict(os.environ, env, clear=True)
        patcher.start()
        self.addCleanup(patcher.stop)

    # ---- 보조 ----
    def make_home_dirs(self):
        for d in ('.claude', '.claude-personal', '.codex', '.gemini/config'):
            (self.home / d).mkdir(parents=True, exist_ok=True)

    def make_link(self, dst, src):
        dst.parent.mkdir(parents=True, exist_ok=True)
        ih.Installer(True).make_dir_link(dst, src)

    def run_main(self, argv, which=('claude', 'claude-per', 'codex', 'agy')):
        with patch.object(ih.shutil, 'which', which_of(*which)), redirect_stdout(io.StringIO()) as out:
            rc = ih.main(argv)
        return rc, out.getvalue()

    @staticmethod
    def lines(text):
        return '\n'.join(line for line in text.splitlines() if not line.startswith('[dry-run]'))

    def legacy_fixture(self):
        """옛 herdr-crew 링크 3종(대상 폴더에 keep.txt)과 옛 훅 4곳을 만든다. 원본 폴더 경로를 돌려준다."""
        self.make_home_dirs()
        old_repo = self.home / 'old-repo'
        for name in ('herdr-crew', 'herdr-crew-codex', 'herdr-crew-agy'):
            (old_repo / name).mkdir(parents=True)
            (old_repo / name / 'keep.txt').write_text('keep', encoding='utf-8')
        self.make_link(self.home / '.claude' / 'skills' / 'herdr-crew', old_repo / 'herdr-crew')
        self.make_link(self.home / '.codex' / 'skills' / 'herdr-crew-codex', old_repo / 'herdr-crew-codex')
        self.make_link(self.home / '.gemini' / 'config' / 'skills' / 'herdr-crew-agy', old_repo / 'herdr-crew-agy')
        claude = {'model': 'sonnet', 'hooks': {
            'SessionStart': [
                {'matcher': '.*', 'hooks': [{'type': 'command', 'command': 'echo before', 'timeout': 3}]},
                {'matcher': '^(startup|resume|clear|compact)$', 'hooks': [{'type': 'command', 'command': 'sh /old/herdr-crew-claude/core/hooks/session-start.sh claude', 'timeout': 5}]},
                {'matcher': '.*', 'hooks': [{'type': 'command', 'command': 'echo after', 'timeout': 4}]}],
            'Stop': [{'hooks': [{'type': 'command', 'command': 'echo stop'}]}]}}
        codex = {'hooks': {'SessionStart': [
            {'hooks': [{'command': 'echo codex-first', 'timeout': 2, 'type': 'command'}]},
            {'hooks': [{'command': 'python3 /old/herdr-crew/hooks/session-start.py codex', 'timeout': 5, 'type': 'command'}]}]}}
        agy = {'other-hook': {'SessionStart': [{'type': 'command', 'command': 'echo other'}]},
               'herdr-crew': {'SessionStart': [
                   {'type': 'command', 'command': 'echo agy-before', 'timeout': 2},
                   {'type': 'command', 'command': 'python3 /old/herdr-crew/hooks/session-start.py agy', 'timeout': 5}]}}
        self.files = {self.home / '.claude' / 'settings.json': claude, self.home / '.codex' / 'hooks.json': codex,
                      self.home / '.gemini' / 'config' / 'hooks.json': agy}
        for path, data in self.files.items():
            path.write_text(json.dumps(data), encoding='utf-8')
        return old_repo

    def snapshot(self):
        return {p: p.read_text(encoding='utf-8') for p in self.files}

    # ---- 기본 동작 ----
    def test_default_is_dry_run_and_changes_nothing(self):
        self.legacy_fixture()
        before = self.snapshot()
        rc, out = self.run_main([])
        self.assertEqual(rc, 0, out)
        self.assertIn('[dry-run]', out)
        self.assertIn('--apply', out)
        self.assertEqual(self.snapshot(), before)
        for p in self.files:
            self.assertEqual(list(p.parent.glob(p.name + '.bak-*')), [])
        self.assertTrue(os.path.lexists(self.home / '.claude' / 'skills' / 'herdr-crew'))
        self.assertFalse(os.path.lexists(self.home / '.claude' / 'skills' / 'herdr-flow-main'))
        self.assertIn('--legacy-only', out)
        rc, out = self.run_main(['--legacy-only'])
        self.assertEqual(rc, 0, out)
        self.assertIn('old link remove', out)
        self.assertEqual(self.snapshot(), before)
        self.assertTrue(os.path.lexists(self.home / '.claude' / 'skills' / 'herdr-crew'))

    def test_apply_installs_and_is_idempotent(self):
        self.make_home_dirs()
        (self.home / '.claude' / 'settings.json').write_text('{"model": "sonnet"}', encoding='utf-8')
        rc, out1 = self.run_main(['--apply'])
        self.assertEqual(rc, 0, out1)
        rc, out2 = self.run_main(['--apply'])
        self.assertEqual(rc, 0, out2)
        # 기본 대상은 claude 계정 2개와 agy다. codex는 --host codex가 있어야 설치한다.
        self.assertEqual(out1.count('hook added'), 3, out1)
        self.assertEqual(out1.count('link created'), 6, out1)
        self.assertEqual(out2.count('hook ok'), 3, out2)
        self.assertEqual(out2.count('link ok'), 6, out2)
        self.assertEqual(len(list((self.home / '.claude').glob('settings.json.bak-*-herdr-flow'))), 1)
        settings = json.loads((self.home / '.claude' / 'settings.json').read_text(encoding='utf-8'))
        self.assertEqual(settings['model'], 'sonnet')
        self.assertEqual(len(settings['hooks']['SessionStart']), 1)
        command = settings['hooks']['SessionStart'][0]['hooks'][0]['command']
        self.assertTrue(command.endswith(' claude'))
        self.assertIn('session_start.py', command)
        for folder in ('.claude', '.claude-personal'):
            for name in ih.SKILL_NAMES:
                self.assertTrue(ih.Installer.same(self.home / folder / 'skills' / name, ih.PLUGIN_ROOT / 'skills' / name))
        agy = json.loads((self.home / '.gemini/config/hooks.json').read_text(encoding='utf-8'))
        self.assertIn('session_start.py', agy['herdr-flow']['SessionStart'][0]['command'])
        self.assertFalse((self.home / '.codex' / 'skills').exists())
        self.assertFalse((self.home / '.codex' / 'hooks.json').exists())

    def test_host_option_and_python_option(self):
        self.make_home_dirs()
        rc, out = self.run_main(['--apply', '--host', 'codex', '--python', PYTHON])
        self.assertEqual(rc, 0, out)
        data = json.loads((self.home / '.codex' / 'hooks.json').read_text(encoding='utf-8'))
        command = data['hooks']['SessionStart'][0]['hooks'][0]['command']
        self.assertIn(Path(PYTHON).name, command.split(' session_start')[0])
        self.assertTrue(command.endswith(' codex'))
        self.assertFalse((self.home / '.claude' / 'skills').exists())
        self.assertFalse((self.home / '.gemini' / 'config' / 'hooks.json').exists())

    # ---- 훅 명령(C6) ----
    def assertRunsInEveryShell(self, command):
        env = {k: v for k, v in os.environ.items() if not k.startswith('HFLOW_')}
        env.update(HERDR_ENV='1', HERDR_CREW_ROLE='sub')
        for name, run in shells().items():
            result = run(command, env)
            self.assertEqual(result.returncode, 0, (name, command, result.stderr))
            self.assertIn(b'[herdr-flow]', result.stdout, (name, command))

    def test_the_recorded_command_runs_in_every_shell(self):
        self.make_home_dirs()
        rc, out = self.run_main(['--apply', '--host', 'claude', '--host', 'agy'])
        self.assertEqual(rc, 0, out)
        for path in (self.home / '.claude' / 'settings.json', self.home / '.gemini' / 'config' / 'hooks.json'):
            data = json.loads(path.read_text(encoding='utf-8'))
            starts = data['hooks']['SessionStart'][0]['hooks'] if 'hooks' in data else data['herdr-flow']['SessionStart']
            command = starts[0]['command']
            self.assertNotIn('\\', command)
            self.assertRunsInEveryShell(command)

    def test_a_script_path_with_spaces_still_runs_in_every_shell(self):
        folder = self.home / 'plug in' / 'hooks'
        folder.mkdir(parents=True)
        shutil.copy(str(ih.HOOK_SCRIPT), str(folder / 'session_start.py'))
        with patch.object(ih, 'HOOK_SCRIPT', folder / 'session_start.py'):
            command = ih.hook_cmd(PYTHON, 'claude')
        self.assertRunsInEveryShell(command)

    def test_python_path_with_spaces_is_never_recorded_in_a_form_a_shell_cannot_run(self):
        spaced = str(self.home / 'dir with space' / 'python')
        if not util.WINDOWS:
            self.assertTrue(ih.hook_cmd(spaced, 'agy').startswith("'"))
            return
        with self.assertRaises(ih.Stop):  # 없는 경로라 짧은 이름이 없다
            ih.hook_cmd(spaced, 'agy')
        real = Path(os.environ.get('PROGRAMFILES', ''))
        if ' ' in str(real) and real.is_dir():
            try:
                command = ih.hook_cmd(str(real), 'agy')
            except ih.Stop:
                return  # 짧은 이름이 꺼진 볼륨
            self.assertNotIn('"', command.split(' ')[0])
            self.assertNotIn('Program Files', command.split(' ')[0])

    def test_a_command_that_does_not_run_stops_before_any_change(self):
        self.make_home_dirs()
        settings = self.home / '.claude' / 'settings.json'
        settings.write_text('{"model": "sonnet"}', encoding='utf-8')
        rc, out = self.run_main(['--apply', '--python', str(self.home / 'no-such-python')])
        self.assertEqual(rc, 2, out)
        self.assertIn('STOP:', out)
        self.assertEqual(settings.read_text(encoding='utf-8'), '{"model": "sonnet"}')
        self.assertFalse(os.path.lexists(self.home / '.claude' / 'skills' / 'herdr-flow-main'))

    # ---- 옛 herdr-crew 해제 ----
    def test_apply_leaves_the_old_herdr_crew_alone(self):
        self.legacy_fixture()
        before = self.snapshot()
        rc, out = self.run_main(['--apply'])
        self.assertEqual(rc, 0, out)
        for old in ('.claude/skills/herdr-crew', '.codex/skills/herdr-crew-codex', '.gemini/config/skills/herdr-crew-agy'):
            self.assertTrue(os.path.lexists(self.home / old), old)
        self.assertEqual(self.snapshot()[self.home / '.codex' / 'hooks.json'], before[self.home / '.codex' / 'hooks.json'])
        self.assertIn('herdr-crew', (self.home / '.claude' / 'settings.json').read_text(encoding='utf-8'))
        self.assertIn('herdr-crew', (self.home / '.gemini/config/hooks.json').read_text(encoding='utf-8'))
        self.assertIn('--legacy-only', out)  # 남아 있음을 알린다
        self.assertNotIn('old link', out)

    def test_legacy_only_removes_old_links_and_hooks_and_is_idempotent(self):
        old_repo = self.legacy_fixture()
        rc, out = self.run_main(['--apply', '--legacy-only'])
        self.assertEqual(rc, 0, out)
        after_first = self.snapshot()
        rc, out2 = self.run_main(['--apply', '--legacy-only'])
        self.assertEqual(rc, 0, out2)
        self.assertEqual(self.snapshot(), after_first)
        for old in ('.claude/skills/herdr-crew', '.codex/skills/herdr-crew-codex', '.gemini/config/skills/herdr-crew-agy'):
            self.assertFalse(os.path.lexists(self.home / old), old)
        for name in ('herdr-crew', 'herdr-crew-codex', 'herdr-crew-agy'):
            self.assertEqual((old_repo / name / 'keep.txt').read_text(encoding='utf-8'), 'keep')
        self.assertEqual(out.count('old link removed'), 3, out)
        self.assertEqual(out.count('old hook removed'), 3, out)
        for p in self.files:
            self.assertEqual(len(list(p.parent.glob(p.name + '.bak-*-herdr-flow'))), 1, p)
        claude = json.loads((self.home / '.claude' / 'settings.json').read_text(encoding='utf-8'))
        self.assertEqual([e['hooks'][0]['command'] for e in claude['hooks']['SessionStart']], ['echo before', 'echo after'])
        self.assertEqual(claude['hooks']['Stop'], self.files_orig_stop())
        codex = json.loads((self.home / '.codex' / 'hooks.json').read_text(encoding='utf-8'))
        self.assertEqual([e['hooks'][0]['command'] for e in codex['hooks']['SessionStart']], ['echo codex-first'])
        agy = json.loads((self.home / '.gemini/config/hooks.json').read_text(encoding='utf-8'))
        self.assertEqual(list(agy), ['other-hook', 'herdr-crew'])
        self.assertEqual([h['command'] for h in agy['herdr-crew']['SessionStart']], ['echo agy-before'])
        self.assertEqual(agy['other-hook'], {'SessionStart': [{'type': 'command', 'command': 'echo other'}]})

    def test_legacy_only_can_be_limited_to_one_host(self):
        self.legacy_fixture()
        rc, out = self.run_main(['--apply', '--legacy-only', '--host', 'agy'])
        self.assertEqual(rc, 0, out)
        self.assertFalse(os.path.lexists(self.home / '.gemini/config/skills/herdr-crew-agy'))
        self.assertTrue(os.path.lexists(self.home / '.claude/skills/herdr-crew'))
        self.assertTrue(os.path.lexists(self.home / '.codex/skills/herdr-crew-codex'))

    def files_orig_stop(self):
        return [{'hooks': [{'type': 'command', 'command': 'echo stop'}]}]

    def test_agy_legacy_key_removed_when_empty(self):
        self.make_home_dirs()
        path = self.home / '.gemini' / 'config' / 'hooks.json'
        path.write_text(json.dumps({'herdr-crew': {'SessionStart': [
            {'type': 'command', 'command': 'python3 /old/herdr-crew/hooks/session-start.py agy'}]}}), encoding='utf-8')
        rc, out = self.run_main(['--apply', '--legacy-only'])
        self.assertEqual(rc, 0, out)
        self.assertEqual(json.loads(path.read_text(encoding='utf-8')), {})

    def test_legacy_only_does_not_install(self):
        self.legacy_fixture()
        rc, out = self.run_main(['--apply', '--legacy-only'])
        self.assertEqual(rc, 0, out)
        self.assertFalse(os.path.lexists(self.home / '.claude' / 'skills' / 'herdr-flow-main'))
        claude = json.loads((self.home / '.claude' / 'settings.json').read_text(encoding='utf-8'))
        self.assertEqual(len(claude['hooks']['SessionStart']), 2)
        self.assertFalse(os.path.lexists(self.home / '.claude' / 'skills' / 'herdr-crew'))

    def test_real_dir_or_wrong_target_is_left_alone(self):
        self.make_home_dirs()
        real_dir = self.home / '.codex' / 'skills' / 'herdr-crew-codex'
        real_dir.mkdir(parents=True)
        (real_dir / 'data.txt').write_text('important', encoding='utf-8')
        other = self.home / 'other-skill'
        other.mkdir()
        self.make_link(self.home / '.gemini' / 'config' / 'skills' / 'herdr-crew-agy', other)
        rc, out = self.run_main(['--apply', '--legacy-only'])
        self.assertEqual(rc, 0, out)
        self.assertIn('링크가 아니라 건드리지 않음', out)
        self.assertIn('링크 대상 이름이 달라 건드리지 않음', out)
        self.assertEqual((real_dir / 'data.txt').read_text(encoding='utf-8'), 'important')
        self.assertTrue(os.path.lexists(self.home / '.gemini' / 'config' / 'skills' / 'herdr-crew-agy'))
        self.assertTrue(other.is_dir())

    def test_link_creation_failure_stops_before_the_hook_is_written(self):
        self.make_home_dirs()

        def fail(inst, dst, src):
            raise OSError('simulated link failure')

        with patch.object(ih.Installer, 'make_dir_link', fail):
            rc, out = self.run_main(['--apply'], which=('agy',))
        self.assertEqual(rc, 2)
        self.assertIn('STOP:', out)
        self.assertFalse((self.home / '.gemini' / 'config' / 'hooks.json').exists())

    # ---- 사전 검사 ----
    def test_conflicting_new_link_stops_without_changes(self):
        self.make_home_dirs()
        (self.home / '.codex' / 'skills' / 'herdr-flow-main').mkdir(parents=True)
        rc, out = self.run_main(['--apply', '--host', 'codex', '--host', 'claude'])
        self.assertEqual(rc, 2)
        self.assertIn('STOP:', out)
        self.assertFalse(os.path.lexists(self.home / '.claude' / 'skills' / 'herdr-flow-main'))

    def test_preflight_prevents_partial_apply(self):
        old_repo = self.legacy_fixture()
        codex_path = self.home / '.codex' / 'hooks.json'
        before = self.snapshot()

        def assert_untouched():
            self.assertTrue(os.path.lexists(self.home / '.claude' / 'skills' / 'herdr-crew'))
            self.assertFalse(os.path.lexists(self.home / '.claude' / 'skills' / 'herdr-flow-main'))
            self.assertTrue(os.path.lexists(self.home / '.gemini/config/skills/herdr-crew-agy'))
            for p in (self.home / '.claude' / 'settings.json', self.home / '.gemini/config/hooks.json'):
                self.assertEqual(p.read_text(encoding='utf-8'), before[p])
            self.assertTrue((old_repo / 'herdr-crew' / 'keep.txt').exists())

        # 1) JSON 후행 쉼표 오류
        codex_path.write_text('{"hooks": {},}', encoding='utf-8')
        rc, out = self.run_main(['--apply', '--host', 'codex', '--host', 'claude', '--host', 'agy'])
        self.assertEqual(rc, 2)
        self.assertIn('STOP:', out)
        assert_untouched()
        # 2) UTF-8 BOM
        codex_path.write_bytes(b'\xef\xbb\xbf{"hooks": {}}')
        rc, out = self.run_main(['--apply', '--host', 'codex', '--host', 'claude', '--host', 'agy'])
        self.assertEqual(rc, 2)
        assert_untouched()
        # 3) 읽기 전용 파일(바꿀 내용이 있을 때)
        codex_path.write_text(before[codex_path], encoding='utf-8')
        os.chmod(codex_path, stat.S_IREAD)
        self.addCleanup(lambda: os.chmod(codex_path, stat.S_IREAD | stat.S_IWRITE) if codex_path.exists() else None)
        rc, out = self.run_main(['--apply', '--host', 'codex', '--host', 'claude', '--host', 'agy'])
        self.assertEqual(rc, 2)
        self.assertIn('STOP:', out)
        assert_untouched()

    def test_agy_preserves_other_keys_and_rejects_non_dict(self):
        self.make_home_dirs()
        path = self.home / '.gemini' / 'config' / 'hooks.json'
        path.write_text(json.dumps({'other': {'SessionStart': [{'type': 'command', 'command': 'echo other'}]},
                                    'herdr-flow': {'enabled': False, 'PreInvocation': [{'type': 'command', 'command': 'echo pre'}]}}), encoding='utf-8')
        rc, out1 = self.run_main(['--apply'], which=('agy',))
        rc2, out2 = self.run_main(['--apply'], which=('agy',))
        self.assertEqual((rc, rc2), (0, 0))
        data = json.loads(path.read_text(encoding='utf-8'))
        self.assertEqual(data['other'], {'SessionStart': [{'type': 'command', 'command': 'echo other'}]})
        self.assertIs(data['herdr-flow']['enabled'], False)
        self.assertEqual(data['herdr-flow']['PreInvocation'], [{'type': 'command', 'command': 'echo pre'}])
        self.assertEqual(len(data['herdr-flow']['SessionStart']), 1)
        self.assertEqual(out1.count('hook added'), 1, out1)
        self.assertEqual(out2.count('hook ok'), 1, out2)
        # herdr-flow 항목이 객체가 아니면 아무것도 바꾸지 않고 STOP
        path.write_text(json.dumps({'herdr-flow': 'invalid'}), encoding='utf-8')
        claude_p = self.home / '.claude' / 'settings.json'
        claude_p.write_text('{"model": "sonnet"}', encoding='utf-8')
        rc, out = self.run_main(['--apply'], which=('claude', 'agy'))
        self.assertEqual(rc, 2)
        self.assertIn('STOP:', out)
        self.assertFalse(os.path.lexists(self.home / '.claude' / 'skills' / 'herdr-flow-main'))
        self.assertEqual(claude_p.read_text(encoding='utf-8'), '{"model": "sonnet"}')

    def test_shared_skills_folder_and_shared_config_dir(self):
        for d in ('.claude/skills', '.claude-company', '.codex', '.gemini/config'):
            (self.home / d).mkdir(parents=True, exist_ok=True)
        self.make_link(self.home / '.claude-company' / 'skills', self.home / '.claude' / 'skills')
        util.write_json(util.home() / 'local.json', {'agents': {
            'claude-co': {'command': 'claude', 'config_dir': '~/.claude-company', 'env': {'CLAUDE_CONFIG_DIR': '~/.claude-company'}},
            'claude-per': {'command': 'claude', 'config_dir': '~/.claude', 'env': {'CLAUDE_CONFIG_DIR': None}}}})
        rc, out = self.run_main(['--apply'], which=('claude', 'agy'))
        self.assertEqual(rc, 0, out)
        self.assertEqual(out.count('link created'), 4, out)  # .claude/skills(공유)와 agy 각 2개
        self.assertTrue(ih.Installer.same(self.home / '.claude-company' / 'skills' / 'herdr-flow-main', ih.PLUGIN_ROOT / 'skills' / 'herdr-flow-main'))
        rc, out = self.run_main(['--apply'], which=('claude', 'agy'))
        self.assertEqual(out.count('hook ok'), 3, out)

    # ---- 훅 문구 판별 ----
    def test_hook_command_matchers(self):
        for cmd in (
            'python3 /repo/herdr-crew/hooks/session-start.py claude',
            'python3 "/path with space/herdr-crew/hooks/session-start.py" claude',
            r'python3 C:\repo\herdr-crew-core\hooks\session-start.py codex',
            r'python3 "C:\path with space\herdr-crew-core\hooks\session-start.py" agy',
            'sh /x/.claude/skills/herdr-crew-claude/core/hooks/session-start.sh claude',
            "sh '/x/dir space/herdr-crew-codex/core/hooks/session-start.sh' codex",
            'sh ~/.gemini/config/skills/herdr-crew-agy/core/hooks/session-start.sh agy',
            'sh herdr-crew/hooks/session-start.sh claude',
            r'python3 herdr-crew-claude\core\hooks\session-start.py claude',
        ):
            self.assertTrue(ih.is_legacy_hook_cmd(cmd), cmd)
        for cmd in (
            'sh ~/my-herdr-crew-tools/session-start.sh --notify',
            'sh ~/my-herdr-crew/hooks/session-start.sh claude',
            'sh ~/herdr-crew-custom/hooks/session-start.sh claude',
            'sh ~/herdr-crew-claude/hooks/session-start.sh claude',
            'sh ~/herdr-crew-other/core/hooks/session-start.sh other',
            'sh ~/herdr-crew/hooks/session-start.sh.bak claude',
            'sh ~/herdr-crew/session-start.sh claude',
            'python /x/herdr-flow/plugins/herdr-flow/hooks/session_start.py claude',
        ):
            self.assertFalse(ih.is_legacy_hook_cmd(cmd), cmd)
        self.assertTrue(ih.is_new_hook_cmd('python /x/herdr-flow/plugins/herdr-flow/hooks/session_start.py claude'))
        self.assertFalse(ih.is_new_hook_cmd('python /x/herdr-crew/hooks/session-start.py claude'))

    def test_user_hook_with_similar_name_is_preserved(self):
        self.make_home_dirs()
        user_cmd = 'sh ~/my-herdr-crew-tools/session-start.sh --notify'
        path = self.home / '.claude' / 'settings.json'
        path.write_text(json.dumps({'hooks': {'SessionStart': [{'matcher': '.*', 'hooks': [{'type': 'command', 'command': user_cmd}]}]}}), encoding='utf-8')
        rc, out = self.run_main(['--apply'], which=('claude',))
        self.assertEqual(rc, 0, out)
        starts = json.loads(path.read_text(encoding='utf-8'))['hooks']['SessionStart']
        self.assertEqual(len(starts), 2)
        self.assertEqual(starts[0]['hooks'][0]['command'], user_cmd)
        self.assertIn('session_start.py', starts[1]['hooks'][0]['command'])


if __name__ == '__main__':
    unittest.main()
