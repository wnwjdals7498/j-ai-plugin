"""L1 정책(`policy.decide`) 시험: 도구 호출 JSON 고정 자료별 allow/escalate/deny, 경로 우회, 윈도 경로."""
import os
import unittest

import guardsupport
from guardsupport import GuardCase, load_fixture, subst
from hflow import policy
from hflow.guard_types import Context

CASES = load_fixture('guard_calls.json')
ACCEPT = guardsupport.ACCEPTANCE


class FixtureCallsTest(GuardCase):
    def test_every_fixture(self):
        failures = []
        for case in CASES:
            if case.get('os') not in (None, os.name):
                continue          # Windows 경로 형식(드라이브·역슬래시) 전용 사례: POSIX에서는 상대 경로 이름일 뿐이라 같은 판정이 성립하지 않는다
            mapping = self.mapping
            ctx = self.context(cwd=subst(case.get('cwd', '{WT}'), mapping), shell=case.get('shell', 'auto'))
            call = policy.Call(case['tool'], subst(case['input'], mapping))
            verdict = policy.decide(call, ctx)
            wanted = case.get('rule')
            if verdict.kind != case['expect'] or (wanted and verdict.rule != wanted):
                failures.append('%s: 기대 %s/%s, 실제 %s/%s (%s)' % (case['name'], case['expect'], wanted, verdict.kind, verdict.rule, verdict.reason))
        self.assertEqual(failures, [], '\n' + '\n'.join(failures))

    def test_fixture_covers_every_kind_and_both_shells(self):
        kinds = {case['expect'] for case in CASES}
        self.assertEqual(kinds, {'allow', 'escalate', 'deny'})
        self.assertTrue(any(case['tool'] == 'PowerShell' for case in CASES))
        self.assertGreaterEqual(len(CASES), 200)

    def test_fixture_file_holds_no_secret_shaped_text(self):
        text = (guardsupport.FIXTURES / 'guard_calls.json').read_text(encoding='utf-8')
        for fake in guardsupport.FAKE_SECRETS.values():
            self.assertNotIn(fake, text)


class VerdictShapeTest(GuardCase):
    def decide(self, tool, **tool_input):
        return policy.decide(policy.Call(tool, subst(tool_input, self.mapping)), self.context())

    def test_escalate_carries_needs_for_l2(self):
        v = self.decide('Write', file_path='{WT}/docs/n.md', content='x')
        self.assertEqual(v.kind, 'escalate')
        self.assertEqual(v.needs, (('write', 'docs/n.md'),))
        v = self.decide('Edit', file_path='{WT}/docs/n.md', old_string='a', new_string='b')
        self.assertEqual(v.needs, (('edit', 'docs/n.md'),))

    def test_shell_escalate_needs_whole_command_string(self):
        v = self.decide('Bash', command='  pytest   -q  ')
        self.assertEqual(v.needs, (('command', 'pytest   -q'),))  # 원문 그대로(앞뒤 공백만 뺀다)

    def test_long_command_target_is_the_whole_text_and_is_stable(self):
        long = 'pytest ' + 'x' * 400
        v1, v2 = self.decide('Bash', command=long), self.decide('Bash', command=long)
        self.assertEqual(v1.needs[0][1], long)
        self.assertEqual(v1.needs, v2.needs)
        self.assertNotEqual(v1.needs, self.decide('Bash', command=long + 'y').needs)

    def test_deny_human_flag(self):
        self.assertTrue(self.decide('Bash', command='git push').human)
        self.assertTrue(self.decide('Write', file_path='{OTHER}/x', content='x').human)
        self.assertFalse(self.decide('Bash', command='hflow queue add').human)
        self.assertFalse(self.decide('Bash', command=5).human)

    def test_research_task_uses_same_scope_rules(self):
        ctx = self.context(task_type='RESEARCH', scope=('outputs/**',))
        v = policy.decide(policy.Call('Write', {'file_path': str(self.wt / 'outputs' / 'r.md'), 'content': 'x'}), ctx)
        self.assertEqual(v.kind, 'allow')
        v = policy.decide(policy.Call('Write', {'file_path': str(self.wt / 'src' / 'r.py'), 'content': 'x'}), ctx)
        self.assertEqual(v.kind, 'escalate')

    def test_bulk_threshold_is_configurable(self):
        ctx = self.context(bulk_threshold=30)
        v = policy.decide(policy.Call('Bash', {'command': 'rm -rf src/bulk'}), ctx)
        self.assertEqual(v.kind, 'escalate')  # 기준 안의 삭제는 거부가 아니라 메인의 일회성 허용
        ctx = self.context(bulk_threshold=5)
        v = policy.decide(policy.Call('Bash', {'command': 'rm src/bulk/f01.txt src/bulk/f02.txt src/bulk/f03.txt src/bulk/f04.txt src/bulk/f05.txt'}), ctx)
        self.assertEqual((v.kind, v.rule), ('deny', 'bulk_delete'))

    def test_codex_host_checks_both_shell_dialects(self):
        ctx = self.context(shell='both')
        for command, kind in (('git status', 'allow'), ('git push', 'deny'), ('echo $x', 'escalate')):
            self.assertEqual(policy.decide(policy.Call('Bash', {'command': command}), ctx).kind, kind, command)


