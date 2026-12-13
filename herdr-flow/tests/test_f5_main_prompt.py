"""hf-f5 D5 재현: 메인(haiku)이 NEEDS_HUMAN을 "대신 결정하지 않는다"로 읽어 `queue log`·`queue ack`를 건너뛰고,
못 했다고 거짓으로 보고했다(실제로는 시도하지 않음). 지시문이 ack·log를 판단과 무관한 의무로 못 박고, 시도하지 않은 일을
못 했다고 쓰지 못하게 한다."""
import unittest

import dsupport
import support  # noqa: F401


class MainPromptDutyTest(dsupport.DaemonCase):
    def prompt(self, signal):
        bundle = [{'event_id': 7, 'signal': signal, 'payload': {}}]
        return self.d._main_prompt('main', bundle, 'S-x', '/tmp/report.md')

    def test_every_kind_tells_the_main_to_log_and_ack_whatever_it_decides(self):
        for signal in ('NEEDS_HUMAN', 'FAILED_FATAL', 'QUEUE_DRAINED', 'PROPOSALS_PENDING', 'HUMAN_DECISION_RECEIVED', 'GATE_STUCK'):
            text = self.prompt(signal)
            self.assertIn('queue ack', text, signal)
            self.assertIn('판단을 보류하거나 사람에게 넘기는 이벤트도', text, signal)
            self.assertIn('실제로 시도하지 않은 명령을 못 했다고 쓰지 않는다', text, signal)
            self.assertIn('거부 원문', text, signal)

    def test_needs_human_guide_says_reporting_is_not_the_end(self):
        text = self.prompt('NEEDS_HUMAN')
        self.assertIn('보고서를 쓴 뒤에도 `queue log`와 `queue ack`', text)


if __name__ == '__main__':
    unittest.main()
