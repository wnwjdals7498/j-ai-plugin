"""2차 검토 결함 재현(L1 훅): L2 원문 전달(C2), 명령 도구(M1), `**` 글롭(M2), grep 붙인 인자, acceptance 거부 검사(C1)."""
import time
import unittest

import guardsupport
from guardsupport import TASK, subst
from hflow import guard, policy


class Base(guardsupport.GuardCase):
    def decide(self, tool, ctx=None, **tool_input):
        return policy.decide(policy.Call(tool, subst(tool_input, self.mapping)), ctx or self.context())


class FullTargetTest(Base):
    MULTI = 'ls src\npython -c "import os; os.system(\'echo hidden\')"'

    def test_multiline_and_long_commands_reach_main_in_full(self):
        for command in (self.MULTI, 'echo ' + 'x' * 400 + '; python -c "print(1)"'):
            v = self.decide('Bash', command=command)
            self.assertEqual(v.kind, 'escalate')
            self.assertEqual(v.needs, (('command', command),), '메인은 실행될 원문 전체를 본다')

    def test_too_long_to_show_is_refused_not_truncated(self):
        v = self.decide('Bash', command='pytest ' + 'x' * policy.TARGET_MAX)
        self.assertEqual((v.kind, v.rule, v.human), ('deny', 'too_long_for_review', False))
        v = self.decide('mcp__x__y', data='z' * (policy.TARGET_MAX + 100))
        self.assertEqual((v.kind, v.rule), ('deny', 'too_long_for_review'))

    def test_permit_without_scope_allows_exactly_that_text_once(self):
        queue = self.open_queue()

        def sleep(_seconds):
            for req in queue.open_permissions():
                self.assertEqual(req['target'], self.MULTI)
                queue.permit(req['req_id'], scope=None, once=True)
        raw = guard.json.dumps({'tool_name': 'Bash', 'tool_input': {'command': self.MULTI}, 'cwd': str(self.wt)})
        out = guard.run('claude', raw, self.env(), opener=lambda cwd=None, env=None: _Keep(queue), sleep=sleep)
        self.assertEqual(out.code, 0, out.stderr)
        self.assertIn('"allow"', out.stdout)


class _Keep:
    """훅이 `close()`를 불러도 시험의 큐는 열려 있게 한다."""

    def __init__(self, queue):
        self._queue = queue

    def __getattr__(self, name):
        return getattr(self._queue, name)

    def close(self):
        pass


class CommandToolTest(Base):
    def test_monitor_goes_through_the_shell_rules(self):
        self.assertEqual(self.decide('Monitor', command='git push origin master').rule, 'push')
        self.assertEqual(self.decide('Monitor', command='cat {REPO}/.env').rule, 'secret')
        self.assertEqual(self.decide('Monitor', ws={'url': 'wss://example.invalid'}).kind, 'deny')
        v = self.decide('Monitor', command='make watch')
        self.assertEqual(v.needs, (('command', 'make watch'),))

    def test_unknown_tool_with_a_command_is_still_screened(self):
        self.assertEqual(self.decide('SomeRunner', command='git push').rule, 'push')
        v = self.decide('SomeRunner', command='make')
        self.assertEqual((v.kind, v.rule), ('escalate', 'unknown_tool'))


class GlobTest(Base):
    def test_recursive_glob_is_not_expanded(self):
        deep = self.wt / 'src'
        for _ in range(16):
            deep = deep / 'd'
        deep.mkdir(parents=True)
        (deep / 'f').write_text('x', encoding='utf-8')
        started = time.monotonic()
        v = self.decide('Bash', command='rm src/' + '**/' * 10 + 'f; git push origin master')
        self.assertLess(time.monotonic() - started, 5)
        self.assertEqual((v.kind, v.rule), ('deny', 'push'))
        one = self.decide('Bash', command='rm src/d/**/**/**/f')
        self.assertEqual((one.kind, one.rule), ('escalate', 'glob_write'), '파일 1개를 여러 번 세지 않는다')

    def test_whole_tree_glob_delete_is_still_bulk(self):
        for command in ('rm -rf src/**', 'rm src/bulk/**/*', 'rm -rf src/**/**'):
            self.assertEqual(self.decide('Bash', command=command).rule, 'bulk_delete', command)

    def test_recursive_glob_with_a_name_pattern_is_still_counted(self):
        for command in ('rm src/**/*.txt', 'rm -f src/**/f*', 'rm src/bulk/**/**/*.txt'):
            self.assertEqual(self.decide('Bash', command=command).rule, 'bulk_delete', command)
        self.assertEqual(self.decide('Bash', command='rm src/**/nothing*').rule, 'glob_write')

    def test_glob_cut_short_is_not_treated_as_the_whole_list(self):
        v = self.decide('Bash', self.context(max_glob=3, bulk_threshold=50), command='rm src/bulk/*.txt')
        self.assertEqual((v.kind, v.rule), ('escalate', 'glob_write'))

    def test_same_file_twice_counts_once(self):
        ctx = self.context(bulk_threshold=3)
        v = self.decide('Bash', ctx, command='rm src/a.py src/a.py; rm src/a.py src/*.py')
        self.assertNotEqual(v.rule, 'bulk_delete')


class GrepArgumentTest(Base):
    def test_attached_pattern_and_file_values(self):
        (self.wt / '.env').write_text('x', encoding='utf-8')
        for command in ('grep -e. .env', 'grep -ie . .env', 'grep --regexp=. .env', 'grep -f.env src/a.py',
                        'grep --file=.env src/a.py', 'grep -e. .git/config'):
            self.assertEqual(self.decide('Bash', command=command).kind, 'deny', command)
        self.assertEqual(self.decide('Bash', command='grep -e print src/a.py').kind, 'allow')
        self.assertEqual(self.decide('Bash', command='grep -rn .git src').kind, 'allow', '패턴의 .git은 접근이 아니다')


class AcceptanceDenyTest(Base):
    def test_acceptance_does_not_bypass_the_deny_list(self):
        for command in ('git push origin HEAD:master || echo x', 'python -c "import os; os.system(\'git push\')"',
                        'curl http://example.invalid', 'cat .env', 'rm -rf ../../other'):
            ctx = self.context(acceptance=command)
            self.assertEqual(self.decide('Bash', ctx, command=command).kind, 'deny', command)

    def test_ordinary_acceptance_is_still_allowed(self):
        for command in ('python -m unittest discover -s tests', 'pytest tests/hub -q && echo ok'):
            ctx = self.context(acceptance=command)
            self.assertEqual(self.decide('Bash', ctx, command=command).rule, 'acceptance', command)


if __name__ == '__main__':
    unittest.main()
