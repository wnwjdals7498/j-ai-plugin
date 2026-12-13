"""컨텍스트 사용률 측정(설계서 5.1): 실측값 읽기, 모델 한도, 단계 판정. 가짜 토큰 값만 쓴다."""
import json
from pathlib import Path
import shutil
import tempfile
import unittest

import support  # noqa: F401
from hflow import context, params


def assistant(inp=0, create=0, read=0, out=0, **extra):
    line = {'type': 'assistant', 'parent_tool_use_id': None,
            'message': {'role': 'assistant', 'usage': {'input_tokens': inp, 'cache_creation_input_tokens': create,
                                                        'cache_read_input_tokens': read, 'output_tokens': out}}}
    line.update(extra)
    return json.dumps(line)


class StreamLineTest(unittest.TestCase):
    def test_context_is_input_plus_both_cache_counts_of_one_turn(self):
        reading = context.from_stream_line(assistant(inp=2, create=1000, read=9000, out=77))
        self.assertEqual((reading.tokens, reading.output), (10002, 77))

    def test_other_lines_are_not_readings(self):
        for line in ('', 'not json', '[]', json.dumps({'type': 'system'}), json.dumps({'type': 'result', 'usage': {'input_tokens': 5}}),
                     json.dumps({'type': 'assistant', 'message': {'role': 'assistant'}}),
                     json.dumps({'type': 'assistant', 'message': {'usage': 'x'}})):
            self.assertIsNone(context.from_stream_line(line), line)

    def test_subagent_turns_are_a_different_context(self):
        self.assertIsNone(context.from_stream_line(assistant(inp=1, read=5000, parent_tool_use_id='toolu_x')))

    def test_garbage_numbers_are_ignored(self):
        line = json.dumps({'type': 'assistant', 'message': {'usage': {'input_tokens': 'many', 'cache_read_input_tokens': True,
                                                                       'cache_creation_input_tokens': -5, 'output_tokens': None}}})
        self.assertIsNone(context.from_stream_line(line))


class TranscriptTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix='hflow-c-'))
        self.addCleanup(shutil.rmtree, str(self.tmp), True)
        self.path = self.tmp / 't.jsonl'

    def write(self, *lines):
        self.path.write_text('\n'.join(lines) + '\n', encoding='utf-8')

    def test_last_main_thread_turn_wins(self):
        self.write(assistant(read=1000), json.dumps({'type': 'user'}), assistant(read=4000, out=3),
                   assistant(read=99999, isSidechain=True), '{"type": "assistant", "message": {"usage": {"input_tokens": 1}}')
        reading = context.from_transcript(self.path)
        self.assertEqual((reading.tokens, reading.output), (4000, 3))

    def test_missing_empty_or_unreadable_file_is_none(self):
        self.assertIsNone(context.from_transcript(self.tmp / 'nope.jsonl'))
        self.write('')
        self.assertIsNone(context.from_transcript(self.path))
        self.assertIsNone(context.from_transcript(self.tmp))

    def test_zero_usage_synthetic_messages_are_skipped(self):
        self.write(assistant(read=1234), assistant())
        self.assertEqual(context.from_transcript(self.path).tokens, 1234)

    def test_only_the_tail_of_a_big_file_is_read(self):
        filler = json.dumps({'type': 'user', 'message': {'content': 'x' * 5000}})
        self.write(assistant(read=1), *([filler] * 200), assistant(read=7777))
        self.assertEqual(context.from_transcript(self.path, tail_bytes=20000).tokens, 7777)

    def test_a_cut_first_line_does_not_break_parsing(self):
        self.write(assistant(read=10), assistant(read=20))
        size = self.path.stat().st_size
        self.assertEqual(context.from_transcript(self.path, tail_bytes=size - 5).tokens, 20)


class LimitTest(unittest.TestCase):
    def test_default_and_per_model_limit(self):
        p = params.load(None, {})
        self.assertEqual(context.limit_for('claude-sonnet-x', p), 200000)
        p = params.load(None, {'HFLOW_CONTEXT_LIMIT': '100000', 'HFLOW_CONTEXT_LIMITS': json.dumps({'[1m]': 1000000, 'haiku': 50000})})
        self.assertEqual(context.limit_for('claude-sonnet-x[1m]', p), 1000000)
        self.assertEqual(context.limit_for('my-haiku-1', p), 50000)
        self.assertEqual(context.limit_for('claude-opus-x', p), 100000)
        self.assertEqual(context.limit_for(None, p), 100000)

    def test_bad_limit_settings_are_rejected(self):
        for value in ('[]', '{"a": 0}', '{"a": "x"}', 'nojson', '{"": 5}', '{"a": true}'):
            with self.assertRaises(params.ParamsError, msg=value):
                params.load(None, {'HFLOW_CONTEXT_LIMITS': value})
        with self.assertRaises(params.ParamsError):
            params.load(None, {'HFLOW_CONTEXT_LIMIT': '0'})

    def test_percent_rounds_to_one_decimal_and_can_pass_100(self):
        self.assertEqual(context.percent(120000, 200000), 60.0)
        self.assertEqual(context.percent(1, 3), 33.3)
        self.assertEqual(context.percent(210000, 200000), 105.0)


class StageTest(unittest.TestCase):
    def setUp(self):
        self.p = params.load(None, {})

    def test_stage_by_percent(self):
        for pct, stage in ((0, None), (59.9, None), (60, 'soft'), (79.9, 'soft'), (80, 'hard'), (89.9, 'hard'), (90, 'kill'), (130, 'kill')):
            self.assertEqual(context.sub_stage(pct, self.p), stage, pct)

    def test_main_has_one_limit(self):
        self.assertIsNone(context.main_stage(59, self.p))
        self.assertEqual(context.main_stage(60, self.p), 'soft')

    def test_thresholds_come_from_the_settings(self):
        p = params.load(None, {'HFLOW_SUB_SOFT_LIMIT': '30', 'HFLOW_SUB_HARD_LIMIT': '40', 'HFLOW_SUB_KILL_LIMIT': '50'})
        self.assertEqual(context.sub_stage(45, p), 'hard')


if __name__ == '__main__':
    unittest.main()
