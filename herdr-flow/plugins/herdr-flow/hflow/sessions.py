"""세션 실행 백엔드: 데몬이 서브·메인 세션을 띄우고 지켜보고 끝내는 인터페이스 하나와 구현 둘.

- `HerdrBackend`: herdr 패널에서 실행한다(`HERDR_ENV=1`이면 기본). 패널에서 진행이 보인다. 1단계 `herdr_backend`를 쓴다.
- `HeadlessBackend`: `claude -p --output-format stream-json`을 자식 프로세스로 실행한다. 출력 줄이 곧 활동이다.

데몬은 핸들의 네 가지만 안다: `activity()`(출력이 있으면 바뀌는 값), `exited()`(종료 코드 또는 None), `kill()`, `close()`.
시험은 같은 인터페이스의 가짜 백엔드를 쓴다(실제 LLM·herdr를 띄우지 않는다).
"""
from __future__ import annotations

import collections
import hashlib
import json
import os
from pathlib import Path
import re
import shlex
import subprocess
import threading
import time

from . import context, herdr_backend, models, proc, util, watcher

TAIL_LINES = 200
OUTPUT_LOG = 'output.log'
# herdr 패널 화면에는 작업 내용이 섞이므로, 호스트가 한도에 걸렸을 때 내는 문장만 본다(마지막 몇 줄, 화면이 멈춘 뒤).
HOST_LIMIT_RE = re.compile(r"(?i)you(?:'|’)?ve hit your (?:[\w-]+ )?limit|claude (?:ai )?usage limit reached|"
                           r'(?:5-hour|weekly|opus|sonnet) limit reached|/upgrade to increase your usage limit')
LIMIT_LINES = 8
LIMIT_STILL = 60        # 초
TRUST_RE = re.compile(r'(?i)trust this folder|Accessing workspace')


class SessionStartError(RuntimeError):
    """세션을 띄우지 못했다(패널이 없다·승인 창에서 멈췄다·실행 파일이 없다)."""


PARK_WAIT, PARK_READY, PARK_GONE = 'WAIT', 'READY', 'GONE'   # `check()`의 답: 창이 그대로·사람이 눌렀다·패널이 없어졌다
PARK_MISSES = 3          # 에이전트를 연달아 이만큼 못 읽으면 사라진 것으로 본다(한 번의 읽기 실패로 닫지 않는다)


class Parked:
    """폴더 신뢰·승인 창에서 멈춘 채 닫지 않고 남긴 패널. 사람이 누르면 이어서 쓴다(데몬은 대신 누르지 않는다)."""

    def __init__(self, ref, pane, name, reason, detail=''):
        self.ref = ref
        self.pane = pane
        self.name = name
        self.reason = reason
        self.detail = detail
        self.misses = 0


class SessionWait(SessionStartError):
    """지금은 띄울 수 없지만 실패는 아니다. `reason`: NO_SLOT(빈 패널 없음)·TRUST_PROMPT(폴더 신뢰 창)·BLOCKED(그 밖의 창).

    `parked`가 있으면 창이 뜬 패널을 닫지 않고 남겼다는 뜻이다: 호출한 쪽이 `check`·`resume`·`discard`로 이어 간다.
    """

    def __init__(self, reason, detail='', parked=None):
        super().__init__('%s: %s' % (reason, detail))
        self.reason = reason
        self.detail = detail
        self.parked = parked


class SessionSpec:
    """세션 하나를 띄우는 데 필요한 값. `env`는 프로세스 전체 환경, `env_extra`는 데몬이 더한 것만(herdr 패널용)."""

    def __init__(self, *, session_id, role, task_id, cwd, env, env_extra, prompt, prompt_file, agent, model, config,
                 tiers, extra_args=(), label=None, log_dir=None, done_idle=0):
        self.session_id = session_id
        self.role = role            # sub | main | perm
        self.task_id = task_id
        self.cwd = str(cwd)
        self.env = env
        self.env_extra = env_extra
        self.prompt = prompt
        self.prompt_file = str(prompt_file)
        self.agent = agent
        self.model = model
        self.config = config
        self.tiers = tiers
        self.extra_args = list(extra_args)
        self.label = label or task_id or session_id
        self.log_dir = Path(log_dir) if log_dir else None
        self.done_idle = done_idle  # 0이면 끔. herdr 메인·권한 메인: `agent_status`가 idle·done으로 이만큼(초) 이어지면 완료


