import support
import argparse
from contextlib import redirect_stderr, redirect_stdout
import io
import json
import os
from pathlib import Path
import shutil
import stat
import unittest
from unittest.mock import Mock, patch

import ask
import commands_ask
import commands_contract
import commands_policy
import compact_runner
import history
import needle_cli


class CatalogGrammar(unittest.TestCase):
    def test_ask_uses_the_catalog_only_for_a_whole_canonical_action(self):
        for request, kind, args in (
                ('open the weather app', 'launch', {'app': 'kilix-weather'}),
                ('launch character map', 'launch', {'app': 'kilix-character-map'}),
                ('play minesweeper', 'launch', {'app': 'minesweeper'}),
                ('open the voice settings', 'settings', {'section': 'voice'}),
                ('hide the clock', 'show', {'item': 'clock', 'on': False})):
            with self.subTest(request=request), patch('apps_kilix._ready', return_value=True), \
                    patch('apps_kilix.perform') as perform, patch.object(compact_runner, 'run') as run, \
                    patch.object(commands_ask.Session, 'decide', side_effect=AssertionError('model')), \
                    redirect_stdout(io.StringIO()) as output:
                self.assertEqual(ask.main(['--commands-backend', 'lfm2', '--plan', '--job', 'apps',
                                           '--json', request]), 0)
                item, = json.loads(output.getvalue())['items']
                self.assertEqual((item['kind'], item['args'], item['outcome']), (kind, args, 'would'))
                run.assert_not_called()
                perform.assert_not_called()

    def test_extra_words_and_a_second_action_never_become_one_launch(self):
        catalog = commands_ask.Catalog()
        for text in ('open the weather app if installed', 'open the weather app after noon',
                     'launch character map or the calculator', 'open the text editor with X.pdf',
                     'open the voice settings as a preview', 'where are my voice settings?',
                     'open the weather app and', 'open solitaire and launch character map',
                     'hide the clock and erase the logs', 'open the weather app?'):
            with self.subTest(text=text):
                self.assertEqual(catalog.complete(text)['function_calls'], [])

    def test_a_new_tab_keeps_compact_readiness_checks(self):
        self.assertEqual(commands_contract.exact_calls('open notepad in a new tab'),
                         [{'name': 'open_app', 'arguments': {'app': 'kilix-notepad'}}])


