"""선택형 컨테이너(L0) 어댑터: 명령 구성(마운트·네트워크·환경 변수·제한)을 고정하고, 엄격 모드·보류·런타임 없음을 시험한다.

실제 컨테이너 런타임·이미지는 쓰지 않는다(이 시험들은 명령 문자열과 가짜 프로세스만 본다).
실제 런타임이 있고 `HFLOW_TEST_CONTAINER_IMAGE`로 로컬 이미지를 알려 주면 마지막의 스모크 시험이 돈다(없으면 건너뛴다).
"""
import datetime as dt
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest import mock

import dsupport
import gsupport
import support  # noqa: F401
from support import spawn
from hflow import container, daemon_cli, params
from hflow.merge_gate import AcceptanceResult, MergeGate, SandboxRefused
from qsupport import FakeClock

CONTAINER_ENV = {'HFLOW_CONTAINER': 'docker', 'HFLOW_CONTAINER_IMAGE': 'local/accept:1'}


def settings(**env):
    return container.Settings(params.load(None, dict(CONTAINER_ENV, **env)))


DOCKER = container.Runtime('docker', '/usr/bin/docker')


def pairs(argv, flag):
    return [argv[i + 1] for i, a in enumerate(argv) if a == flag and i + 1 < len(argv)]


class CommandTest(unittest.TestCase):
    """`docker run` 명령 구성: 이 시험이 보안 규칙의 고정점이다."""

    def argv(self, runtime=DOCKER, git_dir='/srv/repo/.git', posix=True, command='python -m unittest', **env):
        return container.run_argv(runtime, settings(**env), '/srv/repo.hflow-wt/T-001', command, 'hflow-acc-x', git_dir=git_dir,
                                  posix=posix, uid=(1000, 1000))

    def test_shape_and_the_command_comes_last_through_a_shell(self):
        argv = self.argv()
        self.assertEqual(argv[:5], ['/usr/bin/docker', 'run', '--rm', '--name', 'hflow-acc-x'])
        self.assertEqual(argv[-5:], ['--entrypoint', '/bin/sh', 'local/accept:1', '-c', 'python -m unittest'])

    def test_network_is_off_by_default_and_a_named_network_is_used_as_given(self):
        self.assertEqual(pairs(self.argv(), '--network'), ['none'])
        self.assertEqual(pairs(self.argv(HFLOW_CONTAINER_NETWORK='corp-proxy-net'), '--network'), ['corp-proxy-net'])

    def test_only_the_worktree_is_writable_and_the_git_dir_is_read_only(self):
        mounts = pairs(self.argv(), '--mount')
        self.assertEqual(mounts, ['type=bind,source=/srv/repo.hflow-wt/T-001,target=/work',
                                  'type=bind,source=/srv/repo/.git,target=/srv/repo/.git,readonly'])
        writable = [m for m in mounts if not m.endswith(',readonly')]
        self.assertEqual(len(writable), 1)
        self.assertIn('--read-only', self.argv(), '루트 파일시스템은 읽기 전용이다')
        self.assertEqual(pairs(self.argv(), '--tmpfs'), ['/tmp:rw,nosuid,size=512m'])

    def test_the_main_checkout_and_secrets_are_never_mounted(self):
        argv = self.argv()
        text = ' '.join(argv)
        for forbidden in ('docker.sock', '.ssh', '.aws', '.claude', '.herdr-flow', '/srv/repo,', '/var/run'):
            self.assertNotIn(forbidden, text, forbidden)
        for flag in ('--privileged', '--env-file', '--volume', '-v', '--cap-add', '--device', '--pid', '--ipc', '--uts', '--userns', '--net'):
            self.assertNotIn(flag, argv, flag)
        self.assertNotIn('host', pairs(argv, '--network'))
        sources = [m.split('source=')[1].split(',')[0] for m in pairs(argv, '--mount')]
        self.assertNotIn('/srv/repo', sources, '저장소 본체는 마운트하지 않는다(worktree와 .git뿐)')

    def test_no_host_environment_reaches_the_container(self):
        argv = self.argv()
        env = pairs(argv, '--env')
        self.assertEqual(sorted(e.split('=')[0] for e in env), ['HFLOW_CONTAINER', 'HOME', 'PYTHONDONTWRITEBYTECODE', 'TMPDIR'])
        self.assertTrue(all(e.split('=', 1)[1] in ('/tmp', '1') for e in env))
        self.assertNotIn('-e', argv, '이름만 적은 `-e NAME`은 호스트 값을 그대로 넘긴다')

    def test_limits_privileges_and_no_image_pull(self):
        argv = self.argv(HFLOW_CONTAINER_CPUS='1.5', HFLOW_CONTAINER_MEMORY='512m', HFLOW_CONTAINER_PIDS='64')
        self.assertEqual(pairs(argv, '--cpus'), ['1.5'])
        self.assertEqual(pairs(argv, '--memory'), ['512m'])
        self.assertEqual(pairs(argv, '--memory-swap'), ['512m'], '스왑으로 메모리 제한을 넘지 못하게 한다')
        self.assertEqual(pairs(argv, '--pids-limit'), ['64'])
        self.assertEqual(pairs(argv, '--cap-drop'), ['ALL'])
        self.assertEqual(pairs(argv, '--security-opt'), ['no-new-privileges'])
        self.assertEqual(pairs(argv, '--pull'), ['never'], '이미지를 내려받지 않는다')
        self.assertEqual(pairs(argv, '--workdir'), ['/work'])

    def test_docker_runs_as_the_callers_ids_and_podman_keeps_its_own_mapping(self):
        self.assertEqual(pairs(self.argv(), '--user'), ['1000:1000'])
        self.assertEqual(pairs(self.argv(runtime=container.Runtime('podman', '/usr/bin/podman')), '--user'), [])

    def test_windows_does_not_mount_the_git_dir_because_its_link_is_a_host_path(self):
        mounts = pairs(self.argv(posix=False, git_dir='D:/proj/.git'), '--mount')
        self.assertEqual(len(mounts), 1)
        self.assertEqual(pairs(self.argv(posix=False), '--user'), [])

    def test_bad_values_never_reach_the_command_line(self):
        for env in ({'HFLOW_CONTAINER_IMAGE': '--privileged'}, {'HFLOW_CONTAINER_IMAGE': 'a b'}, {'HFLOW_CONTAINER_NETWORK': 'host net'},
                    {'HFLOW_CONTAINER_NETWORK': '-x'}, {'HFLOW_CONTAINER_CPUS': '1;rm'}, {'HFLOW_CONTAINER_MEMORY': '2 g'}):
            with self.assertRaises(params.ParamsError, msg=str(env)):
                params.load(None, dict(CONTAINER_ENV, **env))
        with self.assertRaises(params.ParamsError):
            params.load(None, {'HFLOW_CONTAINER': 'lxc'})
        with self.assertRaises(container.ContainerError):
            container.run_argv(DOCKER, settings(), 'D:/a,b/wt', 'x', 'n')       # 쉼표는 --mount 값을 깨뜨린다
        with self.assertRaises(container.ContainerError):
            container.run_argv(DOCKER, container.Settings(params.load(None, {'HFLOW_CONTAINER': 'docker'})), '/w', 'x', 'n')  # 이미지 없음

    def test_it_is_off_by_default(self):
        p = params.load(None, {})
        self.assertEqual((p['CONTAINER'], p['CONTAINER_STRICT'], p['CONTAINER_NETWORK']), ('', 'yes', 'none'))
        self.assertFalse(container.Settings(p).enabled)
        self.assertIsNone(container.runner_for(p))


