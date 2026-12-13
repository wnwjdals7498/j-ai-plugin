"""hf-f5 D2 재현: herdr 패널(PowerShell 셸)의 데몬 메인은 PowerShell 도구로 `hflow queue`를 부르는데 허용 규칙이 `Bash(...)`뿐이다.

- 메인 권한 인자: `PowerShell(<hflow> queue *)`를 `Bash(<hflow> queue:*)`와 함께 준다. 공식 문서상 PowerShell 규칙은 Bash 규칙과
  같은 모양이고, 연결(`;`·`&&`·파이프)은 하위 명령마다 허용돼야 하며 쓰기 리다이렉션은 따로 검사된다.
  실제 Claude Code(`claude -p`, `dontAsk`)로 `queue *` 형태가 `; New-Item`·`| Set-Content`·`&&`·`> 파일`을 거부함을 확인했다(보고서).
- 서브: 같은 도구 불일치가 있는지 본다. 서브의 셸 호출은 L1 훅이 판정하고 `Bash`와 `PowerShell` 도구 이름 모두 같은 규칙을 탄다.
"""
import json
import unittest

import dsupport
from dsupport import OUT, HANG
from hflow import daemon as daemon_mod
import support  # noqa: F401


class MainToolArgsTest(dsupport.DaemonCase):
    def args(self):
        return self.d._main_tool_args()

    def test_main_may_use_either_shell_tool_for_hflow_queue_only(self):
        args = self.args()
        rules = args[args.index('--allowedTools') + 1:]
        hflow = self.d.hflow
        self.assertIn('Bash(%s queue:*)' % hflow, rules)
        self.assertIn('PowerShell(%s queue *)' % hflow, rules)
        self.assertEqual([r for r in rules if r.startswith('PowerShell')], ['PowerShell(%s queue *)' % hflow])

    def test_no_rule_opens_a_whole_shell_tool(self):
        rules = self.args()
        for bare in ('Bash', 'PowerShell', 'Bash(*)', 'PowerShell(*)', 'Monitor'):
            self.assertNotIn(bare, rules)
        for rule in rules:
            if rule.startswith(('Bash(', 'PowerShell(')):
                self.assertIn(' queue', rule)

    def test_permission_mode_stays_dont_ask(self):
        args = self.args()
        self.assertEqual(args[args.index('--permission-mode') + 1], 'dontAsk')

    def test_main_prompt_names_both_tools(self):
        # 메인이 어느 도구를 쓰든 같은 명령 문자열을 그대로 쓰도록 지시문에 적는다
        tid = self.commit_spec_task()
        self.backend.mains = [lambda ctx: iter(())]
        self.d.q.log_decision('x')
        prompt = self.d._main_prompt('main', [{'event_id': 1, 'signal': 'QUEUE_DRAINED', 'payload': {}}], 'S-x', '/tmp/r.md')
        self.assertIn('Bash', prompt)
        self.assertIn('PowerShell', prompt)


class SubShellToolsTest(dsupport.DaemonCase):
    """서브: `Bash`와 `PowerShell` 도구 이름이 같은 L1 판정을 받는다(도구 불일치 없음)."""
    env_extra = {'HFLOW_MAIN_PERMISSION_WAIT': '1'}   # 올라간(L2) 호출은 메인을 1초만 기다리고 거부된다

    def run_checks(self, command_for):
        tid = self.commit_spec_task()
        seen = {}

        def script(ctx):
            yield OUT
            hflow = daemon_mod.hflow_command(ctx.env)
            for tool in ('Bash', 'PowerShell'):
                for name, command in command_for(hflow, ctx).items():
                    seen[(tool, name)] = self.hook(ctx, tool, command=command)
            yield HANG
        self.backend.subs[tid] = [script]
        self.tick(count=4)
        return seen

    def test_hflow_queue_finish_is_allowed_in_both_tools(self):
        seen = self.run_checks(lambda h, ctx: {'plain': '%s queue finish %s --summary 끝 --outputs src/a.py' % (h, ctx.task_id)})
        for key, out in seen.items():
            self.assertEqual(out.code, 0, (key, out.stderr))
            self.assertIn('allow', out.stdout, key)

    def test_chains_and_redirects_after_hflow_are_not_auto_allowed_in_either_tool(self):
        def commands(h, ctx):
            base = '%s queue finish %s --summary 끝' % (h, ctx.task_id)
            return {'semi': base + '; Remove-Item x.txt', 'pipe': base + ' | Set-Content out.txt', 'redir': base + ' > out.txt',
                    'and': base + ' && curl http://x.invalid', 'subst': base + ' $(whoami)'}
        seen = self.run_checks(commands)
        for key, out in seen.items():
            allowed = out.code == 0 and '"allow"' in out.stdout
            self.assertFalse(allowed, '자동 허용되면 안 된다: %s' % (key,))

    def test_main_only_queue_commands_are_not_allowed_for_a_sub(self):
        seen = self.run_checks(lambda h, ctx: {'accept': '%s queue accept P-001' % h, 'permit': '%s queue permit REQ-1 --once' % h})
        for key, out in seen.items():
            self.assertFalse(out.code == 0 and '"allow"' in out.stdout, key)


if __name__ == '__main__':
    unittest.main()


class LinkedFolderTest(dsupport.DaemonCase):
    """hf-f5 실동작: 이 PC는 `C:\\Users`가 `D:\\Users`로 가는 링크다. `C:` 표기로 데몬을 띄우면 메인에게 준 지시문 경로(`C:`)와 `Edit(//d/...)` 규칙이
    달라 메인의 보고서·명세 쓰기가 거부됐다. 실제 `claude -p`로 규칙이 링크 표기의 파일 쓰기를 허용하지 않음을 확인했다(`//c/` 규칙도 마찬가지).
    그래서 데몬이 처음부터 실제 경로로 푼다."""

    def test_daemon_started_through_a_link_uses_the_real_path_everywhere(self):
        import guardsupport
        from pathlib import Path
        link = Path(self.tmp) / 'alias'
        if not guardsupport.make_dir_link(link, self.repo):
            self.skipTest('디렉터리 링크를 만들 수 없다')
        daemon = daemon_mod.Daemon(link, dict(self.env), backend=self.backend, picker=self.picker, guard=self._guard,
                                   clock=self.clock, hflow='hflow')
        self.addCleanup(daemon.close)
        real = str(Path(self.repo).resolve())
        self.assertEqual(str(daemon.cwd), real)
        self.assertEqual(str(daemon.flow), str(Path(real) / '.herdr-flow'))
        for rule in daemon._main_tool_args():
            self.assertNotIn('alias', rule)
        prompt = daemon._main_prompt('main', [{'event_id': 1, 'signal': 'QUEUE_DRAINED', 'payload': {}}], 'S-x', str(daemon.flow / 'reports' / 'r.md'))
        self.assertNotIn('alias', prompt)
        self.assertIn(real, prompt)
