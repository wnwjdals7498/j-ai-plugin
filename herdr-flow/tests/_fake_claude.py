"""가짜 `claude -p`: 표준 입력의 지시문을 읽고 stream-json 비슷한 줄을 내보낸다. 실제 LLM이 아니다.

FAKE_MODE: ok(기본) | silent(출력 없이 오래 잔다) | limit(한도 문구를 내고 실패) | chatty(한도 문구를 내고 성공)
FAKE_RECORD: 받은 인자·환경·지시문을 JSON으로 적을 파일
"""
import json
import os
import sys
import time

mode = os.environ.get('FAKE_MODE', 'ok')
prompt = sys.stdin.buffer.read().decode('utf-8')
record = os.environ.get('FAKE_RECORD')
if record:
    with open(record, 'w', encoding='utf-8') as stream:
        json.dump({'argv': sys.argv[1:], 'prompt': prompt, 'cwd': os.getcwd(),
                   'env': {k: v for k, v in os.environ.items() if k.startswith('HFLOW_') or k.startswith('HERDR_')}}, stream)


def emit(text):
    print(json.dumps({'type': 'assistant', 'text': text}, ensure_ascii=False), flush=True)


if mode == 'usage':
    # 실제 stream-json처럼 usage가 든 assistant 줄. 서브에이전트 줄은 parent_tool_use_id가 있다(따로 센다).
    def turn(read, parent=None):
        print(json.dumps({'type': 'assistant', 'parent_tool_use_id': parent,
                          'message': {'role': 'assistant', 'usage': {'input_tokens': 3, 'cache_creation_input_tokens': 100,
                                                                      'cache_read_input_tokens': read, 'output_tokens': 9}}}), flush=True)
    turn(1000)
    turn(5000, parent='toolu_sub')
    turn(40000)
    print(json.dumps({'type': 'result', 'usage': {'input_tokens': 999999}}), flush=True)
elif mode == 'silent':
    time.sleep(60)
elif mode == 'limit':
    emit('working')
    emit('Claude usage limit reached. resets at 5pm')
    sys.exit(1)
elif mode == 'chatty':
    emit('I will implement a rate limit and a usage limit reached message')
    emit('done')
else:
    emit('start')
    emit('중간')
    emit('end')