class FakeProc:
    def __init__(self, out=b'', code=0, hang=False):
        self.out, self.returncode, self.hang = out, code, hang
        self.pid = 1
        self.killed = False

    def communicate(self, timeout=None):
        if self.hang and not self.killed:
            self.killed = True
            raise subprocess.TimeoutExpired('docker', timeout)
        return self.out, None

    def kill(self):
        self.killed = True

    def poll(self):
        return self.returncode


class RunnerTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix='hflow-ct-'))
        self.addCleanup(shutil.rmtree, str(self.tmp), True)
        self.calls = []
        self.removed = []
        self.proc = FakeProc(b'ok\n')

    def runner(self):
        def popen(argv, **kwargs):
            self.calls.append((argv, kwargs))
            return self.proc

        def run(argv, **kwargs):
            self.removed.append(argv)
            return subprocess.CompletedProcess(argv, 0)
        return container.ContainerRunner(DOCKER, settings(), popen=popen, run=run, name_factory=lambda: 'hflow-acc-fixed')

    def test_result_and_environment_of_the_runtime_client(self):
        os.environ['HFLOW_TEST_SECRET_TOKEN'] = 'not-a-real-secret'
        self.addCleanup(os.environ.pop, 'HFLOW_TEST_SECRET_TOKEN', None)
        result = self.runner()(' python -m unittest ', self.tmp, 30)
        self.assertEqual(result, AcceptanceResult(0, 'ok\n', False))
        argv, kwargs = self.calls[0]
        self.assertIn('hflow-acc-fixed', argv)
        self.assertEqual(argv[-1], ' python -m unittest ')
        self.assertNotIn('HFLOW_TEST_SECRET_TOKEN', kwargs['env'], '런타임 CLI에도 호스트의 토큰 변수를 넘기지 않는다')
        self.assertIn('PATH', kwargs['env'])
        self.assertEqual(kwargs['stdin'], subprocess.DEVNULL)

    def test_exit_code_of_the_command_is_passed_through(self):
        self.proc = FakeProc(b'FAILED\n', code=1)
        self.assertEqual(self.runner()('x', self.tmp, 30), AcceptanceResult(1, 'FAILED\n', False))

    def test_timeout_removes_the_container_not_just_the_client(self):
        self.proc = FakeProc(b'partial', hang=True)
        killed = []
        # FakeProc.pid는 가짜(1)다. 실제 kill_tree를 부르면 Linux에서 killpg(getpgid(1))로 init 그룹(WSL이면 세션 전체)을 죽인다.
        with mock.patch.object(container, '_kill_tree', killed.append):
            result = self.runner()('sleep 999', self.tmp, 1)
        self.assertEqual(killed, [self.proc], '시간 초과면 클라이언트 프로세스 트리를 끊는다')
        self.assertTrue(result.timed_out)
        self.assertEqual(self.removed, [['/usr/bin/docker', 'rm', '-f', 'hflow-acc-fixed']])

    def test_runtime_failure_code_is_a_refusal_not_an_acceptance_failure(self):
        self.proc = FakeProc(b'Unable to find image local/accept:1 locally\n', code=125)
        with self.assertRaises(SandboxRefused) as caught:
            self.runner()('x', self.tmp, 30)
        self.assertIn('Unable to find image', str(caught.exception))
        self.assertEqual(len(self.removed), 1)

    def test_missing_executable_is_a_refusal(self):
        def popen(argv, **kwargs):
            raise FileNotFoundError('docker')
        runner = container.ContainerRunner(DOCKER, settings(), popen=popen, name_factory=lambda: 'n')
        with self.assertRaises(SandboxRefused):
            runner('x', self.tmp, 30)


