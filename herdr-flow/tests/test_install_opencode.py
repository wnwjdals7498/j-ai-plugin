"""`hflow install-hosts --host opencode`와 생성되는 opencode 플러그인. 실제 OpenCode는 쓰지 않는다."""
import io
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from unittest.mock import patch

import support  # noqa: F401
from support import spawn
from hflow import install_hosts as ih

NODE = shutil.which('node')

RUNNER = """
import plugin from './plugin.mjs'
const v1 = { system: ['base'] }
const hooks = await plugin.server({})
await hooks['experimental.chat.system.transform']?.({}, v1)
const registered = {}
await plugin.setup({ session: { hook: async (name, fn) => { registered[name] = fn } } })
const v2 = { system: [] }
await registered.context?.(v2)
console.log(JSON.stringify({ id: plugin.id, v1: v1.system, v2: v2.system, hooks: Object.keys(registered) }))
"""


class OpencodeBase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.home = Path(self.tmp.name)
        env = {'HOME': self.tmp.name, 'USERPROFILE': self.tmp.name, 'HERDR_CREW_HOME': self.tmp.name + '/config'}
        env.update({k: os.environ[k] for k in ('PATH', 'PATHEXT', 'SYSTEMROOT', 'SYSTEMDRIVE', 'COMSPEC', 'PROGRAMFILES', 'LOCALAPPDATA') if k in os.environ})
        patcher = patch.dict(os.environ, env, clear=True)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.config = self.home / '.config' / 'opencode'
        self.plugin = self.config / 'plugins' / 'herdr-flow.js'

    def run_main(self, argv, which=('opencode',)):
        with patch.object(ih.shutil, 'which', lambda name: '/bin/' + name if name in which else None), \
                redirect_stdout(io.StringIO()) as out:
            rc = ih.main(argv)
        return rc, out.getvalue()

    def install(self, *extra):
        rc, out = self.run_main(['--apply', '--host', 'opencode', *extra])
        self.assertEqual(rc, 0, out)
        return out

    def tree(self):
        return sorted(str(p.relative_to(self.home)) for p in self.home.rglob('*'))

    def skill(self, name):
        return self.config / 'skills' / name