class SessionHandle:
    ref = ''

    def activity(self):
        raise NotImplementedError

    def exited(self):
        raise NotImplementedError

    def kill(self):
        raise NotImplementedError

    def close(self):
        pass

    def limit_hit(self):
        return False

    def tail(self):
        return ''

    # 컨텍스트 실측(설계서 5.1). `context()`는 마지막 측정값(`context.Reading`) 또는 아직 없으면 None.
    # `unmeasurable`은 이 세션은 원리상 측정할 수 없다는 사유(없으면 None).
    unmeasurable = None

    def context(self):
        return None


class SessionBackend:
    name = ''

    def start(self, spec):
        raise NotImplementedError

    def terminate(self, ref):
        """이전 데몬이 남긴 세션(핸들 참조 `ref`)을 끝낸다. 이미 없으면 조용히 넘어간다."""

    # 승인 창에서 멈춰 남겨 둔 패널(`SessionWait.parked`)을 다루는 세 가지. 패널을 쓰지 않는 백엔드는 남기는 일이 없다.
    def check(self, parked):
        return PARK_GONE

    def resume(self, parked, spec):
        raise SessionStartError('남겨 둔 패널을 이어 쓸 수 없다')

    def discard(self, parked):
        """남겨 둔 패널을 닫는다(지금도 우리 에이전트가 있을 때만)."""


# ---- headless ---------------------------------------------------------------------------

def split_command(text):
    """`HEADLESS_COMMAND` 문자열을 인자 목록으로. `["python", "fake.py"]` 같은 JSON 배열을 권장한다(Windows 경로의 역슬래시 때문)."""
    text = text.strip()
    if text.startswith('['):
        value = json.loads(text)
        if not isinstance(value, list) or not all(isinstance(x, str) for x in value) or not value:
            raise ValueError('HEADLESS_COMMAND JSON은 비어 있지 않은 문자열 배열이어야 한다')
        return value
    if os.name == 'nt':
        return [t[1:-1] if len(t) > 1 and t[0] == t[-1] and t[0] in '"\'' else t for t in shlex.split(text, posix=False)]
    return shlex.split(text)


def _plugin_root():
    return Path(__file__).resolve().parent.parent


def claude_command(config, command=None):
    """에이전트의 claude 실행 (환경 변경, argv). `command`(HEADLESS_COMMAND)가 있으면 argv를 그것으로 바꾼다."""
    env_changes, argv = models.launch_spec(config) if config else ({}, ['claude'])
    return env_changes, split_command(command) if command else list(argv)


class HeadlessHandle(SessionHandle):
    def __init__(self, child, spec):
        self.proc = child
        self.ref = 'pid:%d:%s' % (child.pid, util.process_start(child.pid))
        self._lines = collections.deque(maxlen=TAIL_LINES)
        self._count = 0
        self._reading = None
        self._lock = threading.Lock()
        self._log = None
        if spec.log_dir:
            spec.log_dir.mkdir(parents=True, exist_ok=True)
            self._log = open(str(spec.log_dir / OUTPUT_LOG), 'a', encoding='utf-8', newline='\n')
        self._reader = threading.Thread(target=self._read, daemon=True)
        self._reader.start()

    def _read(self):
        try:
            for raw in iter(self.proc.stdout.readline, b''):
                line = raw.decode('utf-8', errors='replace').rstrip('\r\n')
                reading = context.from_stream_line(line) if line.startswith('{') else None
                with self._lock:
                    self._count += 1
                    self._lines.append(line)
                    if reading:
                        self._reading = reading
                if self._log:
                    self._log.write(line + '\n')
                    self._log.flush()
        except (OSError, ValueError):
            pass

    def activity(self):
        with self._lock:
            return self._count

    def context(self):
        with self._lock:
            return self._reading

    def exited(self):
        code = self.proc.poll()
        if code is None:
            return None
        self._reader.join(timeout=2)
        return code

    def kill(self):
        from .merge_gate import _kill_tree
        if self.proc.poll() is None:
            _kill_tree(self.proc)
        try:
            self.proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            pass

    def close(self):
        self._reader.join(timeout=2)
        for stream in (self.proc.stdout, self.proc.stdin):
            try:
                if stream:
                    stream.close()
            except OSError:
                pass
        if self._log:
            self._log.close()
            self._log = None

    def tail(self):
        with self._lock:
            return '\n'.join(list(self._lines)[-20:])

    def limit_hit(self):
        """프로세스가 실패로 끝났고 마지막 출력이 사용량 한도 문구일 때만 한도로 본다(작업 내용의 "rate limit" 글자는 무시)."""
        code = self.proc.poll()
        return code not in (None, 0) and bool(watcher.LIMIT_RE.search(self.tail()))