class SandboxStateTest(unittest.TestCase):
    def setUp(self):
        self.clock = FakeClock()
        self.events = []
        self.info_ok = True
        self.have = {'docker': '/usr/bin/docker'}
        self.host_calls = []
        self.run_calls = []

    def sandbox(self, **env):
        def which(name):
            return self.have.get(name)

        def run(argv, **kwargs):
            self.run_calls.append(argv)
            return subprocess.CompletedProcess(argv, 0 if self.info_ok else 1, stdout=b'Cannot connect to the Docker daemon\n')

        def host(command, cwd, timeout):
            self.host_calls.append(command)
            return AcceptanceResult(0, 'host', False)
        p = params.load(None, dict(CONTAINER_ENV, **env))
        return container.Sandbox(p, which=which, run=run, clock=self.clock, ttl=300, host_runner=host,
                                 on_event=lambda kind, payload: self.events.append((kind, payload)),
                                 popen=lambda argv, **kw: FakeProc(b'in-container\n'))

    def test_off_means_host_execution_and_no_probe(self):
        box = container.Sandbox(params.load(None, {}), which=lambda n: self.fail('런타임을 찾으면 안 된다'), host_runner=lambda c, d, t: AcceptanceResult(0, '', False))
        self.assertEqual(box.refresh(), 'off')
        self.assertEqual(box.describe()['state'], 'off')

    def test_runtime_present_and_answering_runs_in_the_container(self):
        box = self.sandbox()
        result = box.run('make test', Path('.'), 30)
        self.assertEqual(result.output, 'in-container\n')
        self.assertEqual(box.state, 'container')
        self.assertEqual(self.host_calls, [])
        self.assertEqual(box.describe()['runtime'], 'docker')

    def test_strict_mode_refuses_instead_of_falling_back_when_there_is_no_runtime(self):
        self.have = {}
        box = self.sandbox()
        with self.assertRaises(SandboxRefused) as caught:
            box.run('make test', Path('.'), 30)
        self.assertIn('찾을 수 없다', str(caught.exception))
        self.assertEqual(box.state, 'refused')
        self.assertEqual(self.host_calls, [], '조용히 호스트에서 돌리면 안 된다')

    def test_strict_mode_refuses_when_the_runtime_does_not_answer(self):
        self.info_ok = False
        box = self.sandbox()
        with self.assertRaises(SandboxRefused) as caught:
            box.run('x', Path('.'), 30)
        self.assertIn('info가 실패', str(caught.exception))
        self.assertEqual(self.host_calls, [])

    def test_strict_mode_refuses_without_an_image(self):
        box = container.Sandbox(params.load(None, {'HFLOW_CONTAINER': 'docker'}), which=lambda n: '/usr/bin/docker',
                                run=lambda *a, **k: subprocess.CompletedProcess(a, 0, stdout=b''), host_runner=lambda c, d, t: self.fail('호스트 실행'))
        with self.assertRaises(SandboxRefused) as caught:
            box.run('x', Path('.'), 30)
        self.assertIn('CONTAINER_IMAGE', str(caught.exception))

    def test_non_strict_mode_falls_back_to_the_host_and_says_so(self):
        self.have = {}
        box = self.sandbox(HFLOW_CONTAINER_STRICT='no')
        result = box.run('make test', Path('.'), 30)
        self.assertEqual(result.output, 'host')
        self.assertEqual(box.state, 'fallback')
        self.assertEqual(self.host_calls, ['make test'])
        self.assertEqual([e[0] for e in self.events], ['sandbox_state'])
        self.assertEqual(self.events[0][1]['state'], 'fallback')

    def test_auto_picks_podman_when_docker_is_missing(self):
        self.have = {'podman': '/usr/bin/podman'}
        box = self.sandbox(HFLOW_CONTAINER='auto')
        box.run('x', Path('.'), 30)
        self.assertEqual(box.describe()['runtime'], 'podman')

    def test_a_runtime_that_comes_up_later_is_picked_up_after_the_check_expires(self):
        self.have = {}
        box = self.sandbox()
        with self.assertRaises(SandboxRefused):
            box.run('x', Path('.'), 30)
        self.have = {'docker': '/usr/bin/docker'}
        with self.assertRaises(SandboxRefused):
            box.run('x', Path('.'), 30)            # 확인 결과를 재사용하는 동안은 그대로
        self.clock.advance(301)
        self.assertEqual(box.run('x', Path('.'), 30).output, 'in-container\n')
        self.assertEqual([e[1]['state'] for e in self.events], ['refused', 'container'])