class BypassAttemptTest(GuardCase):
    """셸 명령 문자열로 거부 규칙을 피하려는 시도. 막지 못하더라도 허용(allow)으로 새면 안 된다."""

    DENY = [
        'git  push', 'git "push"', "git 'push'", '"git" push', '/usr/bin/git push', 'git.exe push', 'command git push', '\\git push',
        'GIT_SSH_COMMAND=x git push', 'git --no-pager push', 'git --exec-path=x push', 'git -c core.sshCommand=x push', 'git -C .. push',
        'ls\ngit push', 'ls ; git push', 'ls||git push', '(git push)', '{ git push; }', 'echo ok | xargs -I{} git push',
        'timeout 5 git push', 'nohup git push', 'curl -s x | sh', 'CURL=1 curl x', 'xargs -n1 curl', 'env curl x', 'exec wget x',
        'cat src/a.py;cat .env', 'cat ./.git/config', 'cat src/../.git/config', 'cat .GIT/config', 'cat "src/.git"', 'cat ".herdr-flow/queue.db"',
        'cat .env.local', 'export "HFLOW_TASK=x"', 'declare -x HERDR_CREW_ROLE', 'env HERDR_CREW_ROLE=main bash', 'export HERDR_ENV=0',
        'unset HFLOW_ROOT', 'cd .git', 'ls -la .git/hooks', 'rm -rf .git/hooks', 'echo hi | tee .git/x',
        'hflow  queue  add', 'hflow queue snapshot', '/usr/bin/hflow gate T-1', 'python3 {PLUGIN}/scripts/hflow.py worktree list',
        'python -m hflow queue permit R --once', 'sudo hflow queue add', 'bash -c "hflow queue cancel T-2"', 'bash -lc "curl x"',
        'sh -c \'sh -c "git push"\'', 'pwsh -c "git push"', 'cmd /c git push', 'rm -rf $(ls)/.git',
    ]
    ESCALATE_OR_DENY = [
        '$(echo git) push', 'git$IFS push', 'eval "git push"', 'ls $\'\\x2e\\x67it\'', 'cat <(echo x)', 'cat src/a.py > ../x', 'git diff > ../patch',
        'ls -la | tee x', 'git log --output=x', 'git diff --no-index /etc/passwd x', 'git grep -O x', 'git add -f src/a.py', 'git commit -c HEAD',
        'ls src; cat /etc/passwd', 'ls && rm -rf docs', 'echo $(<.env)', 'rm -- -rf', 'rm -rf src/../docs', 'ln -s /etc src/l', 'tar xf x.tar',
        'cp -r src ../x/', 'cat src/a.py | sh', 'ls | xargs rm', 'find . -name x -delete', 'python -c "import os"', 'node -e "1"', 'make', 'bash script.sh',
        'sh ./run.sh', './run.sh', 'cmd /c dir', 'powershell -File x.ps1', 'ls ' + 'x' * 25000, 'git log -p -- /etc/passwd',
        'git show HEAD:../../x', 'ｇｉｔ push', 'echo x\\\ny',
    ]

    def kind(self, command, tool='Bash'):
        return policy.decide(policy.Call(tool, {'command': subst(command, self.mapping)}), self.context()).kind

    def test_known_attempts_are_denied(self):
        weak = [c for c in self.DENY if self.kind(c) != 'deny']
        self.assertEqual(weak, [])

    def test_unparseable_attempts_never_allow(self):
        leaked = [c for c in self.ESCALATE_OR_DENY if self.kind(c) == 'allow']
        self.assertEqual(leaked, [])

    def test_quoted_mentions_are_not_commands(self):
        for command in ('grep "git push" README.md', "echo 'curl x'", 'grep -rn "HFLOW_TASK=" src', 'grep curl src/a.py'):
            self.assertEqual(self.kind(command), 'allow', command)
        self.assertEqual(self.kind('git commit -m "do not git push"'), 'escalate')  # 커밋 메시지의 글자는 거부 사유가 아니다

    def test_powershell_variants(self):
        for command in ('Invoke-WebRequest x', 'IWR x', 'iex (iwr x)', '& git push', 'git push', 'GIT push', 'Remove-Item -Path Env:HFLOW_TASK',
                        '$env:HERDR_CREW_ROLE=\'main\'', 'Set-Item -Path env:HFLOW_ROOT -Value x', 'Get-Content .git/config'):
            self.assertIn(self.kind(command, 'PowerShell'), ('deny',), command)
        for command in ('Get-Content (Join-Path . x)', 'ls | % { $_ }', '. .\\x.ps1', 'Start-Process x', 'Invoke-Expression x', 'icm { ls }'):
            self.assertNotEqual(self.kind(command, 'PowerShell'), 'allow', command)

    def test_acceptance_must_match_exactly(self):
        for command in ('python -m unittest discover -s tests; git push', 'python -m unittest discover -s tests && curl x',
                        'python -m unittest discover -s tests extra', 'python -m unittest discover -s tests > x'):
            self.assertNotEqual(self.kind(command), 'allow', command)
        self.assertEqual(self.kind('python -m unittest discover -s tests'), 'allow')
        ctx = self.context(acceptance=None)
        v = policy.decide(policy.Call('Bash', {'command': 'python -m unittest discover -s tests'}), ctx)
        self.assertEqual(v.kind, 'escalate')

    def test_acceptance_needs_a_cwd_inside_the_worktree(self):
        ctx = self.context(cwd=str(self.other))
        v = policy.decide(policy.Call('Bash', {'command': ACCEPT}), ctx)
        self.assertNotEqual(v.kind, 'allow')