class HeadlessBackend(SessionBackend):
    name = 'headless'

    def __init__(self, command=None, plugin_root=None):
        self.command = command          # 문자열(`HEADLESS_COMMAND`). 비면 에이전트 설정의 claude 명령
        self.plugin_root = Path(plugin_root) if plugin_root else _plugin_root()

    def argv(self, spec):
        """실행할 (argv, 환경 변경). 훅이 로드되도록 `--plugin-dir`을 준다(`--bare`는 훅을 끄므로 쓰지 않는다)."""
        env_changes, argv = claude_command(spec.config, self.command)
        argv = argv + ['-p', '--output-format', 'stream-json', '--verbose', '--model', spec.model,
                             '--plugin-dir', str(self.plugin_root)] + list(spec.extra_args)
        return argv, env_changes

    def start(self, spec):
        argv, env_changes = self.argv(spec)
        env = dict(spec.env)
        for key, value in env_changes.items():
            if value is None:
                env.pop(key, None)
            else:
                env[key] = value
        try:
            child = proc.popen(argv, group=True, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                               cwd=spec.cwd, env=env)
        except OSError as exc:
            raise SessionStartError('실행하지 못했다(%s): %s' % (argv[0], exc))
        handle = HeadlessHandle(child, spec)
        try:
            child.stdin.write(spec.prompt.encode('utf-8'))
            child.stdin.close()
        except OSError:
            pass  # 프로세스가 입력을 받기 전에 죽었다. 종료 코드로 데몬이 안다
        return handle

    def terminate(self, ref):
        """`pid:<번호>:<시작 토큰>`의 토큰이 지금 그 번호의 프로세스와 같을 때만 끝낸다. 끝냈으면 True."""
        parts = ref.split(':', 2)
        if parts[0] != 'pid' or len(parts) != 3 or not parts[2]:
            return False
        try:
            pid = int(parts[1])
        except ValueError:
            return False
        if util.process_start(pid) != parts[2]:
            return False
        return proc.kill_tree(pid)


# ---- herdr ------------------------------------------------------------------------------