class GateDeferralTest(gsupport.RepoCase):
    """엄격 모드에서 격리를 못 쓰면 작업을 실패시키지 않고 관문을 보류한다(시도 횟수도 쓰지 않는다)."""

    def test_refused_sandbox_defers_the_gate_without_failing_the_task(self):
        tid, path = self.started(acceptance='make test')
        self.write('src/f.py', 'x = 1\n', cwd=path)
        self.git('add', '-A', cwd=path)
        self.git('commit', '-q', '-m', 'w', cwd=path)
        self.finish(tid, outputs=['src/f.py'])
        before = self.tip()
        calls = []

        def refusing(command, cwd, timeout):
            calls.append(command)
            raise SandboxRefused('컨테이너 격리가 필요한데 쓸 수 없다: 런타임 없음')
        result = MergeGate(self.q, runner=refusing).run(tid)
        self.assertEqual((result.outcome, result.reason), ('DEFERRED', 'SANDBOX_UNAVAILABLE'))
        task = self.q.task(tid)
        self.assertEqual((task['status'], task['attempt']), ('IN_PROGRESS', 1))
        self.assertEqual(calls, ['make test'])
        self.assertEqual(self.tip(), before, '보류한 작업은 통합 브랜치에 들어가지 않는다')
        events = [e for e in self.q.events(tid) if e['type'] == 'gate_deferred']
        self.assertEqual(events[-1]['payload']['reason'], 'SANDBOX_UNAVAILABLE')


    def test_manual_gate_command_uses_the_same_sandbox_and_defers(self):
        import io
        from hflow import gate_cli
        tid, path = self.started(acceptance='make test')
        self.write('src/f.py', 'x = 1\n', cwd=path)
        self.git('add', '-A', cwd=path)
        self.git('commit', '-q', '-m', 'w', cwd=path)
        self.finish(tid, outputs=['src/f.py'])
        before = self.tip()
        env = dict(self.env, HFLOW_CONTAINER='docker', HFLOW_CONTAINER_IMAGE='hflow-test-no-such-image:0')
        out, err = io.StringIO(), io.StringIO()
        code = gate_cli.main_gate([tid, '--json'], env=env, cwd=self.repo, out=out, err=err)
        self.assertEqual(code, gate_cli.EXIT_DEFERRED, out.getvalue() + err.getvalue())
        self.assertIn('SANDBOX_UNAVAILABLE', out.getvalue())
        self.assertEqual(self.tip(), before)