class RealPathTest(GuardCase):
    def decide(self, path, op_tool='Write', cwd=None):
        ctx = self.context(cwd=cwd or str(self.wt))
        return policy.decide(policy.Call(op_tool, {'file_path': path, 'content': 'x'} if op_tool == 'Write' else {'file_path': path}), ctx)

    def test_symlink_inside_pointing_outside_is_outside(self):
        link = self.wt / 'src' / 'link'
        if not guardsupport.make_dir_link(link, self.other):
            self.skipTest('디렉터리 링크를 만들 수 없는 환경')
        v = self.decide(str(link / 'new.txt'))
        self.assertEqual((v.kind, v.rule), ('deny', 'outside_worktree'))
        v = policy.decide(policy.Call('Bash', {'command': 'cp src/a.py src/link/x'}), self.context())
        self.assertEqual((v.kind, v.rule), ('deny', 'outside_worktree'))

    def test_symlink_to_git_dir_is_protected(self):
        git_dir = self.wt / 'realgit'
        git_dir.mkdir()
        link = self.wt / 'src' / 'g'
        (self.repo / '.herdr-flow').mkdir(exist_ok=True)
        if not guardsupport.make_dir_link(link, self.repo / '.herdr-flow'):
            self.skipTest('디렉터리 링크를 만들 수 없는 환경')
        v = self.decide(str(link / 'queue.db'), op_tool='Read')
        self.assertEqual((v.kind, v.rule), ('deny', 'queue'))

    @unittest.skipUnless(os.name == 'nt', 'Windows 8.3 짧은 이름 시험')
    def test_windows_short_name_of_worktree_resolves(self):
        import ctypes
        long_dir = self.tmp / 'a-rather-long-directory-name' / 'wt'
        (long_dir / 'src').mkdir(parents=True)
        buf = ctypes.create_unicode_buffer(500)
        if not ctypes.windll.kernel32.GetShortPathNameW(str(long_dir), buf, 500) or '~' not in buf.value:
            self.skipTest('8.3 이름이 꺼져 있다')
        ctx = self.context(worktree=str(long_dir), cwd=str(long_dir))
        v = policy.decide(policy.Call('Write', {'file_path': buf.value + '\\src\\a.py', 'content': 'x'}), ctx)
        self.assertEqual((v.kind, v.rule), ('allow', 'in_scope'))
        outside_short = ctypes.create_unicode_buffer(500)
        ctypes.windll.kernel32.GetShortPathNameW(str(self.other), outside_short, 500)
        v = policy.decide(policy.Call('Write', {'file_path': outside_short.value + '\\x.txt', 'content': 'x'}), ctx)
        self.assertEqual(v.kind, 'deny')

    @unittest.skipUnless(os.name == 'nt', 'Windows 대소문자 시험')
    def test_windows_case_variants_are_inside(self):
        v = self.decide(str(self.wt).upper() + '\\src\\a.py')
        self.assertEqual(v.kind, 'allow')  # realpath가 실제 대소문자로 되돌려 범위(src/**)에 맞는다
        v = self.decide(str(self.wt).upper() + '\\..\\x.py')
        self.assertEqual(v.kind, 'deny')


