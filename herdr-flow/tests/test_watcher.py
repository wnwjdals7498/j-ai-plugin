import io
import os
from pathlib import Path
import tempfile
import unittest
from contextlib import redirect_stdout
from unittest.mock import patch

import support  # noqa: F401
from hflow import cli, herdr_backend, watcher


class FakeHerdr:
    """화면 목록을 읽을 때마다 하나씩 돌려주는 가짜 herdr. 화면이 떨어지면 pane read가 실패한다."""

    def __init__(self, screens, pane='p1', keep_listed=False):
        self.screens, self.pane, self.keep_listed, self.reads = list(screens), pane, keep_listed, 0

    def run_text(self, args):
        if args[:2] == ['pane', 'read']:
            self.reads += 1
            if self.screens:
                return 0, self.screens.pop(0)
            return 1, 'not found'
        if args[:2] == ['pane', 'list']:
            return 0, '{"result":{"panes":[{"pane_id":"%s"}]}}' % self.pane if self.keep_listed else '{"result":{"panes":[]}}'
        return 0, ''


class WatcherTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.run_dir = Path(self.tmp.name)

    def watch(self, screens, task='t', **kw):
        herdr = FakeHerdr(screens, **kw)
        return watcher.watch(task, 'p1', self.run_dir, herdr, interval=0, grace=0, sleep=lambda s: None), herdr

    def test_marker_requires_standalone_line(self):
        # (a) 지시문 줄·접두 텍스트·접미 텍스트·비슷한 task-id만 있는 화면은 DONE·QUESTION이 아니다
        prompt_only = (
            '> ...brief.md 파일을 읽고 그대로 수행해. 끝나면 보고서를 쓰고 CREW-DONE t 를 출력해.\n'
            '지시문 CREW-DONE t\n'
            'CREW-DONE t extra\n'
            'CREW-DONE t2\n'
            '> 끝나면 CREW-QUESTION t 를 출력해.\n'
            '지시문 CREW-QUESTION t\n'
        )
        (kind, _), herdr = self.watch([prompt_only])
        self.assertEqual(kind, 'GONE')
        self.assertGreaterEqual(herdr.reads, 2)
        # (b) TUI 글머리(●, ⏺, •) 뒤 단독 마커는 DONE
        for bullet in ('●', '⏺', '•'):
            (kind, _), _ = self.watch([prompt_only + f'{bullet} CREW-DONE t\n'])
            self.assertEqual(kind, 'DONE', bullet)
        # (c) 단독 줄 마커(뒤 공백 허용)는 DONE·QUESTION
        self.assertEqual(self.watch([prompt_only + 'CREW-DONE t  \n'])[0][0], 'DONE')
        self.assertEqual(self.watch([prompt_only + '● CREW-QUESTION t\n'])[0][0], 'QUESTION')
        # 윈도 줄바꿈(\r\n)도 단독 줄이다
        self.assertEqual(self.watch([prompt_only + 'CREW-DONE t\r\n'])[0][0], 'DONE')

    def test_task_id_is_literal(self):
        (kind, _), _ = self.watch(['CREW-DONE t.1\n'], task='t.1')
        self.assertEqual(kind, 'DONE')
        (kind, _), _ = self.watch(['CREW-DONE tx1\n'], task='t.1')
        self.assertEqual(kind, 'GONE')

    def test_report_and_question_files(self):
        (self.run_dir / 't.report.md').write_text('x', encoding='utf-8')
        (kind, _), herdr = self.watch(['아무 화면'])
        self.assertEqual((kind, herdr.reads), ('DONE', 0))
        (self.run_dir / 't.report.md').unlink()
        (self.run_dir / 't.question.md').write_text('x', encoding='utf-8')
        (kind, _), herdr = self.watch(['아무 화면'])
        self.assertEqual((kind, herdr.reads), ('QUESTION', 0))

    def test_done_marker_ignored_when_report_exists_still_done(self):
        # 보고서가 먼저 생기면 화면을 읽기 전에 DONE이다. 화면 마커만 있고 보고서가 없어도 DONE이다.
        (kind, _), _ = self.watch(['CREW-DONE t\n'])
        self.assertEqual(kind, 'DONE')

    def test_limit_prints_tail(self):
        screen = '\n'.join(f'line{i}' for i in range(30)) + '\nYou hit your limit. Resets at 5pm\n'
        (kind, text), _ = self.watch([screen])
        self.assertEqual(kind, 'LIMIT')
        lines = text.splitlines()
        self.assertEqual(len(lines), 20)
        self.assertIn('hit your limit', lines[-1])
        for phrase in ('usage limit', 'Rate-Limit', 'quota exceeded', 'RESOURCE_EXHAUSTED', 'try again in 5 minutes'):
            self.assertEqual(self.watch([phrase])[0][0], 'LIMIT', phrase)

    def test_prompt_needs_two_consecutive_reads(self):
        dialog = 'Do you want to proceed?\n1. Yes\n2. No\n'
        (kind, text), herdr = self.watch([dialog, dialog])
        self.assertEqual((kind, herdr.reads), ('PROMPT', 2))
        self.assertIn('Do you want to proceed?', text)
        # 한 번 지나간 확인창은 멈춤이 아니다: 중간에 평범한 화면이 끼면 횟수가 0으로 돌아간다
        (kind, _), herdr = self.watch([dialog, '작업 중\n', dialog, '작업 중\n'])
        self.assertEqual(kind, 'GONE')

    def test_prompt_phrases(self):
        for phrase in ('Run this command?', 'Requesting permission for: x', 'Allow this', 'trust this folder', 'Accessing workspace'):
            self.assertEqual(self.watch([phrase, phrase])[0][0], 'PROMPT', phrase)

    def test_gone_only_when_read_fails_and_pane_missing(self):
        # 읽기가 실패해도 pane list에 아직 있으면 사라진 것이 아니다(일시 오류)
        herdr = FakeHerdr([], keep_listed=True)
        calls = []

        def stop_sleep(seconds):
            calls.append(seconds)
            if len(calls) >= 2:
                raise StopIteration

        with self.assertRaises(StopIteration):
            watcher.watch('t', 'p1', self.run_dir, herdr, interval=0, grace=0, sleep=stop_sleep)
        self.assertEqual(self.watch([])[0][0], 'GONE')


class WatchCommandTest(unittest.TestCase):
    def test_cli_prints_kind_first(self):
        with tempfile.TemporaryDirectory() as tmp:
            Path(tmp, 't.question.md').write_text('q', encoding='utf-8')
            with patch.dict(os.environ, {'RUN': tmp}), patch.object(herdr_backend, 'Herdr', lambda: FakeHerdr([])), redirect_stdout(io.StringIO()) as out:
                self.assertEqual(cli.main(['watch', 't', 'p1', 'agent1']), 0)
            self.assertEqual(out.getvalue().splitlines()[0], 'QUESTION')
            Path(tmp, 't.question.md').unlink()

    def test_cli_requires_three_arguments(self):
        with self.assertRaises(SystemExit) as raised, redirect_stdout(io.StringIO()):
            import contextlib
            with contextlib.redirect_stderr(io.StringIO()):
                cli.main(['watch', 't'])
        self.assertEqual(raised.exception.code, 2)


if __name__ == '__main__':
    unittest.main()