class DaemonSandboxTest(dsupport.DaemonCase):
    env_extra = dict(CONTAINER_ENV, HFLOW_GUARD_CHECK_TTL='1')

    def test_acceptance_runs_through_the_sandbox_and_strict_refusal_defers_then_recovers(self):
        tid = self.commit_spec_task(acceptance='make test')
        self.assertIsNotNone(self.d.sandbox, 'CONTAINER 설정이 켜지면 데몬이 샌드박스를 만든다')
        calls = []

        class Runtime:
            ready = False
        flag = Runtime()

        def fake_run(command, cwd, timeout):
            if not flag.ready:
                raise SandboxRefused('컨테이너 격리가 필요한데 쓸 수 없다: 런타임 없음')
            calls.append((command, str(cwd)))
            return AcceptanceResult(0, 'ok', False)
        self.d.gate_runner = fake_run
        self.until(lambda: self.d.state['gate_defer'].get(tid), what='보류')
        self.assertEqual(self.status(tid), 'IN_PROGRESS')
        self.assertEqual(self.q.task(tid)['attempt'], 1)
        flag.ready = True
        self.until(lambda: self.status(tid) == 'DONE', limit=100, advance=30, what='런타임이 돌아온 뒤 완료')
        self.assertEqual(calls[0][0], 'make test')

    def test_three_deferrals_notify_the_main_with_the_gate_stuck_signal(self):
        tid = self.commit_spec_task(acceptance='make test')

        def refusing(command, cwd, timeout):
            raise SandboxRefused('컨테이너 격리가 필요한데 쓸 수 없다: 런타임 없음')
        self.d.gate_runner = refusing
        self.backend.mains = [lambda ctx: iter(())]
        self.until(lambda: self.main_signals(), limit=200, advance=30, what='GATE_STUCK')
        self.assertIn('GATE_STUCK', self.main_signals()[0][1])
        self.assertIn('SANDBOX_UNAVAILABLE', self.backend.main_specs()[0].prompt)

    def test_state_file_and_status_show_the_isolation(self):
        self.d.sandbox.refresh(force=True)
        self.tick()
        state = self.d.state['sandbox']
        self.assertEqual(state['image'], 'local/accept:1')
        text = daemon_cli.render_status(daemon_cli.collect_status(self.q, self.d.flow))
        self.assertIn('격리:', text)

    def test_status_without_a_daemon_checks_the_runtime_now(self):
        box = container.Sandbox(params.load(None, CONTAINER_ENV), which=lambda name: None)
        info = daemon_cli.collect_status(self.q, self.d.flow, sandbox=box)
        self.assertEqual((info['sandbox']['state'], info['sandbox']['checked_now']), ('refused', True))
        self.assertIn('보류', daemon_cli.render_status(info))

    def test_when_off_the_status_says_acceptance_runs_on_the_host(self):
        self.assertEqual(daemon_cli.render_sandbox({'state': 'off'}).count('호스트'), 1)
        self.assertIn('보류', daemon_cli.render_sandbox({'state': 'refused', 'reason': '런타임 없음'}))
        self.assertIn('비격리', daemon_cli.render_sandbox({'state': 'fallback', 'reason': '런타임 없음'}))


