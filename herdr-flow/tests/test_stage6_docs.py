"""6단계 문서와 코드의 정합: 새 설정은 기본값과 함께 문서에 있고, 구현하지 않은 것은 그렇다고 적혀 있다."""
from pathlib import Path
import unittest

import support  # noqa: F401
from hflow import params, prompts

PLUGIN = support.PLUGIN
REFS = PLUGIN / 'skills' / 'herdr-flow-main' / 'references'
ROOT = support.TESTS.parent.parent

NEW_PARAMS = ('CONTEXT_LIMIT', 'CONTEXT_LIMITS', 'CONTEXT_FIRST_READ', 'CONTAINER', 'CONTAINER_STRICT', 'CONTAINER_IMAGE',
              'CONTAINER_NETWORK', 'CONTAINER_CPUS', 'CONTAINER_MEMORY', 'CONTAINER_PIDS')


def read(path):
    return Path(path).read_text(encoding='utf-8')


class Stage6DocsTest(unittest.TestCase):
    def test_every_new_param_is_documented_with_its_default(self):
        doc = read(REFS / 'daemon.md')
        merged = dict(params.DEFAULTS, **params.STRING_DEFAULTS)
        for name in NEW_PARAMS:
            self.assertIn('`%s`' % name, doc, name)
            default = merged[name]
            if isinstance(default, int):
                self.assertRegex(doc, r'\| `%s` \| %d \|' % (name, default), name)
            elif default:
                self.assertRegex(doc, r'\| `%s` \| `?%s`? \|' % (name, default), name)

    def test_container_is_off_by_default_and_the_docs_say_what_was_not_built(self):
        self.assertEqual(params.load(None, {})['CONTAINER'], '')
        security = read(REFS / 'security.md')
        self.assertIn('만들지 않은 것: 서브(·메인) 세션을 컨테이너에서 띄우기', security)
        for reason in ('ANTHROPIC_API_KEY', 'NET_ADMIN', '**구현하지 않았다.**', 'SANDBOX_UNAVAILABLE'):
            self.assertIn(reason, security, reason)
        self.assertIn('컨테이너', read(ROOT / 'README.md'))

    def test_queue_doc_lists_ack_and_context_killed(self):
        queue = read(REFS / 'queue.md')
        self.assertIn('Q ack', queue)
        self.assertIn('컨텍스트 90%', queue)

    def test_decisions_record_stage_6(self):
        decisions = read(support.TESTS.parent / 'docs' / 'decisions.md')
        self.assertIn('## 6단계(컨텍스트 측정·집행, 선택형 컨테이너)', decisions)
        self.assertIn('측정할 수 없는 세션은 집행하지 않고 드러낸다', decisions)

    def test_the_prompts_tell_the_sub_what_the_notice_looks_like(self):
        self.assertIn(prompts.NOTICE_MARK, read(PLUGIN / 'skills' / 'herdr-flow-sub' / 'SKILL.md'))
        self.assertIn(prompts.NOTICE_MARK, prompts.handoff_notice('T-001', 82.0))
        self.assertIn(prompts.NOTICE_MARK, prompts.main_finish_notice(65.0, 60))


if __name__ == '__main__':
    unittest.main()
