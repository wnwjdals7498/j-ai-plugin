"""독립 검토(hf-r1)에서 재현한 L1 훅 우회 입력을 고정한다. 셸 자동 허용은 좁은 목록만이고 나머지는 올리거나 거부한다."""
import os
from pathlib import Path
import sys
import unittest

import guardsupport
from guardsupport import GuardCase, subst
from hflow import policy

SCRIPT = (Path(guardsupport.support.PLUGIN) / 'scripts' / 'hflow.py').as_posix()


class BypassCase(GuardCase):
    def setUp(self):
        super().setUp()
        (self.repo / '.herdr-flow').mkdir()
        (self.repo / '.herdr-flow' / 'queue.db').write_text('x', encoding='utf-8')
        (self.repo / '.env').write_text('A=1\n', encoding='utf-8')

    def verdict(self, command, tool='Bash', **ctx):
        return policy.decide(policy.Call(tool, {'command': subst(command, self.mapping)}), self.context(**ctx))

    def tool(self, name, **tool_input):
        return policy.decide(policy.Call(name, subst(tool_input, self.mapping)), self.context())

    def assertNotAllowed(self, commands, tool='Bash', **ctx):
        leaked = [c for c in commands if self.verdict(c, tool, **ctx).kind == 'allow']
        self.assertEqual(leaked, [])

    def assertDenied(self, commands, tool='Bash'):
        weak = [(c, self.verdict(c, tool).kind) for c in commands if self.verdict(c, tool).kind != 'deny']
        self.assertEqual(weak, [])

    def assertAllowed(self, commands, tool='Bash', **ctx):
        blocked = [(c, v.kind, v.rule) for c, v in ((c, self.verdict(c, tool, **ctx)) for c in commands) if v.kind != 'allow']
        self.assertEqual(blocked, [])


class BasenameSpoofTest(BypassCase):
    """C1: 파일 이름만 같은 실행 파일."""

    def test_path_qualified_commands_are_not_auto_allowed(self):
        self.assertNotAllowed(['./.hflow/cat', './.hflow/ls -la', 'src/echo hi', './.hflow/git status', '/tmp/cat src/a.py',
                               'cat.cmd src/a.py', './cat src/a.py', '"./cat" src/a.py'])
        self.assertNotAllowed(['.\\.hflow\\ls.cmd', './ls', 'ls.cmd'], tool='PowerShell')

    def test_only_the_plugin_hflow_is_auto_allowed(self):
        self.assertNotAllowed([
            './.hflow/hflow queue show T-001', 'python .hflow/hflow.py queue show T-001', 'python .hflow/hflow queue finish T-001',
            'python -m hflow queue show T-001', 'hflow queue show T-001', 'python -c x %s queue show T-001' % SCRIPT,
            './.hflow/python "%s" queue show T-001' % SCRIPT])

    def test_plugin_hflow_by_real_path_is_allowed(self):
        self.assertAllowed([
            'python "%s" queue show T-001' % SCRIPT, 'python %s queue finish T-001 --summary "완료 (1)" --outputs src/a.py' % SCRIPT,
            'py -3 "%s" queue fail T-001 --code TOOL_ERROR --summary x' % SCRIPT, '"%s" "%s" queue show T-001' % (
                Path(sys.executable).as_posix(), SCRIPT), 'python "%s" --help' % SCRIPT])
        self.assertAllowed(['python "%s" queue show T-001' % SCRIPT], tool='PowerShell')
        self.assertNotAllowed(['python "%s" queue permit R --once' % SCRIPT, 'python "%s" gate T-001' % SCRIPT])


class OptionBypassTest(BypassCase):
    """C2, M2, M8: 옵션 축약·붙여 쓴 값."""

    def test_git_grep_pager_and_abbreviations(self):
        self.assertNotAllowed([
            'git grep -Osh x', 'git grep -O./.hflow/cat x', 'git grep --open-files-in-pag=./.hflow/cat x', 'git grep x',
            'git diff --outpu=../../evil.txt HEAD', 'git log --outp=README.md', 'git diff --ext-diff', 'git status --git-dir=x'])

    def test_reader_output_options(self):
        self.assertNotAllowed([
            'sort -oREADME.md src/a.py', 'sort -uo README.md src/a.py', 'sort --outp=README.md src/a.py',
            'sort -S 1 --compress-prog=./.hflow/cat src/a.py', 'tree -oREADME.md', 'grep -f src/a.py src/a.py',
            'grep -R x src', 'tail -f src/a.py'])

    def test_commit_is_not_auto_allowed(self):
        self.assertNotAllowed(['git commit --no-verify -am x', 'git commit -nm x', 'git commit -m x', 'git add -A'])