class ImportOrderTest(unittest.TestCase):
    """훅·CLI는 모듈 하나만 먼저 불러온다. 어느 모듈을 먼저 불러와도 순환 import로 죽지 않아야 한다(L1 훅이 죽으면 호출이 막힌다)."""

    def test_every_module_imports_first_in_a_fresh_interpreter(self):
        import sys
        names = sorted(p.stem for p in (support.PLUGIN / 'hflow').glob('*.py') if p.stem != '__main__')
        for name in names:
            done = spawn.run([sys.executable, '-I', '-c', 'import sys; sys.path.insert(0, sys.argv[1]); import hflow.%s' % name,
                                   str(support.PLUGIN)], stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            self.assertEqual(done.returncode, 0, '%s: %s' % (name, done.stderr.decode('utf-8', 'replace')[-400:]))


class DaemonWithoutContainerTest(dsupport.DaemonCase):
    def test_default_daemon_has_no_sandbox_and_uses_the_plain_runner(self):
        self.assertIsNone(self.d.sandbox)
        self.assertEqual(self.d.sandbox_state()['state'], 'off')
        self.assertIsNone(self.d.gate_runner)


@unittest.skipUnless(container.find_runtime('auto') and os.environ.get('HFLOW_TEST_CONTAINER_IMAGE'),
                     '컨테이너 런타임과 로컬 이미지(HFLOW_TEST_CONTAINER_IMAGE)가 있어야 한다. 이미지는 내려받지 않는다')
class SmokeTest(unittest.TestCase):
    """실제 런타임: 네트워크가 막혔는지, 작업 폴더 밖이 읽기 전용인지, 비밀 변수가 안 보이는지."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix='hflow-smoke-')).resolve()
        self.addCleanup(shutil.rmtree, str(self.tmp), True)
        os.environ['HFLOW_TEST_SMOKE_SECRET'] = 'smoke-not-a-secret'
        self.addCleanup(os.environ.pop, 'HFLOW_TEST_SMOKE_SECRET', None)
        p = params.load(None, {'HFLOW_CONTAINER': 'auto', 'HFLOW_CONTAINER_IMAGE': os.environ['HFLOW_TEST_CONTAINER_IMAGE']})
        self.box = container.Sandbox(p)

    def run_in(self, command):
        return self.box.run(command, self.tmp, 120)

    def test_isolation_properties(self):
        self.assertEqual(self.box.refresh(), 'container', self.box.reason)
        self.assertEqual(self.run_in('ls /sys/class/net').output.split(), ['lo'], '네트워크 장치는 lo뿐이다')
        self.assertNotEqual(self.run_in('echo x > /etc/hflow-probe').returncode, 0, '루트 파일시스템은 읽기 전용')
        self.assertEqual(self.run_in('echo x > /work/out.txt').returncode, 0)
        self.assertTrue((self.tmp / 'out.txt').is_file(), '작업 폴더에는 쓸 수 있다')
        self.assertNotIn('smoke-not-a-secret', self.run_in('env').output)
        self.assertEqual(self.run_in('exit 3').returncode, 3)


if __name__ == '__main__':
    unittest.main()