class InstallOpencodeTest(OpencodeBase):
    def test_dry_run_changes_nothing(self):
        rc, out = self.run_main(['--host', 'opencode'])
        self.assertEqual(rc, 0, out)
        self.assertIn('link create', out)
        self.assertIn('plugin added', out)
        self.assertEqual(self.tree(), [])

    def test_apply_is_idempotent_and_leaves_opencode_config_alone(self):
        self.config.mkdir(parents=True)
        (self.config / 'opencode.json').write_text('{"model": "x/y"}', encoding='utf-8')
        out = self.install()
        self.assertEqual(out.count('link created'), 2, out)
        self.assertIn('plugin added', out)
        self.assertIn('--standalone', out)
        out = self.install()
        self.assertEqual(out.count('link ok'), 2, out)
        self.assertIn('plugin ok', out)
        self.assertEqual((self.config / 'opencode.json').read_text(encoding='utf-8'), '{"model": "x/y"}')
        for name in ih.SKILL_NAMES:
            self.assertTrue(ih.Installer.same(self.skill(name), ih.PLUGIN_ROOT / 'skills' / name))
        text = self.plugin.read_text(encoding='utf-8')
        self.assertIn(ih.OPENCODE_MARK, text)
        self.assertIn(json.dumps(ih.HOOK_SCRIPT.as_posix()), text)
        self.assertNotIn('__HFLOW_', text)
        self.assertEqual(list(self.plugin.parent.iterdir()), [self.plugin])

    def test_default_hosts_do_not_include_opencode(self):
        rc, out = self.run_main(['--apply'])
        self.assertEqual(rc, 0, out)
        self.assertNotIn('opencode: ', out)
        self.assertFalse(self.config.exists())

    def test_without_opencode_executable_nothing_is_installed(self):
        rc, out = self.run_main(['--apply', '--host', 'opencode'], which=())
        self.assertEqual(rc, 0, out)
        self.assertIn('opencode 없음', out)
        self.assertFalse(self.config.exists())

    def test_xdg_config_home_is_used(self):
        os.environ['XDG_CONFIG_HOME'] = str(self.home / 'xdg')
        self.install()
        self.assertTrue((self.home / 'xdg' / 'opencode' / 'plugins' / 'herdr-flow.js').is_file())
        self.assertFalse(self.config.exists())

    def test_changed_content_is_backed_up_outside_the_plugin_pattern(self):
        self.install()
        self.plugin.write_text(f'// {ih.OPENCODE_MARK} old\n', encoding='utf-8')
        out = self.install()
        self.assertIn('plugin updated', out)
        backups = [p.name for p in self.plugin.parent.iterdir() if p != self.plugin]
        self.assertEqual(len(backups), 1, backups)
        # opencode는 plugins/*.{ts,js}를 모두 읽으므로 백업은 그 이름이면 안 된다
        self.assertFalse(backups[0].endswith(('.js', '.ts')), backups)

    def test_a_foreign_plugin_file_stops_before_any_change(self):
        self.plugin.parent.mkdir(parents=True)
        self.plugin.write_text('export default {}\n', encoding='utf-8')
        rc, out = self.run_main(['--apply', '--host', 'opencode'])
        self.assertEqual(rc, 2, out)
        self.assertIn('STOP:', out)
        self.assertEqual(self.plugin.read_text(encoding='utf-8'), 'export default {}\n')
        self.assertFalse(os.path.lexists(self.skill('herdr-flow-main')))

    def test_a_python_that_does_not_run_stops_before_any_change(self):
        rc, out = self.run_main(['--apply', '--host', 'opencode', '--python', str(self.home / 'no-such-python')])
        self.assertEqual(rc, 2, out)
        self.assertIn('STOP:', out)
        self.assertEqual(self.tree(), [])

    def test_remove_deletes_only_what_was_installed(self):
        self.install()
        other = self.plugin.parent / 'other.js'
        other.write_text('export default {}\n', encoding='utf-8')
        before = self.tree()
        rc, out = self.run_main(['--remove', '--host', 'opencode'])
        self.assertEqual(rc, 0, out)
        self.assertIn('plugin remove', out)
        self.assertEqual(self.tree(), before)
        # opencode를 먼저 지운 뒤에도 제거할 수 있어야 한다
        rc, out = self.run_main(['--apply', '--remove', '--host', 'opencode'], which=())
        self.assertEqual(rc, 0, out)
        self.assertIn('plugin removed', out)
        self.assertEqual(out.count('link removed'), 2, out)
        self.assertFalse(self.plugin.exists())
        self.assertTrue(other.is_file())
        for name in ih.SKILL_NAMES:
            self.assertFalse(os.path.lexists(self.skill(name)))
            self.assertTrue((ih.PLUGIN_ROOT / 'skills' / name / 'SKILL.md').is_file())
        rc, out = self.run_main(['--apply', '--remove', '--host', 'opencode'])
        self.assertEqual(rc, 0, out)
        self.assertNotIn('removed', out)

    def test_remove_leaves_a_real_folder_and_a_foreign_plugin_file(self):
        real = self.skill('herdr-flow-main')
        real.mkdir(parents=True)
        (real / 'SKILL.md').write_text('mine', encoding='utf-8')
        self.plugin.parent.mkdir(parents=True)
        self.plugin.write_text('export default {}\n', encoding='utf-8')
        before = self.tree()
        rc, out = self.run_main(['--apply', '--remove', '--host', 'opencode'])
        self.assertEqual(rc, 0, out)
        self.assertIn('링크가 아니라 건드리지 않음', out)
        self.assertIn('herdr-flow가 만든 파일이 아니라', out)
        self.assertEqual(self.tree(), before)

    def test_remove_keeps_a_link_this_command_did_not_make(self):
        self.install()
        fork = self.home / 'my-fork' / 'skills' / 'herdr-flow-main'
        fork.mkdir(parents=True)
        link = self.skill('herdr-flow-main')
        ih.Installer.remove_link(link)
        ih.Installer(True).make_dir_link(link, fork)
        rc, out = self.run_main(['--apply', '--remove', '--host', 'opencode'])
        self.assertEqual(rc, 0, out)
        self.assertIn('이 명령이 만든 링크가 아니라', out)
        self.assertTrue(ih.Installer.is_link(link))
        self.assertFalse(os.path.lexists(self.skill('herdr-flow-sub')))

    def test_remove_keeps_links_in_a_skills_folder_shared_with_claude(self):
        claude_skills = self.home / '.claude' / 'skills'
        claude_skills.mkdir(parents=True)
        self.config.mkdir(parents=True)
        ih.Installer(True).make_dir_link(self.config / 'skills', claude_skills)
        for name in ih.SKILL_NAMES:
            ih.Installer(True).make_dir_link(claude_skills / name, ih.PLUGIN_ROOT / 'skills' / name)
        rc, out = self.run_main(['--apply', '--remove', '--host', 'opencode'])
        self.assertEqual(rc, 0, out)
        self.assertIn('함께 쓰는 스킬 폴더라 지우지 않음', out)
        for name in ih.SKILL_NAMES:
            self.assertTrue(ih.Installer.is_link(claude_skills / name), out)

    def test_remove_from_a_newer_version_deletes_the_links_of_the_older_one(self):
        old = self.home / 'cache' / 'herdr-flow' / '0.1.0'
        for part in ('skills', 'hooks'):
            shutil.copytree(ih.PLUGIN_ROOT / part, old / part, ignore=shutil.ignore_patterns('__pycache__'))
        self.install('--plugin-root', str(old))
        rc, out = self.run_main(['--apply', '--host', 'opencode'])
        self.assertEqual(rc, 2, out)   # 옛 링크가 있으면 설치는 멈춘다(INSTALL.md 갱신 절차)
        rc, out = self.run_main(['--apply', '--remove', '--host', 'opencode'])
        self.assertEqual(rc, 0, out)
        self.assertEqual(out.count('link removed'), 2, out)
        self.assertTrue((old / 'skills' / 'herdr-flow-main' / 'SKILL.md').is_file())
        self.install()

    def test_remove_needs_exactly_the_opencode_host(self):
        for argv in (['--remove'], ['--remove', '--host', 'claude'], ['--remove', '--host', 'opencode', '--host', 'agy'],
                     ['--remove', '--legacy-only', '--host', 'opencode']):
            rc, out = self.run_main(['--apply', *argv])
            self.assertEqual(rc, 2, (argv, out))
            self.assertIn('STOP:', out)
        self.assertEqual(self.tree(), [])

    def test_legacy_only_unlinks_old_herdr_crew(self):
        old = self.home / 'old-repo' / 'herdr-crew'
        old.mkdir(parents=True)
        link = self.skill('herdr-crew')
        link.parent.mkdir(parents=True)
        ih.Installer(True).make_dir_link(link, old)
        rc, out = self.run_main(['--apply', '--legacy-only', '--host', 'opencode'])
        self.assertEqual(rc, 0, out)
        self.assertIn('old link removed', out)
        self.assertFalse(os.path.lexists(link))
        self.assertTrue(old.is_dir())
        self.assertFalse(self.plugin.exists())