class CwdTest(BypassCase):
    """C3: cd를 따라가지 않는 판정."""

    def test_commands_after_cd_are_not_auto_allowed(self):
        self.assertNotAllowed([
            'cd {REPO_FWD} && rm README.md', 'cd {REPO_FWD} && rm src/a.py', 'cd {REPO_FWD} && git commit -am x',
            'cd {REPO_FWD} && git add -A && git commit -m x', 'cd docs && touch src/zz', 'cd {REPO_FWD}; touch src/new.py',
            'cd {REPO_FWD} && cat README.md', 'cd src', 'pushd {REPO_FWD}'])
        self.assertNotAllowed(['cd .claude && cp {WT_FWD}/src/a.py settings.local.json'], scope=('**',))

    def test_file_changing_shell_commands_go_to_main(self):
        self.assertNotAllowed(['rm src/a.py', 'mv src/a.py src/b.py', 'cp src/a.py src/b.py', 'mkdir -p src/new', 'touch src/n.py',
                               'git rm src/a.py', 'git mv src/a.py src/b.py', 'find src -name "*.py"', 'sort src/a.py'])


class SecretSearchTest(BypassCase):
    """M1: 글롭·재귀 검색으로 비밀·큐 읽기."""

    def test_globs_and_recursive_search_of_the_original_repo(self):
        self.assertNotAllowed([
            'cat {REPO_FWD}/.en*', 'cat {REPO_FWD}/.herdr-f*/queue.db', 'cat ../../repo/.e?v', 'grep -r dummy {REPO_FWD}',
            'grep -rh . {REPO_FWD}', 'rg --hidden . .', 'cat src/*.py', 'git diff {REPO_FWD} src',
            'ls {REPO_FWD} | grep -r x {REPO_FWD}'])
        self.assertNotAllowed(["Get-Content '{REPO}\\*'", 'Get-ChildItem -Recurse {REPO} | Select-String -Pattern x',
                               'Get-Content src/a.py,{REPO}\\.env'], tool='PowerShell')

    def test_grep_tool_over_the_original_repo(self):
        self.assertNotEqual(self.tool('Grep', pattern='.', path='{REPO}', glob='.env', output_mode='content').kind, 'allow')
        self.assertNotEqual(self.tool('Grep', pattern='.', path='{REPO}').kind, 'allow')
        self.assertNotEqual(self.tool('Grep', pattern='.', glob='.env').kind, 'allow')
        self.assertNotEqual(self.tool('Glob', pattern='{..,x}/*').kind, 'allow')
        self.assertEqual(self.tool('Grep', pattern='TODO', path='{REPO}/README.md').kind, 'allow')
        self.assertEqual(self.tool('Grep', pattern='TODO').kind, 'allow')
        self.assertEqual(self.tool('Glob', pattern='src/**/*.py').kind, 'allow')

    def test_secret_file_inside_the_worktree_blocks_recursive_search(self):
        (self.wt / 'src' / '.env').write_text('A=1\n', encoding='utf-8')
        self.assertNotEqual(self.tool('Grep', pattern='.').kind, 'allow')
        self.assertNotAllowed(['grep -r x .', 'grep -rn x src', 'grep -r x'])
        self.assertEqual(self.tool('Grep', pattern='x', path='docs').kind, 'allow')
        self.assertAllowed(['grep -r x docs'])


