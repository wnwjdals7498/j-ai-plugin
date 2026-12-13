import datetime as dt
import io
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from contextlib import redirect_stdout
from unittest.mock import patch

import support  # noqa: F401  (플러그인 폴더를 import 경로에 넣는다)
from hflow import crew_cli, herdr_backend as backend, models, proc, util


class CrewTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        # Windows의 Path.home()은 HOME이 아니라 USERPROFILE을 본다. SYSTEMROOT는 Windows 하위 프로세스에 필요하다.
        env = {'HOME': self.tmp.name, 'USERPROFILE': self.tmp.name, 'HERDR_CREW_HOME': self.tmp.name + '/config'}
        env.update({k: os.environ[k] for k in ('SYSTEMROOT', 'SYSTEMDRIVE') if k in os.environ})
        env.update({k: os.environ[k] for k in ('PATH', 'SYSTEMROOT') if k in os.environ})
        self.env = patch.dict(os.environ, env, clear=True)
        self.env.start()
        self.addCleanup(self.env.stop)
        self.now = dt.datetime(2026, 1, 1, tzinfo=dt.timezone.utc)
        self.tiers = models.load_tiers()

    def test_claude_usage(self):
        data = {'timestamp': (self.now.timestamp() - 25000) * 1000, 'data': {'fiveHourPercent': 99, 'fiveHourResetsAt': '2025-12-31T23:00:00Z', 'weeklyPercent': 70, 'weeklyResetsAt': '2026-01-02T00:00:00Z', 'scopedWeeklyBuckets': [{'id': 'fable', 'percent': 99, 'resetsAt': '2025-12-31T00:00:00Z'}]}}
        result = models.claude_usage(data, self.now)
        self.assertEqual((result['five'], result['week'], result['scoped']['fable']), (0, 70, 0))
        self.assertTrue(result['stale_cache'])

    def test_codex_last_recursive(self):
        lines = [json.dumps({'rate_limits': {'primary': {'used_percent': 1, 'window_minutes': 300}}}), 'bad', json.dumps({'payload': {'rate_limits': {'primary': {'used_percent': 42, 'window_minutes': 10080, 'resets_at': self.now.timestamp() + 200}, 'secondary': {'used_percent': 90, 'window_minutes': 300, 'resets_at': self.now.timestamp() - 1}}}})]
        result = models.codex_usage(lines, self.now)
        self.assertEqual((result['week'], result['five']), (42, 0))

    def test_rank_and_filters(self):
        known = {'agy': [], 'codex': [], 'claude-per': [], 'claude-co': [], 'opencode': []}
        result = models.rank(self.tiers, known, 'lookup')
        self.assertEqual([c['agent'] for c in result], ['opencode', 'agy', 'codex', 'claude-per', 'claude-co'])
        filtered = models.rank(self.tiers, known, 'hard', secret=True, avoid=['codex'])
        self.assertEqual([c['key'] for c in filtered], ['agy:gemini-4-argon-high'])
        self.tiers['tiers']['opencode:noninteractive'] = {'cost': 0, 'perf': 'L'}
        self.assertNotIn('opencode', [c['agent'] for c in models.rank(self.tiers, known, 'hard')])
        self.assertIn('claude-per', [c['agent'] for c in models.rank(self.tiers, known, 'hard', allow_user_only=True)])

    def test_perf_and_tie(self):
        tiers = {'agents': {a: {} for a in 'abc'}, 'tasks': {'x': {'min_perf': 'S'}}, 'tie_order': ['c', 'b', 'a'], 'tiers': {'a:one': {'cost': 1, 'perf': 'S'}, 'b:one': {'cost': 1, 'perf': 'M'}, 'c:one': {'cost': 1, 'perf': 'M'}}}
        self.assertEqual([x['agent'] for x in models.rank(tiers, None, 'x')], ['c', 'b', 'a'])

    def test_selection_gating_fallback(self):
        ranked = models.rank(self.tiers, {'agy': [], 'codex': []}, 'lookup')
        selected, fallback = models.select_candidates(ranked, 'codex', {'agy': {'week': 95}}, {}, {}, self.now)
        self.assertEqual(selected['agent'], 'codex'); self.assertTrue(fallback)
        selected, _ = models.select_candidates(ranked, 'codex', {'agy': {'week': 95}, 'codex': {'five': 95}}, {}, {}, self.now)
        self.assertIsNone(selected)
        ranked = models.rank(self.tiers, {'agy': [], 'codex': []}, 'lookup')
        selected, _ = models.select_candidates(ranked, 'agy', {}, {}, {}, self.now)
        self.assertEqual(selected['agent'], 'codex')

    def test_discount(self):
        ranked = models.rank(self.tiers, {'agy': [], 'codex': []}, 'lookup')
        usage = {'codex': {'week': 50, 'week_reset': (self.now + dt.timedelta(hours=20)).isoformat()}}
        selected, _ = models.select_candidates(ranked, 'claude-co', usage, {}, {}, self.now)
        self.assertEqual((selected['agent'], selected['effective_cost']), ('codex', 0.5))
        candidate = [{'agent': 'agy', 'model': 'x', 'cost': 3, 'perf': 'L'}]
        models.select_candidates(candidate, 'codex', {'agy': usage['codex']}, {}, {}, self.now)
        self.assertEqual(candidate[0]['effective_cost'], 3)

    def test_stale(self):
        path = util.home() / 'catalog.json'
        util.write_json(path, {'updated_at': (util.now() - dt.timedelta(hours=168, seconds=1)).isoformat(), 'models': {'agy': []}})
        with patch.object(models, 'usages', return_value={}), patch.object(models, 'handoff_status', return_value={}), patch.object(models, 'extract_models', return_value=({'agy': ['gemini-4-hydrogen-high']}, {})):
            self.assertEqual(crew_cli.main_cli(['pick', 'lookup', '--main', 'codex']), 3)
            self.assertEqual(crew_cli.main_cli(['pick', 'lookup', '--main', 'codex', '--allow-stale']), 0)

    def test_binary_aliases(self):
        path = Path(self.tmp.name) / 'binary'
        path.write_bytes(b'prefix "sonnet" middle "opus" suffix')
        self.assertEqual(models.binary_aliases(path), ['sonnet', 'opus'])

    def test_binary_aliases_from_model_list_text(self):
        # 최신 Claude Code는 JS 문자열을 따옴표 없이 묶어 두므로 따옴표 탐색이 통하지 않는다. 모델 별칭 안내문을 쓴다.
        path = Path(self.tmp.name) / 'binary'
        decoy = b'[{"name": "x", "anthropicFamilyTier": "opus"}]'
        path.write_bytes(decoy + b'Model override (`haiku`, `sonnet`, `opus`, `fable`, or a full ID). Use `inherit`')
        self.assertEqual(models.binary_aliases(path), ['haiku', 'sonnet', 'opus', 'fable'])
        # 안내문에 없는 별칭은 내지 않는다. 문서 예시에 우연히 들어 있는 "opus"도 별칭 근거가 아니다.
        path.write_bytes(decoy + b'Model override (`haiku`, `sonnet`, or a full ID). Use `inherit`')
        self.assertEqual(models.binary_aliases(path), ['haiku', 'sonnet'])

    def test_volatile_rank_live_cache_and_cooldown(self):
        ranked = models.rank(self.tiers, {'agy': ['other'], 'codex': ['gpt-6.2-astra']}, 'hard')
        self.assertIn('agy:gemini-4-argon-high', [c['key'] for c in ranked])
        self.assertIn('agy:gemini-4-argon-high', [c['key'] for c in models.rank(self.tiers, {}, 'hard')])
        state = {}
        with patch.object(models, 'extract_models', return_value=({'agy': ['other']}, {})) as extract:
            live = models.get_live_models(self.tiers, ranked, state, self.now)
            selected, _ = models.select_candidates(ranked, 'claude-co', {}, state, {}, self.now, live)
            agy = next(c for c in ranked if c['agent'] == 'agy')
            self.assertIn('not-listed', agy['reasons'])
            self.assertEqual(selected['agent'], 'codex')
            self.assertEqual(models.get_live_models(self.tiers, ranked, state, self.now + dt.timedelta(minutes=14)), live)
            self.assertEqual(extract.call_count, 1)
            models.get_live_models(self.tiers, ranked, state, self.now + dt.timedelta(minutes=15))
            self.assertEqual(extract.call_count, 2)
        with patch.object(models, 'extract_models', return_value=({'agy': []}, {'agy': 'failed'})):
            self.assertEqual(models.get_live_models(self.tiers, ranked, {}, self.now), {})
        self.assertEqual(crew_cli.main_cli(['cooldown', 'agy', '--minutes', '1']), 0)
        self.assertIn('_live_models', util.read_json(util.home() / 'state.json', {}))
        self.assertEqual(crew_cli.main_cli(['cooldown', '--clear', 'agy']), 0)
        self.assertIn('_live_models', util.read_json(util.home() / 'state.json', {}))

    def test_pick_live_not_listed(self):
        util.write_json(util.home() / 'catalog.json', {'updated_at': util.now().isoformat(), 'models': {'agy': ['other'], 'codex': ['gpt-6.2-astra']}})
        with patch.object(models, 'usages', return_value={}), patch.object(models, 'handoff_status', return_value={}), patch.object(models, 'extract_models', return_value=({'agy': ['other']}, {})), patch.object(crew_cli, 'emit') as emit:
            self.assertEqual(crew_cli.main_cli(['pick', 'hard', '--main', 'claude-co', '--json']), 0)
            result = emit.call_args.args[0]
            self.assertEqual(result['selected']['agent'], 'codex')
            self.assertIn('not-listed', next(c for c in result['candidates'] if c['agent'] == 'agy')['reasons'])

    def test_sub_environment(self):
        class Fake:
            def __init__(self, existing): self.existing, self.calls = existing, []
            def run(self, args):
                self.calls.append(args)
                if args[:2] == ['tab', 'list']:
                    return {'result': {'tabs': [{'tab_id': 't', 'label': 'subs'}] if self.existing else []}}
                if args[:2] == ['tab', 'create']: return {'result': {'root_pane': {'pane_id': 'p1'}}}
                if args[:2] == ['pane', 'list']: return {'result': {'panes': [{'pane_id': 'p1', 'tab_id': 't', 'agent': 'codex'}]}}
                if args[:2] == ['pane', 'layout']: return {'result': {'layout': {'panes': [{'pane_id': 'p1', 'rect': {'width': 122, 'height': 34}}]}}}
                if args[:2] == ['pane', 'split']: return {'result': {'pane': {'pane_id': 'p2'}}}
                if args[:2] == ['pane', 'process-info']: return {'result': {'process_info': {'foreground_processes': [{'name': 'bash'}]}}}
                return {}
        os.environ['HERDR_WORKSPACE_ID'] = 'wy'
        for existing, operation in [(False, ['tab', 'create']), (True, ['pane', 'split'])]:
            fake = Fake(existing)
            self.assertEqual(crew_cli.run(crew_cli.parser_build().parse_args(['slot']), fake), 0)
            call = next(c for c in fake.calls if c[:2] == operation)
            self.assertEqual(call[call.index('--env') + 1], 'HERDR_CREW_ROLE=sub')
        fake = Fake(True)
        self.assertEqual(crew_cli.run(crew_cli.parser_build().parse_args(['launch', 'claude-co', 'sonnet', '--pane', 'p1']), fake), 0)
        call = next(c for c in fake.calls if c[:2] == ['pane', 'run'])
        self.assertTrue(call[-1].startswith('HERDR_CREW_ROLE=sub env -u CLAUDE_CONFIG_DIR claude '))

    def test_launch_blocked_start_and_wait(self):
        class Fake:
            def __init__(self, start_blocked): self.start_blocked, self.calls = start_blocked, []
            def run(self, args):
                self.calls.append(args)
                if args[:2] == ['agent', 'start'] and self.start_blocked:
                    raise backend.HerdrError('trust prompt', 'agent_not_ready')
                if args[:2] == ['agent', 'wait']:
                    return {'result': {'agent': {'agent_status': 'blocked', 'name': 'x', 'pane_id': 'wY:p4'}}}
                return {}
        os.environ['HERDR_WORKSPACE_ID'] = 'wy'
        for agent, model, start_blocked in [('codex', 'gpt-6.2-sol', True), ('claude-co', 'sonnet', False)]:
            for json_output in (False, True):
                fake, output = Fake(start_blocked), io.StringIO()
                argv = ['launch', agent, model, '--pane', 'wY:p4'] + (['--json'] if json_output else [])
                with redirect_stdout(output):
                    self.assertEqual(crew_cli.run(crew_cli.parser_build().parse_args(argv), fake), 4)
                expected = f'wy-p4-{agent}'
                if json_output:
                    self.assertEqual(json.loads(output.getvalue()), {'blocked': expected, 'pane': 'wY:p4'})
                else:
                    self.assertIn(f'BLOCKED {expected} wY:p4', output.getvalue())
                if not start_blocked:
                    self.assertIn(['agent', 'wait', expected, '--until', 'idle', '--until', 'blocked', '--timeout', '60000'], fake.calls)

    def test_herdr_error_code(self):
        for stderr, stdout in [('{"error":{"code":"agent_not_ready"}}', ''), ('failure', '{"error":{"code":"agent_not_ready"}}')]:
            process = subprocess.CompletedProcess([], 1, stdout=stdout, stderr=stderr)
            with patch.object(backend.proc, 'run', return_value=process):
                with self.assertRaises(backend.HerdrError) as error:
                    backend.Herdr().run(['agent', 'start'])
                self.assertEqual(error.exception.code, 'agent_not_ready')
        process = subprocess.CompletedProcess([], 1, stdout='', stderr='other failure')
        with patch.object(backend.proc, 'run', return_value=process):
            with self.assertRaises(backend.HerdrError) as error:
                backend.Herdr().run(['agent', 'start'])
            self.assertIsNone(error.exception.code)

    def test_status_sub_lines(self):
        class Fake:
            def run(self, args):
                if args[:2] == ['tab', 'list']: return {'result': {'tabs': [{'tab_id': 't', 'label': 'subs'}]}}
                if args[:2] == ['pane', 'list']:
                    return {'result': {'panes': [{'pane_id': 'p1', 'tab_id': 't', 'agent': 'codex', 'agent_status': 'working'}, {'pane_id': 'p2', 'tab_id': 't'}]}}
                if args[:2] == ['agent', 'list']: return {'result': {'agents': [{'pane_id': 'p1', 'name': 'worker'}]}}
                return {}
        os.environ['HERDR_WORKSPACE_ID'] = 'wy'
        fake, output = Fake(), io.StringIO()
        with redirect_stdout(output):
            self.assertEqual(crew_cli.run(crew_cli.parser_build().parse_args(['status']), fake), 0)
        self.assertIn('sub p1 name=worker agent=codex status=working\n', output.getvalue())
        self.assertIn('sub p2 name=- agent=shell status=-\n', output.getvalue())
        with redirect_stdout(io.StringIO()) as output:
            self.assertEqual(crew_cli.run(crew_cli.parser_build().parse_args(['status', '--json']), fake), 0)
        self.assertEqual(json.loads(output.getvalue())['panes'][0]['agent'], 'codex')

    def test_names_and_direction(self):
        self.assertEqual(backend.split_direction(122, 34), 'right')
        self.assertEqual(backend.split_direction(61, 34), 'down')
        self.assertEqual(backend.generate_name('WY', 'p3', 'codex'), 'wy-p3-codex')
        self.assertEqual(backend.generate_name('wY', 'wY:p3', 'codex'), 'wy-p3-codex')
        with self.assertRaises(ValueError): backend.validate_name('3wrong')
        self.assertEqual(len(backend.generate_name('w' * 30, 'p3', 'codex')), 32)

    def test_main_claude(self):
        self.assertEqual(models.main_agent('claude'), 'claude-co')
        os.environ['CLAUDE_CONFIG_DIR'] = self.tmp.name + '/.claude-personal'
        self.assertEqual(models.main_agent('claude'), 'claude-per')

    def test_slot_and_release(self):
        class Fake:
            def __init__(self): self.calls = []
            def run(self, args):
                self.calls.append(args)
                if args[:2] == ['tab', 'list']: return {'result': {'tabs': [{'tab_id': 't', 'label': 'subs'}]}}
                if args[:2] == ['pane', 'list']: return {'result': {'panes': [{'pane_id': 'p1', 'tab_id': 't'}]}}
                if args[:2] == ['pane', 'process-info']: return {'result': {'process_info': {'foreground_processes': [{'name': 'bash'}]}}}
                return {}
        os.environ['HERDR_WORKSPACE_ID'] = 'wy'
        fake = Fake()
        self.assertEqual(crew_cli.run(crew_cli.parser_build().parse_args(['slot']), fake), 0)
        self.assertEqual(crew_cli.run(crew_cli.parser_build().parse_args(['release', 'p1']), fake), 0)
        self.assertIn(['pane', 'close', 'p1'], fake.calls)
        with self.assertRaises(ValueError): crew_cli.run(crew_cli.parser_build().parse_args(['release', 'p2']), fake)

    def write_local(self):
        # Windows PC 예: 회사=~/.claude-company, 개인=~/.claude(기본 claude)
        util.write_json(util.home() / 'local.json', {'agents': {
            'claude-co': {'command': 'claude', 'config_dir': '~/.claude-company', 'env': {'CLAUDE_CONFIG_DIR': '~/.claude-company'}},
            'claude-per': {'command': 'claude', 'config_dir': '~/.claude', 'env': {'CLAUDE_CONFIG_DIR': None}}}})

    def test_local_override_and_main(self):
        self.write_local()
        tiers = models.load_tiers()
        self.assertEqual(tiers['agents']['claude-co']['config_dir'], '~/.claude-company')
        self.assertEqual(tiers['agents']['claude-co']['kind'], 'claude')
        self.assertEqual(models.main_agent('claude', tiers), 'claude-per')
        os.environ['CLAUDE_CONFIG_DIR'] = os.path.join(self.tmp.name, '.claude-company')
        self.assertEqual(models.main_agent('claude', tiers), 'claude-co')
        self.assertEqual(models.main_agent('codex', tiers), 'codex')

    def test_shell_command(self):
        seed = models.load_tiers()['agents']
        self.assertEqual(backend.shell_command('posix', seed['claude-co'], 'sonnet'), 'HERDR_CREW_ROLE=sub env -u CLAUDE_CONFIG_DIR claude --model sonnet')
        self.assertEqual(backend.shell_command('posix', seed['claude-per'], 'haiku'), 'HERDR_CREW_ROLE=sub claude-per --model haiku')
        self.assertEqual(backend.shell_command('powershell', seed['claude-co'], 'sonnet'),
                         "$env:HERDR_CREW_ROLE='sub'; Remove-Item Env:CLAUDE_CONFIG_DIR -ErrorAction SilentlyContinue; & 'claude' '--model' 'sonnet'")
        self.write_local()
        local = models.load_tiers()['agents']
        company = str(Path(self.tmp.name) / '.claude-company')
        self.assertEqual(backend.shell_command('powershell', local['claude-co'], "it's"),
                         f"$env:HERDR_CREW_ROLE='sub'; $env:CLAUDE_CONFIG_DIR='{company}'; & 'claude' '--model' 'it''s'")
        self.assertEqual(backend.shell_command('cmd', local['claude-per'], 'sonnet'), 'set "HERDR_CREW_ROLE=sub" && set "CLAUDE_CONFIG_DIR=" && claude --model sonnet')
        import shlex
        self.assertEqual(shlex.split(backend.shell_command('posix', local['claude-co'], 'sonnet')),
                         ['HERDR_CREW_ROLE=sub', 'env', 'CLAUDE_CONFIG_DIR=' + company, 'claude', '--model', 'sonnet'])

    def test_opencode_gets_standalone_only_when_it_has_the_option(self):
        class Fake:
            def __init__(self): self.calls = []
            def run(self, args):
                self.calls.append(args)
                return {}
        tiers = {'agents': {'opencode': {'kind': 'opencode', 'interactive_models': ['m']}}}
        for has, tail in ((True, ['--', '--standalone']), (False, ['--pane', 'p1'])):
            fake = Fake()
            with patch.object(backend, 'opencode_has_standalone', return_value=has):
                backend.launch_agent(fake, tiers, 'opencode', 'm', 'p1', name='n')
            self.assertEqual(fake.calls[0][-2:], tail)
        for text, expected in (('  --standalone  run alone', True), ('  --port', False)):
            done = lambda *args, **kwargs: proc.CompletedProcess(args, 0, '', text)
            self.assertEqual(backend.opencode_has_standalone(done), expected)

        def missing(*args, **kwargs):
            raise OSError('no opencode')
        self.assertFalse(backend.opencode_has_standalone(missing))

    def test_pane_shell_and_launch_powershell(self):
        class Fake:
            def __init__(self, name): self.name, self.calls = name, []
            def run(self, args):
                self.calls.append(args)
                if args[:2] == ['pane', 'process-info']:
                    return {'result': {'process_info': {'foreground_processes': [{'name': self.name}]}}} if self.name else {}
                return {}
        for name, expected in [('powershell.exe', 'powershell'), ('C:\\Windows\\pwsh.exe', 'powershell'), ('cmd.exe', 'cmd'), ('zsh', 'posix')]:
            self.assertEqual(backend.pane_shell(Fake(name), 'p1'), expected)
        self.assertEqual(backend.pane_shell(Fake(None), 'p1'), 'powershell' if os.name == 'nt' else 'posix')
        self.assertIn(util.process_name('C:\\x\\PowerShell.EXE'), backend.SHELLS)
        os.environ['HERDR_WORKSPACE_ID'] = 'wy'
        fake = Fake('powershell.exe')
        self.assertEqual(crew_cli.run(crew_cli.parser_build().parse_args(['launch', 'claude-per', 'sonnet', '--pane', 'p1']), fake), 0)
        call = next(c for c in fake.calls if c[:2] == ['pane', 'run'])
        self.assertEqual(call[-1], "$env:HERDR_CREW_ROLE='sub'; & 'claude-per' '--model' 'sonnet'")

    def test_hud_usage(self):
        current = self.now
        ms = lambda t: t.timestamp() * 1000
        cache = {'ok': True, 'fetchedAt': ms(current - dt.timedelta(minutes=5)), 'data': {
            'five_hour': {'utilization': 96, 'resets_at': '2026-01-01T03:00:00+00:00'},
            'seven_day': {'utilization': 28, 'resets_at': '2026-01-05T00:00:00+00:00'},
            'seven_day_opus': {'utilization': 97, 'resets_at': '2026-01-05T00:00:00+00:00'}, 'seven_day_sonnet': None,
            'limits': [{'group': 'weekly', 'percent': 99, 'resets_at': '2026-01-05T00:00:00+00:00', 'scope': {'model': {'display_name': 'Fable 5'}}},
                       {'group': 'session', 'percent': 50, 'scope': None}]}}
        usage = models.hud_usage(cache, current)
        self.assertEqual((usage['five'], usage['week'], usage['source']), (96, 28, 'hud cache'))
        self.assertEqual(usage['scoped'], {'opus': 97, 'fable': 99})
        self.assertFalse(usage['stale_cache'])
        config_dir = Path(self.tmp.name) / '.claude-company'
        hud = models.hud_cache_path(config_dir)
        self.assertEqual(hud.parent, Path(self.tmp.name) / '.hud' / 'cache')
        util.write_json(hud, dict(cache, fetchedAt=util.now().timestamp() * 1000))
        omc = config_dir / 'plugins/oh-my-claudecode/.usage-cache-anthropic.json'
        util.write_json(omc, {'timestamp': (util.now().timestamp() - 3600) * 1000, 'data': {'fiveHourPercent': 1, 'weeklyPercent': 1}})
        self.assertEqual(models.claude_dir_usage(config_dir)['source'], 'hud cache')
        util.write_json(omc, {'timestamp': util.now().timestamp() * 1000 + 1000, 'data': {'fiveHourPercent': 1, 'weeklyPercent': 1}})
        self.assertEqual(models.claude_dir_usage(config_dir)['source'], 'claude cache')
        self.write_local()
        self.assertEqual(set(models.usages(models.load_tiers())) >= {'claude-co', 'claude-per', 'codex', 'agy'}, True)


if __name__ == '__main__':
    unittest.main()