class AskCommands(unittest.TestCase):
    def test_system_refusal_names_the_selected_command_model_without_loading_it(self):
        question = 'how much free disk space do I have'
        for backend in ('grammar', 'lfm2', 'lfm3', 'needle3'):
            with self.subTest(backend=backend), patch.object(commands_ask.Session, 'decide',
                    side_effect=AssertionError('a system refusal needs no command model')), \
                    redirect_stdout(io.StringIO()) as output:
                self.assertEqual(ask.main(['--commands-backend', backend, '--job', 'system',
                                           '--json', question]), 1)
            record = json.loads(output.getvalue())
            self.assertEqual(record['decision'], 'clarify')
            expected = 'grammar only' if backend == 'grammar' else f'system grammar ({backend} selected for commands)'
            self.assertEqual(record['query_source'], expected)

    def test_default_cli_uses_lfm_when_a_model_proposal_is_requested(self):
        runtime = Mock()
        runtime.__enter__ = Mock(return_value=runtime)
        runtime.__exit__ = Mock(return_value=False)
        runtime.decide.return_value = {'calls': commands_contract.exact_calls('open calculator')}
        plan = {'status': 0, 'items': [{'outcome': 'would', 'step': {'kind': 'app'}}]}
        for setting in (None, ''):
            with self.subTest(setting=setting), patch.dict(os.environ), \
                    patch('commands_selection.installed', return_value=True), \
                    patch('commands_selection.preference_path', return_value=Path('/nonexistent/kilix-ask/ask.json')), \
                    patch('commands_runtime.Runtime', return_value=runtime) as factory, \
                    patch.object(compact_runner, 'run', return_value=plan), \
                    redirect_stdout(io.StringIO()):
                if setting is None:
                    os.environ.pop('KILIX_ASK_COMMANDS_BACKEND', None)
                else:
                    os.environ['KILIX_ASK_COMMANDS_BACKEND'] = setting
                self.assertEqual(ask.main(['--commands-model-only', '--plan', 'open calculator']), 0)
                factory.assert_called_once_with(None, None, manifest=None, backend='lfm2')

    def test_default_cli_without_the_installed_model_loads_none(self):
        plan = {'status': 0, 'items': [{'outcome': 'would', 'step': {'kind': 'app'}}]}
        with patch.dict(os.environ, {'KILIX_ASK_COMMANDS_BACKEND': ''}), \
                patch('commands_selection.installed', return_value=False), \
                patch('commands_selection.preference_path', return_value=Path('/nonexistent/kilix-ask/ask.json')), \
                patch('commands_runtime.Runtime') as factory, \
                patch.object(compact_runner, 'run', return_value=plan), \
                redirect_stdout(io.StringIO()):
            self.assertEqual(ask.main(['--plan', 'open calculator']), 0)
            # Measuring model proposals needs a model; the stand-in grammar has none.
            with redirect_stderr(io.StringIO()) as error, self.assertRaises(SystemExit) as refused:
                ask.main(['--commands-model-only', '--plan', 'open calculator'])
            self.assertEqual(refused.exception.code, 2)
            self.assertIn('--commands-model-only needs', error.getvalue())
            factory.assert_not_called()

    def test_grammar_override_keeps_model_loading_disabled(self):
        plan = {'status': 0, 'items': [{'outcome': 'would', 'step': {'kind': 'app'}}]}
        for options, setting in (([], 'grammar'), (['--commands-backend', 'grammar'], 'lfm2')):
            with self.subTest(options=options), patch.dict(os.environ, {'KILIX_ASK_COMMANDS_BACKEND': setting}), \
                    patch('commands_runtime.Runtime') as factory, \
                    patch.object(compact_runner, 'run', return_value=plan), \
                    redirect_stdout(io.StringIO()):
                self.assertEqual(ask.main([*options, '--plan', 'open calculator']), 0)
                factory.assert_not_called()

    def jobs(self, session):
        engine = Mock(side_effect=AssertionError('legacy model must not be loaded'))
        return ask.Jobs(engine, engine, confirm=lambda _q: False, agent=True, commands=session)

    def test_mixed_whole_request_uses_one_ordered_command_plan(self):
        text = 'open calculator then start codex here'
        calls = commands_contract.exact_calls(text)
        planned = {'status': 0, 'items': [{'outcome': 'would', 'step': {'kind': 'app'}}]}
        session = commands_ask.Session(operation_id='same-intent')
        with patch.object(ask.router, 'route', side_effect=AssertionError('no partial routes')), \
                patch.object(compact_runner, 'run', return_value=planned) as run:
            result = ask.ask(text, self.jobs(session), act=False)
        self.assertEqual(result['calls'], calls)
        self.assertEqual(result['route']['job'], 'commands')
        self.assertTrue(run.call_args.kwargs['dry_run'])
        self.assertEqual(run.call_args.kwargs['operation_id'], 'same-intent')

    def test_plan_and_act_reuse_proposal_and_operation_id(self):
        text = 'open calculator'
        provider = Mock()
        provider.return_value.decide.return_value = {'calls': commands_contract.exact_calls(text)}
        session = commands_ask.Session('lfm2', provider=provider, model_only=True)
        record = {'status': 0, 'plan_id': 'preview', 'items': [{'outcome': 'would', 'step': {'kind': 'app'}}]}
        jobs = self.jobs(session)
        with patch.object(compact_runner, 'run', return_value=record) as run:
            plan = ask.ask(text, jobs, act=False)
            result = ask.ask(text, jobs, act=True, assume_yes=True,
                             route=ask.router.Route(0, 'commands'))
        provider.return_value.decide.assert_called_once_with(text)
        self.assertEqual(plan['operation_id'], result['operation_id'])
        self.assertEqual(run.call_count, 2)
        self.assertEqual(run.call_args.kwargs['expected_plan'], plan['plan_id'])
        self.assertNotIn('dry_run', run.call_args.kwargs)

    def test_a_labelled_request_reaches_admission_without_its_label(self):
        # The clarification hint's own form; the label once reached admission and
        # every proposal for it was refused as having no supported reading.
        text = 'agents: start codex in /w with model gpt-6.1-sol'
        wanted = [{'name': 'start_codex', 'arguments': {'directory': '/w', 'model': 'gpt-6.1-sol'}}]
        planned = {'status': 0, 'items': [{'outcome': 'would', 'step': {'kind': 'agent'}}]}
        for backend in ('grammar', 'lfm2'):
            provider = Mock()
            provider.return_value.decide.return_value = {'calls': wanted}
            session = commands_ask.Session(backend, provider=provider, model_only=backend == 'lfm2')
            with self.subTest(backend=backend), \
                    patch.object(ask.router, 'route', side_effect=AssertionError('routed')), \
                    patch.object(compact_runner, 'run', return_value=planned) as run:
                record = ask.ask(text, self.jobs(session), act=False)
            self.assertEqual(record['status'], 0)
            self.assertEqual(record['calls'], wanted)
            self.assertEqual(record['route']['job'], 'agents')
            self.assertEqual(run.call_args.args[0], 'start codex in /w with model gpt-6.1-sol')

    def test_labelled_and_job_requests_are_recorded_like_unlabelled_ones(self):
        # Every form below is answered by the command session, which writes no
        # history itself; ask records each once, as it records the unlabelled one.
        shutil.rmtree(history.directory(), ignore_errors=True)
        self.addCleanup(shutil.rmtree, history.directory(), True)
        planned = {'status': 0, 'plan_id': 'preview', 'items': [{'outcome': 'would', 'step': {'kind': 'agent'}}]}
        path = history.directory() / 'requests.jsonl'

        def entries():
            return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []

        forms = (('start codex in /w', None), ('agents: start codex in /w', None),
                 ('start codex in /w', 'agents'), ('agents: start codex in /w', 'agents'))
        with patch.dict(os.environ), patch.object(compact_runner, 'run', return_value=planned):
            os.environ.pop('KILIX_NEEDLE_HISTORY', None)
            for text, job in forms:
                ask.ask(text, self.jobs(commands_ask.Session()), act=False, job=job)
            ask.ask('agents: start codex in /w', self.jobs(commands_ask.Session()), act=True,
                    assume_yes=True, route=ask.router.Route('forced', 'agents'))
            recorded = entries()
            os.environ['KILIX_NEEDLE_HISTORY'] = '0'
            ask.ask('agents: start codex in /w', self.jobs(commands_ask.Session()), act=False)
        self.assertEqual(entries(), recorded)       # the same switch turns it off
        self.assertEqual([e['request'] for e in recorded],
                         [text for text, _job in forms] + ['agents: start codex in /w'])
        self.assertEqual([e.get('checked') for e in recorded],
                         [None, 'start codex in /w', None, 'start codex in /w', 'start codex in /w'])
        self.assertEqual([e['route'] for e in recorded], [
            {'stage': 0, 'job': 'commands'},
            {'stage': 'forced', 'job': 'agents', 'note': 'the request names the agents job'},
            {'stage': 'forced', 'job': 'agents'},
            {'stage': 'forced', 'job': 'agents', 'note': 'the request names the agents job'},
            {'stage': 'forced', 'job': 'agents'}])
        self.assertEqual([e['dry_run'] for e in recorded], [True] * 4 + [False])
        # Nothing the unlabelled entry does not hold: the same fields and values.
        keep = lambda e: {k: v for k, v in e.items() if k not in ('time', 'request', 'request_chars', 'checked', 'route', 'dry_run', 'ms')}
        self.assertEqual([keep(e) for e in recorded], [keep(recorded[0])] * 5)
        self.assertEqual((recorded[0]['job'], recorded[0]['engine'], recorded[0]['calls']),
                         ('ask', 'router', None))
        self.assertEqual(stat.S_IMODE(history.directory().stat().st_mode), 0o700)
        self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)

    def test_a_forced_job_the_command_session_does_not_answer_is_not_recorded_twice(self):
        # The legacy job's engine records its own request; ask adds nothing.
        jobs = self.jobs(commands_ask.Session())
        with patch.object(needle_cli, 'run_request', return_value={'status': 1, 'items': []}), \
                patch.object(history, 'record') as record:
            jobs.engine = Mock(return_value=commands_ask.NoProposal())
            ask.ask('close the left pane', jobs, act=False, job='panes')
        record.assert_not_called()

    def test_wrong_model_proposal_never_substitutes_grammar_or_reaches_host(self):
        provider = Mock()
        provider.return_value.decide.return_value = {
            'calls': commands_contract.exact_calls('open notepad')}
        session = commands_ask.Session('needle3', provider=provider, model_only=True)
        with patch.object(compact_runner, 'run') as run:
            record = ask.ask('open calculator', self.jobs(session), act=True, assume_yes=True)
        self.assertEqual(record['status'], 1)
        self.assertEqual(record['interpretation'], 'needle3')
        run.assert_not_called()

    def test_no_partial_request_or_runtime_error_reaches_host(self):
        for reply in ({'calls': []}, {'type': 'error', 'calls': []}):
            with self.subTest(reply=reply), patch.object(compact_runner, 'run') as run:
                provider = Mock()
                provider.return_value.decide.return_value = reply
                session = commands_ask.Session('lfm2', provider=provider)
                if reply.get('type'):
                    with self.assertRaises(commands_policy.ProposalError):
                        session.run('open calculator and erase files', dry_run=False, assume_yes=True)
                else:
                    result = session.run('open calculator and erase files', dry_run=False, assume_yes=True)
                    self.assertEqual(result['status'], 1)
                run.assert_not_called()

    def test_consent_is_required_before_executing_the_preflighted_batch(self):
        session = commands_ask.Session()
        record = {'status': 0, 'items': [{'outcome': 'would', 'step': {'kind': 'app'}}]}
        with patch.object(compact_runner, 'run', return_value=record) as run:
            refused = ask.ask('open calculator', self.jobs(session), act=True)
        self.assertEqual(refused['status'], 1)
        self.assertEqual(refused['items'][0]['outcome'], 'declined')
        self.assertTrue(run.call_args.kwargs['dry_run'])
        run.assert_called_once()

    def test_shared_mode_never_loads_a_legacy_generative_model(self):
        args = argparse.Namespace(commands_backend='grammar', commands_candidate=None,
                                  commands_bundle=None, commands_model_only=False,
                                  operation_id=None, agent=True, root=None)
        jobs, stack = ask.cli_jobs(args, interactive=False)
        with stack, patch.object(needle_cli, 'open_runtime', side_effect=AssertionError('model loaded')):
            for job in ask.router.RUNS:
                engine = jobs.engine(job)
                self.assertEqual(engine.complete('unknown request')['function_calls'], [])

    def test_explicit_job_does_not_route_a_different_command_job(self):
        jobs = self.jobs(commands_ask.Session())
        with patch.object(needle_cli, 'run_request', return_value={'status': 1, 'items': []}), \
                patch.object(compact_runner, 'run') as run:
            jobs.engine = Mock(return_value=commands_ask.NoProposal())
            result = ask.ask('open calculator', jobs, act=False, job='panes')
        self.assertEqual(result['route']['job'], 'panes')
        run.assert_not_called()

    def test_cli_jobs_pass_explicit_manifest_into_forced_lfm_provider(self):
        args = argparse.Namespace(commands_backend='lfm2', commands_candidate=None,
                                  commands_bundle='/fixture/bundle', commands_manifest='/fixture/model.json',
                                  commands_model_only=True, operation_id=None, agent=True, root=None)
        runtime = Mock()
        runtime.__enter__ = Mock(return_value=runtime)
        runtime.__exit__ = Mock(return_value=False)
        runtime.decide.return_value = {'calls': []}
        with patch('commands_runtime.Runtime', return_value=runtime) as factory:
            jobs, stack = ask.cli_jobs(args, interactive=False)
            with stack:
                result = jobs.commands.run('No action is requested.', dry_run=True)
        self.assertEqual(result['interpretation'], 'lfm2')
        self.assertEqual(result['items'], [])
        factory.assert_called_once_with('/fixture/bundle', None, manifest='/fixture/model.json', backend='lfm2')
        runtime.__exit__.assert_called_once()

    def test_forced_job_cannot_bypass_common_validation_or_run_a_partial_batch(self):
        jobs = self.jobs(commands_ask.Session())
        for text in ('start codex with model gpt-other',
                     'start codex then open calculator'):
            with self.subTest(text=text), patch.object(compact_runner, 'run') as run:
                result = ask.ask(text, jobs, act=True, assume_yes=True, job='agents')
                self.assertEqual(result['status'], 1)
                run.assert_not_called()

    def test_invalid_explicit_retry_id_never_becomes_a_new_operation(self):
        for operation_id in ('', '../other', 'a'*49):
            with self.subTest(operation_id=operation_id), self.assertRaises(compact_runner.WorkflowError):
                commands_ask.Session(operation_id=operation_id)

    def test_mismatched_backend_options_refuse_before_loading(self):
        for options in (['--commands-backend', 'grammar', '--commands-model-only'],
                        ['--operation-id', ''],
                        ['--commands-backend', 'lfm2', '--commands-candidate', 'candidate.json'],
                        ['--commands-backend', 'needle3', '--commands-bundle', '/fixture'],
                        ['--commands-manifest', 'model.json'],
                        ['--commands-backend', 'lfm2', '--commands-manifest', 'model.json'],
                        ['--commands-backend', 'needle3', '--commands-bundle', '/fixture',
                         '--commands-manifest', 'model.json']):
            with self.subTest(options=options), patch.object(ask, 'cli_jobs') as jobs, \
                    redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as stopped:
                ask.main([*options, 'open calculator'])
            self.assertEqual(stopped.exception.code, 2)
            jobs.assert_not_called()


if __name__ == '__main__':
    unittest.main()