class HerdrHandle(SessionHandle):
    def __init__(self, herdr, pane, name, marker, spec):
        self.herdr = herdr
        self.pane = pane
        self.name = name
        self.ref = 'pane:%s|%s' % (pane, name)
        self.clock = time.monotonic
        self._changed_at = None
        self._marker = marker
        self._screen = ''
        self._token = 0
        self._digest = ''
        self._gone = False
        self._label = spec.label
        self._folder = spec.log_dir
        self._done_idle = spec.done_idle if spec.role in ('main', 'perm') else 0
        self._busy_seen = False     # 지시문을 받은 뒤 일하는(working·blocked) 모습을 본 적이 있다
        self._still_since = None    # idle·done이 이어지기 시작한 때(화면이 바뀌면 다시 센다)
        self._still_digest = None
        self.unmeasurable = None if (spec.config or {}).get('kind', 'claude') == 'claude' else \
            '호스트(%s)의 세션 기록 형식을 읽을 수 없다' % (spec.config or {}).get('kind')

    def _read(self):
        code, screen = self.herdr.run_text(['pane', 'read', self.pane, '--source', 'recent-unwrapped', '--lines', '40'])
        if code != 0 and watcher.pane_gone(self.herdr, self.pane):
            self._gone = True
            return
        if code == 0:
            self._screen = screen

    def activity(self):
        self._read()
        digest = hashlib.sha1(self._screen.encode('utf-8', 'replace')).hexdigest()
        if digest != self._digest:
            self._digest = digest
            self._token += 1
            self._changed_at = self.clock()
        if self._done_idle and not self._gone:
            self._watch_status()
        return self._token

    def _status(self):
        """이 패널의 우리 에이전트가 보고하는 상태(working·blocked·idle·done). 읽을 수 없거나 다른 에이전트면 None."""
        try:
            answer = self.herdr.run(['agent', 'get', self.pane])
        except (RuntimeError, OSError):
            return None
        agent = ((answer.get('result') or {}).get('agent') or {}) if isinstance(answer, dict) else {}
        if agent.get('name') != self.name:
            return None
        return agent.get('agent_status')

    def _watch_status(self):
        """메인이 `CREW-DONE`을 빼먹어도 끝난 것을 알아채기 위한 관찰. 일찍 끝내지 않도록 조건을 둔다(`exited` 참고)."""
        status = self._status()
        if status in ('working', 'blocked'):
            self._busy_seen = True
            self._still_since = None
        elif status in ('idle', 'done') and self._busy_seen:
            if self._still_since is None or self._still_digest != self._digest:
                self._still_since = self.clock()
                self._still_digest = self._digest
        else:
            self._still_since = None    # 상태를 모르거나 아직 일을 시작하기 전

    def context(self):
        """claude 패널: 훅이 남긴 transcript 경로의 마지막 assistant 줄. 경로가 아직 없으면 None."""
        if self.unmeasurable or not self._folder:
            return None
        try:
            path = (self._folder / context.TRANSCRIPT_FILE).read_text(encoding='utf-8').strip()
        except OSError:
            return None
        return context.from_transcript(path) if path.endswith('.jsonl') else None

    def exited(self):
        if self._gone:
            return 1
        if watcher.has_marker(self._screen, self._marker):
            return 0
        if self._done_idle and self._still_since is not None and self.clock() - self._still_since >= self._done_idle:
            return 0    # 표지는 없지만 에이전트가 일을 마치고 `done_idle`초 동안 화면도 상태도 그대로다
        return None

    def kill(self):
        self.close()

    def close(self):
        try:
            self.herdr.run(['pane', 'close', self.pane])
        except (RuntimeError, OSError):
            pass
        self._gone = True

    def tail(self):
        return watcher.tail(self._screen)

    def limit_hit(self):
        if self._changed_at is None or self.clock() - self._changed_at < LIMIT_STILL:
            return False
        lines = [line for line in self._screen.splitlines() if line.strip()][-LIMIT_LINES:]
        return bool(HOST_LIMIT_RE.search('\n'.join(lines)))