class PowerShellUnicodeTest(BypassCase):
    """C4: PowerShell이 따옴표·대시·공백으로 보는 유니코드 문자."""

    def test_smart_quotes_do_not_hide_commands(self):
        self.assertDenied([
            'Write-Output \'a\u2019; git push origin master; Write-Output \u2019b\'',
            'Write-Output "a\u201d; git push origin master; Write-Output \u201cb"',
            "echo 'a\u2019; git push; echo \u2019b'", 'git\u00a0push'], tool='PowerShell')
        self.assertNotAllowed(["echo 'a\u2019; Remove-Item -Recurse -Force D:\\outside\\data; echo \u2019b'",
                               'echo \u201ex', 'Get-Content \u2013Path src/a.py', "echo --% ' | git push #'"], tool='PowerShell')


class AcceptanceExactTest(BypassCase):
    """경미 1: 공백 정리 뒤 비교."""

    def test_newline_does_not_collapse_into_the_registered_command(self):
        acc = 'python -m pytest ./.hflow/x.sh'
        self.assertNotAllowed(['python -m pytest\n./.hflow/x.sh', 'python -m pytest  ./.hflow/x.sh'], acceptance=acc)
        self.assertAllowed([acc, '  ' + acc + '\n'], acceptance=acc)

    def test_permit_target_keeps_the_exact_command(self):
        one = self.verdict('pytest a b').needs
        two = self.verdict('pytest a\nb').needs
        self.assertNotEqual(one, two)
        self.assertEqual(two[0][1], 'pytest a\nb')   # 원문 그대로 올린다(자르거나 해시로 줄이지 않는다)
        self.assertNotEqual(self.verdict('pytest  a b').needs, one)


class BulkSplitTest(BypassCase):
    """경미 2: 대량 삭제를 여러 토막으로 나눔."""

    def test_deletes_are_summed_over_the_whole_call(self):
        command = ' && '.join('rm src/bulk/f%02d.txt' % i for i in range(21))
        v = self.verdict(command)
        self.assertEqual((v.kind, v.rule), ('deny', 'bulk_delete'))


class FalseDenyTest(BypassCase):
    """M9: 평범한 명령이 NEEDS_HUMAN이 되던 것."""

    def test_ordinary_commands_are_not_denied(self):
        for command, tool in (('git show HEAD:src/a.py', 'Bash'), ('git diff master:src/a.py src/a.py', 'Bash'),
                              ('grep -r .git src', 'Bash'), ('sls foo src/a.py', 'PowerShell'),
                              ('Select-String -Pattern .git -Path src/a.py', 'PowerShell')):
            self.assertNotEqual(self.verdict(command, tool).kind, 'deny', command)
        self.assertDenied(['git show HEAD:.env', 'grep -r x .git', 'cat .git/config'])


class EverydayReadTest(BypassCase):
    """좁힌 뒤에도 서브가 늘 쓰는 읽기 명령은 바로 허용된다."""

    def test_small_read_only_commands(self):
        self.assertAllowed([
            'ls', 'ls -la src', 'cat src/a.py', 'cat src/a.py | head -20', 'head -n 5 src/a.py', 'tail -5 src/a.py', 'wc -l src/a.py',
            'grep -rn "TODO|FIXME" src', 'grep -n -A 3 -e foo src/a.py', 'grep -r --include="*.py" x src', 'pwd', 'echo hello',
            'git status', 'git status --porcelain', 'git diff', 'git diff --stat HEAD~1 -- src/a.py', 'git log --oneline -n 5',
            'git show --stat HEAD', 'git ls-files src', 'git --no-pager diff', 'git branch --show-current',
            'ls src; pwd', 'cat {REPO_FWD}/README.md'])
        self.assertAllowed([
            'Get-Content src/a.py', 'Get-Content -Path src/a.py -TotalCount 5', 'Get-ChildItem -Recurse src',
            'Select-String -Pattern TODO -Path src/a.py', 'Write-Output hello', 'Get-ChildItem src | Select-Object -First 3',
            'Get-Content src/a.py | Select-String TODO', 'git status'], tool='PowerShell')

    def test_outside_and_secret_reads_are_not_auto_allowed(self):
        self.assertNotAllowed(['cat {OTHER_FWD}/x.txt', 'ls {OTHER_FWD}', 'cat < src/a.py', 'ls > x'])


if __name__ == '__main__':
    unittest.main()