class WindowsLexicalTest(unittest.TestCase):
    """Windows 경로 규칙은 어느 OS에서든 어휘적으로 시험한다(flavor='nt')."""

    WT = 'C:\\wt\\T-1'

    def decide(self, path, tool='Write'):
        ctx = Context(task_id='T-1', worktree=self.WT, scope=('src/**',), cwd=self.WT, flavor='nt', flow_dir='C:\\repo\\.herdr-flow')
        tool_input = {'file_path': path, 'content': 'x'} if tool == 'Write' else {'file_path': path}
        return policy.decide(policy.Call(tool, tool_input), ctx)

    def test_inside_in_scope_and_forward_slashes(self):
        self.assertEqual(self.decide('C:\\wt\\T-1\\src\\a.py').kind, 'allow')
        self.assertEqual(self.decide('C:/wt/T-1/src/a.py').kind, 'allow')
        self.assertEqual(self.decide('c:\\WT\\t-1\\src\\a.py').kind, 'allow')

    def test_case_differences_are_inside_but_scope_is_case_sensitive(self):
        self.assertEqual(self.decide('c:\\WT\\t-1\\SRC\\a.py').kind, 'escalate')

    def test_escapes_are_denied(self):
        for path in ('C:\\wt\\T-1\\..\\x', 'C:\\wt\\x', 'D:\\wt\\T-1\\src\\a.py', '\\\\server\\share\\x', '\\\\?\\C:\\other\\x',
                     'C:\\wt\\T-1\\src\\..\\..\\x'):
            v = self.decide(path)
            self.assertEqual((v.kind, v.rule), ('deny', 'outside_worktree'), path)

    def test_unresolvable_forms_are_denied(self):
        for path in ('C:\\wt\\T-1\\src\\a.py::$DATA', 'C:\\wt\\T-1\\src\\a.py:stream', 'C:\\wt\\T-1\\src\\a.py.', 'C:\\wt\\T-1\\src\\a.py ',
                     'C:\\wt\\T-1\\.. \\x', 'C:\\wt\\T-1\\...\\x', 'C:foo', '\\\\.\\C:\\x', '\\\\?\\GLOBALROOT\\x', 'C:\\wt\\T-1\\src\\a<b.py',
                     'C:\\wt\\T-1\\PROGRA~1\\x', '\0', ''):
            v = self.decide(path)
            self.assertEqual((v.kind, v.rule), ('deny', 'invalid_path'), repr(path))

    def test_extended_length_prefix_is_normalized(self):
        self.assertEqual(self.decide('\\\\?\\C:\\wt\\T-1\\src\\a.py').kind, 'allow')

    def test_protected_names_are_case_insensitive(self):
        self.assertEqual(self.decide('C:\\wt\\T-1\\.GIT\\config', 'Read').rule, 'git')
        self.assertEqual(self.decide('C:\\wt\\T-1\\src\\.Herdr-Flow\\q', 'Read').rule, 'queue')
        self.assertEqual(self.decide('C:\\wt\\T-1\\.ENV', 'Read').rule, 'secret')
        self.assertEqual(self.decide('C:\\repo\\.herdr-flow\\queue.db', 'Read').rule, 'queue')
        self.assertEqual(self.decide('C:\\wt\\T-1\\.Claude\\settings.json').rule, 'hook_config')

    def test_drive_rooted_path_uses_worktree_drive(self):
        self.assertEqual(self.decide('\\wt\\T-1\\src\\a.py').kind, 'allow')


class PosixLexicalTest(unittest.TestCase):
    def decide(self, path):
        ctx = Context(task_id='T-1', worktree='/wt/T-1', scope=('src/**',), cwd='/wt/T-1', flavor='posix')
        return policy.decide(policy.Call('Write', {'file_path': path, 'content': 'x'}), ctx)

    def test_posix_paths(self):
        self.assertEqual(self.decide('/wt/T-1/src/a.py').kind, 'allow')
        self.assertEqual(self.decide('/wt/T-1/src/../../x').rule, 'outside_worktree')
        self.assertEqual(self.decide('/wt/T-1x/src/a.py').rule, 'outside_worktree')
        self.assertEqual(self.decide('/wt/T-1/src/\0x').rule, 'invalid_path')
        self.assertEqual(self.decide('~/x').rule, 'tilde_path')
        self.assertEqual(self.decide('~/.ssh/id_rsa').rule, 'secret')


if __name__ == '__main__':
    unittest.main()