class HerdrBackend(SessionBackend):
    name = 'herdr'

    def __init__(self, herdr=None):
        self.herdr = herdr or herdr_backend.Herdr()

    def start(self, spec):
        try:
            pane = herdr_backend.allocate_slot(self.herdr, spec.cwd, ['HERDR_CREW_ROLE=sub'] if spec.role == 'sub' else [])
        except herdr_backend.NoSlot:
            raise SessionWait('NO_SLOT', 'subs 탭에 빈 패널이 없다')
        except (RuntimeError, OSError) as exc:
            raise SessionStartError('패널을 만들지 못했다: %s' % exc)
        try:
            # 이름에 세션 id 끝을 넣는다: 패널 id가 다시 쓰여도 이 세션의 패널인지 가릴 수 있다.
            tail = re.sub(r'[^a-z0-9]', '', spec.session_id.lower())[-6:]
            name = herdr_backend.generate_name(herdr_backend.workspace(), pane, spec.agent)[:25] + '-' + tail
            state, name, _commands = herdr_backend.launch_agent(
                self.herdr, spec.tiers, spec.agent, spec.model, pane, name=name, extra_env=spec.env_extra,
                extra_args=spec.extra_args, cwd=spec.cwd)
            if state != 'READY':
                code, screen = self.herdr.run_text(['pane', 'read', pane, '--source', 'recent-unwrapped', '--lines', '40'])
                reason = 'TRUST_PROMPT' if code == 0 and TRUST_RE.search(screen) else 'BLOCKED'
                # 패널을 닫지 않는다: 닫으면 사람이 누를 수 없다. 사람이 누르면 `resume`이 이어 가고, 자동으로 승인하지 않는다.
                parked = Parked('pane:%s|%s' % (pane, name), pane, name, reason, '패널에 승인 창이 떴다(자동으로 승인하지 않는다)')
                raise SessionWait(reason, parked.detail, parked=parked)
            self._brief(name, spec)
        except SessionWait:
            raise
        except SessionStartError:
            self._close(pane)
            raise
        except (RuntimeError, OSError, ValueError) as exc:
            self._close(pane)
            raise SessionStartError('herdr 기동 실패: %s' % exc)
        return self._handle(pane, name, spec)

    def _brief(self, name, spec):
        self.herdr.run(['agent', 'prompt', name, '다음 파일의 지시를 그대로 수행해: ' + spec.prompt_file])

    def _handle(self, pane, name, spec):
        return HerdrHandle(self.herdr, pane, name, watcher.marker_re('DONE', spec.label), spec)

    def check(self, parked):
        """남겨 둔 패널을 본다: 아직 창이 떠 있으면 WAIT, 사람이 눌러 에이전트가 쉬는 중이면 READY, 패널이 없어졌으면 GONE."""
        try:
            answer = self.herdr.run(['agent', 'get', parked.pane])
        except (RuntimeError, OSError):
            answer = None
        agent = ((answer.get('result') or {}).get('agent') or {}) if isinstance(answer, dict) else {}
        if agent.get('name') == parked.name:
            parked.misses = 0
            return PARK_READY if agent.get('agent_status') == 'idle' else PARK_WAIT
        if watcher.pane_gone(self.herdr, parked.pane):
            return PARK_GONE
        parked.misses += 1      # 패널은 있는데 우리 에이전트가 안 보인다(사람이 "No, exit"를 골랐거나 읽기 실패)
        return PARK_GONE if parked.misses >= PARK_MISSES else PARK_WAIT

    def resume(self, parked, spec):
        """사람이 승인한 패널에 지시문을 보내고 핸들을 돌려준다. 실패하면 패널을 닫고 SessionStartError."""
        try:
            self._brief(parked.name, spec)
        except (RuntimeError, OSError, ValueError) as exc:
            self.discard(parked)
            raise SessionStartError('herdr 지시 전달 실패: %s' % exc)
        return self._handle(parked.pane, parked.name, spec)

    def discard(self, parked):
        self.terminate(parked.ref)

    def _close(self, pane):
        try:
            self.herdr.run(['pane', 'close', pane])
        except (RuntimeError, OSError):
            pass

    def terminate(self, ref):
        """`pane:<패널>|<에이전트 이름>`의 패널에 지금도 그 이름의 에이전트가 있을 때만 닫는다. 닫았으면 True."""
        pane, _, name = ref[5:].partition('|')
        if not ref.startswith('pane:') or not name:
            return False
        try:
            answer = self.herdr.run(['agent', 'get', pane])
        except (RuntimeError, OSError):
            return False
        agent = (answer.get('result') or {}).get('agent') or {}
        if agent.get('name') != name:
            return False
        self._close(pane)
        return True


def choose_backend(name, env, command=None, herdr=None):
    """`BACKEND` 설정과 환경으로 백엔드를 정한다. 비면 HERDR_ENV=1일 때 herdr, 아니면 headless."""
    chosen = name or ('herdr' if env.get('HERDR_ENV') == '1' else 'headless')
    if chosen == 'herdr':
        return HerdrBackend(herdr)
    return HeadlessBackend(command)