@unittest.skipUnless(NODE, 'node 없음')
class OpencodePluginTest(OpencodeBase):
    """생성된 플러그인을 Node로 불러 V1(server)·V2(setup) 훅이 시스템 문맥에 넣는 것을 본다."""

    def load(self, env, argv=(), python=None):
        folder = self.home / 'load dir'
        folder.mkdir(exist_ok=True)
        (folder / 'plugin.mjs').write_text(ih.opencode_plugin_text(python or sys.executable), encoding='utf-8')
        (folder / 'runner.mjs').write_text(RUNNER, encoding='utf-8')
        base = {k: os.environ[k] for k in ('PATH', 'SYSTEMROOT') if k in os.environ}
        result = spawn.run([NODE, str(folder / 'runner.mjs'), *argv], capture_output=True, env=dict(base, **env), timeout=60)
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout.decode('utf-8'))

    def assertSilent(self, result):
        self.assertEqual((result['v1'], result['v2'], result['hooks']), (['base'], [], []))

    def test_main_session_gets_the_main_guidance(self):
        result = self.load({'HERDR_ENV': '1'})
        self.assertEqual(result['id'], 'herdr-flow')
        for text in (result['v1'][1], result['v2'][0]['text']):
            self.assertIn('메인 세션', text)
            self.assertIn('호스트: opencode', text)
            self.assertIn('herdr-flow-main 스킬을 읽고 따른다', text)
        self.assertEqual(result['v2'][0]['type'], 'text')

    def test_sub_session_gets_no_main_guidance(self):
        result = self.load({'HERDR_ENV': '1', 'HERDR_CREW_ROLE': 'sub'})
        for text in (result['v1'][1], result['v2'][0]['text']):
            self.assertIn('서브 세션', text)
            self.assertNotIn('메인 세션', text)
            self.assertNotIn('읽고 따른다', text)

    def test_outside_herdr_nothing_is_added(self):
        self.assertSilent(self.load({}))

    def test_a_shared_server_adds_nothing(self):
        for argv in (['serve', '--service'], ['serve', '--port', '4096']):
            self.assertSilent(self.load({'HERDR_ENV': '1'}, argv))
        private = self.load({'HERDR_ENV': '1'}, ['serve', '--stdio', '--port', '0'])
        self.assertIn('메인 세션', private['v1'][1])

    def test_a_missing_python_does_not_break_opencode(self):
        self.assertSilent(self.load({'HERDR_ENV': '1'}, python=str(self.home / 'no-such-python')))


if __name__ == '__main__':
    unittest.main()
