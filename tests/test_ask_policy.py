"""Execution authority comes from the effect, reading and resolved identity."""
import unittest
from unittest.mock import patch

import support
import ask_policy as policy


class Policy(unittest.TestCase):
    def test_complete_unique_single_actions(self):
        expected = {'list_panes', 'list_tabs', 'file_query', 'system_query', 'control_status',
                    'open_file', 'launch', 'settings', 'wait', 'tell', 'agent', 'open_pane',
                    'open_tab', 'go_to_pane', 'go_to_tab', 'resize_pane', 'rename_pane',
                    'rename_tab', 'arrange_panes', 'tmux_list', 'tmux_read', 'tmux_new',
                    'tmux_rename'}
        self.assertEqual({k for k, v in policy.EFFECTS.items() if v != policy.CONFIRM}, expected)
        for kind in sorted(expected):
            with self.subTest(kind=kind):
                self.assertTrue(policy.automatic(kind, exact=True, unique=True))
                self.assertFalse(policy.automatic(kind, exact=False, unique=True))
                self.assertFalse(policy.automatic(kind, exact=True, unique=False))
                self.assertFalse(policy.automatic(kind, exact=True, unique=True, count=2))

    def test_unknown_or_stronger_effects_always_need_consent(self):
        for kind in ('program', 'run_in_pane', 'close_tab', 'close_pane', 'kill', 'delete',
                     'overwrite', 'remove', 'install', 'service', 'power', 'control_change',
                     'show', 'game', 'pane_stat', 'subagent', 'resume', 'agent_trust',
                     'tmux_send', 'tmux_type', 'tmux_key', 'tmux_close', 'other', ''):
            with self.subTest(kind=kind):
                self.assertFalse(policy.automatic(kind, exact=True, unique=True))

    def test_always_and_invalid_settings_are_conservative(self):
        for mode in ('always', 'ALWAYS', '', 'disabled', 'typo'):
            with self.subTest(mode=mode), patch.dict('os.environ', {'KILIX_ASK_CONFIRM': mode}):
                for kind in ('list_tabs', 'agent', 'open_file', 'rename_pane', 'wait'):
                    self.assertFalse(policy.automatic(kind, exact=True, unique=True))


class AgentPlanWords(unittest.TestCase):
    """An agent's message keeps its last words. Plan and act are separate there."""
    KEPT = ('tell codex in /tmp: review the migration, plan only',
            'tell codex in /tmp: run make --dry-run',
            'tell codex in /tmp: outline the change; plan',
            'tell codex in /tmp: outline the change (preview)',
            'tell pane 8 to run make --dry-run',
            'start codex in /tmp with task: sketch it, plan only')

    def test_an_agent_payload_is_not_shortened(self):
        for text in self.KEPT:
            with self.subTest(text=text):
                self.assertEqual(policy.preview(text, agent=True), (text, False))

    def test_a_person_still_gets_a_plan(self):
        for text in self.KEPT[:2]:
            with self.subTest(text=text):
                self.assertTrue(policy.preview(text)[1])

    def test_an_agent_can_still_ask_for_a_plan(self):
        for text, body in (('close tab 2 --dry-run', 'close tab 2'),
                           ('close tab 2, plan only', 'close tab 2'),
                           ('preview: tell codex in /tmp: run make', 'tell codex in /tmp: run make'),
                           ('tell codex in /tmp: "run make", plan only', 'tell codex in /tmp: "run make"')):
            with self.subTest(text=text):
                self.assertEqual(policy.preview(text, agent=True), (body, True))

    def test_the_whole_message_reaches_the_agents_job(self):
        import ask
        import needle_cli
        for text in self.KEPT[:4]:
            with self.subTest(text=text), patch('agents_kilix.perform', return_value=[]) as perform, \
                    patch('builtins.print'):
                needle_cli.handle(None, text, agent=True, job='agents')
                self.assertFalse(perform.call_args.kwargs['dry_run'])
                self.assertEqual(perform.call_args.args[0][0].args['text'], text.split(': ', 1)[1])
            with self.subTest(route=text), patch('agents_kilix.perform', return_value=[]) as perform:
                jobs = ask.Jobs(lambda _: None, None, confirm=needle_cli._never, agent=True, agents_cwd='/tmp')
                ask.ask(text, jobs, act=True, job='agents')
                self.assertFalse(perform.call_args.kwargs['dry_run'])
                self.assertEqual(perform.call_args.args[0][0].args['text'], text.split(': ', 1)[1])


class HumanPanes(unittest.TestCase):
    def exercise(self, text, *, answer=False, data=None):
        from contextlib import redirect_stdout
        from io import StringIO
        import ask
        import commands_ask
        jobs = ask.Jobs(lambda _: commands_ask.NoProposal(), None, confirm=self.fail, agent=False)
        with support.FakeKilix(data or support.desktop()) as fake, \
                patch.dict('os.environ', {'KITTY_WINDOW_ID': '300'}), \
                patch.object(ask, '_yes', return_value=answer) as asked, redirect_stdout(StringIO()) as out:
            status = ask.interactive(text, jobs)
            return status, asked.call_count, fake.calls(), out.getvalue()

    def test_one_bound_change_runs_once_and_says_how_to_reverse_it(self):
        commands = (
            ('split right', 'launch', 'Close the new pane'),
            ('open a new tab', 'launch', 'Close the new tab'),
            ('focus pane 200', 'focus-window', 'focus pane 300'),
            ('go to tab 2', 'focus-tab', 'focus pane 300'),
            ('rename this tab to Test', 'set-tab-title', "rename tab id 30 to 'shell'"),
            ('rename this pane to Build', 'set-window-title', "rename pane id 300 to 'needle'"),
            ('make this pane taller by 5', 'resize-window', 'shorter by 5'),
            ('arrange the panes in a grid', 'goto-layout', 'set the layout to splits'),
        )
        for request, command, undo in commands:
            data = support.desktop()
            data[0]['tabs'][2]['layout'] = 'splits'
            with self.subTest(request=request):
                status, asked, calls, output = self.exercise(request, data=data)
                self.assertEqual((status, asked, len(calls)), (0, 0, 1), output)
                self.assertEqual(calls[0][0][0], command)
                self.assertIn(undo, output)
                self.assertNotIn('would ', output)

    def test_unverified_close_program_and_ambiguous_focus_wait_for_a_person(self):
        data = support.desktop()
        data[0]['tabs'][2]['windows'][1]['title'] = 'Build tools'
        data[0]['tabs'][1]['windows'][1]['title'] = 'Notes'
        for text in ('close pane 301', 'close tab 2', 'split right and run bash',
                     'focus the build pane', 'focus pane named notes'):
            with self.subTest(text=text):
                self.assertEqual(self.exercise(text, data=data)[:3], (1, 1, []))

    def test_explicit_title_cannot_select_a_program_or_a_word_of_a_title(self):
        data = support.desktop()
        data[0]['tabs'][1]['title'] = 'work tools'
        data[0]['tabs'][2]['windows'][1]['title'] = 'build jobs'
        for text in ('focus pane named vim', 'focus pane "vim"', 'close the pane titled vim',
                     'focus pane called build', 'type "ls" into pane titled build',
                     'go to tab named work'):
            with self.subTest(text=text):
                result = self.exercise(text, answer=True, data=data)
                self.assertEqual(result[:3], (1, 0, []), result[-1])
        status, asked, calls, output = self.exercise('focus the vim pane', data=data)
        self.assertEqual((status, asked), (0, 0), output)
        self.assertIn('--match=id:200', calls[0][0])
        data[0]['tabs'][2]['windows'][1]['title'] = 'ViM'
        status, asked, calls, output = self.exercise('focus pane titled vim', data=data)
        self.assertEqual((status, asked), (0, 0), output)
        self.assertIn('--match=id:301', calls[0][0])

    def test_approval_cannot_follow_another_tab_into_the_same_position(self):
        import ask
        import commands_ask
        import kilix
        first, changed = support.desktop(), support.desktop()
        changed[0]['tabs'][1]['id'] = 91  # same title, same order and pane count
        jobs = ask.Jobs(lambda _: commands_ask.NoProposal(), None, confirm=self.fail, agent=False)
        with patch.object(kilix, 'snapshot', side_effect=[kilix.Tree(first), kilix.Tree(changed)]), \
                patch.object(kilix, 'perform') as perform, patch.object(ask, '_yes', return_value=True), \
                patch('builtins.print'):
            self.assertEqual(ask.interactive('close tab 2', jobs), 1)
            perform.assert_not_called()

    def test_a_changing_title_or_another_pane_does_not_cancel_the_review(self):
        import copy
        import ask
        import commands_ask
        import kilix

        def retitled(data):
            for tab in data[0]['tabs']:
                tab['title'] = '* ' + str(tab.get('title'))
                for pane in tab['windows']:
                    pane['title'] = '* ' + str(pane.get('title'))

        def another_pane(data):
            pane = copy.deepcopy(data[0]['tabs'][0]['windows'][0])
            pane.update(id=9001, pid=90010)
            data[0]['tabs'][0]['windows'].append(pane)

        for text, asks in (('close pane 301', True), ('close tab 2', True), ('go to pane 200', False),
                           ('go to tab 2', False), ('rename tab 2 to Mint', False),
                           ('make pane 301 wider by 5', False)):
            for change in (retitled, another_pane):
                with self.subTest(text=text, change=change.__name__):
                    first, changed = support.desktop(), support.desktop()
                    for data in (first, changed):
                        data[0]['tabs'][2]['windows'][1]['columns'] = 80
                    change(changed)
                    jobs = ask.Jobs(lambda _: commands_ask.NoProposal(), None, confirm=self.fail, agent=False)
                    with patch.object(kilix, 'snapshot', side_effect=[kilix.Tree(first), kilix.Tree(changed)]), \
                            patch.object(kilix, 'perform', return_value=None) as perform, \
                            patch.object(ask, '_yes', return_value=True) as asked, patch('builtins.print'):
                        self.assertEqual(ask.interactive(text, jobs), 0)
                        self.assertEqual((perform.call_count, asked.call_count), (1, int(asks)))

    def test_a_new_pane_in_the_tab_to_close_needs_a_fresh_review(self):
        import copy
        import ask
        import commands_ask
        import kilix
        first, changed = support.desktop(), support.desktop()
        pane = copy.deepcopy(changed[0]['tabs'][1]['windows'][0])
        pane.update(id=9001, pid=90010)
        changed[0]['tabs'][1]['windows'].append(pane)
        jobs = ask.Jobs(lambda _: commands_ask.NoProposal(), None, confirm=self.fail, agent=False)
        with patch.object(kilix, 'snapshot', side_effect=[kilix.Tree(first), kilix.Tree(changed)]), \
                patch.object(kilix, 'perform') as perform, patch.object(ask, '_yes', return_value=True), \
                patch('builtins.print'):
            self.assertEqual(ask.interactive('close tab 2', jobs), 1)
            perform.assert_not_called()

    def test_a_title_must_match_including_spaces_inside_the_quotes(self):
        data = support.desktop()
        data[0]['tabs'][1]['windows'][0]['title'] = 'editor '
        data[0]['tabs'][1]['title'] = ' work'
        for text in ('focus pane named "Editor"', 'focus tab titled work'):
            with self.subTest(text=text):
                self.assertEqual(self.exercise(text, data=data, answer=True)[:3], (1, 0, []))
        for text in ('focus pane named “EDITOR”', 'focus tab called ‘work’', 'rename this pane to “Mint”'):
            with self.subTest(text=text):
                status, questions, calls, output = self.exercise(text)
                self.assertEqual((status, questions, len(calls)), (0, 0, 1), output)

    def test_auto_focus_rechecks_the_pane_identity(self):
        import ask
        import commands_ask
        import kilix
        first, changed = support.desktop(), support.desktop()
        changed[0]['tabs'][1]['windows'][0]['pid'] += 1
        jobs = ask.Jobs(lambda _: commands_ask.NoProposal(), None, confirm=self.fail, agent=False)
        with patch.object(kilix, 'snapshot', side_effect=[kilix.Tree(first), kilix.Tree(changed)]), \
                patch.object(kilix, 'perform') as perform, patch.object(ask, '_yes', side_effect=self.fail), \
                patch('builtins.print'):
            self.assertEqual(ask.interactive('focus pane 200', jobs), 1)
            perform.assert_not_called()

    def test_duplicate_pane_ids_cannot_be_selected(self):
        data = support.desktop()
        data[0]['tabs'][0]['windows'][0]['id'] = 200
        self.assertEqual(self.exercise('go to pane 200', data=data)[:3], (1, 0, []))

    @patch.dict('os.environ', {'KILIX_ASK_CONFIRM': 'always'})
    def test_restore_asking_even_for_reads_and_current_targets(self):
        for request in ('list tabs', 'show pane 301', 'split right', 'rename this pane to Birch'):
            with self.subTest(request=request):
                self.assertEqual(self.exercise(request)[:3], (1, 1, []))
                status, questions, calls, _output = self.exercise(request, answer=True)
                self.assertEqual((status, questions), (0, 1))
                self.assertEqual(len(calls), 0 if request.startswith(('list', 'show')) else 1)

    def test_a_combined_inventory_respects_both_read_policies(self):
        for guarded, allowed in (('tabs', 'panes'), ('panes', 'tabs')):
            with self.subTest(guarded=guarded), patch.dict(policy.EFFECTS, {'list_' + guarded: policy.CONFIRM}):
                self.assertEqual(self.exercise('list ' + allowed)[:3], (0, 0, []))
                for text in ('show ' + guarded, 'list tabs and panes', 'list panes and tabs'):
                    with patch('kilix.snapshot', side_effect=self.fail):
                        self.assertEqual(self.exercise(text)[:3], (1, 1, []))
                    self.assertEqual(self.exercise(text, answer=True)[:3], (0, 1, []))


class HumanApps(unittest.TestCase):
    def exercise(self, text, *, answer=False, ready=True):
        from contextlib import redirect_stdout
        from io import StringIO
        import ask
        import commands_ask
        jobs = ask.Jobs(lambda _: commands_ask.NoProposal(), None, confirm=self.fail, agent=False)
        with patch('apps_kilix._ready', side_effect=ready if isinstance(ready, list) else None,
                   return_value=ready), patch('apps_kilix.perform') as perform, \
                patch('app_controls_backend.perform', return_value={}) as control, \
                patch.object(ask, '_yes', return_value=answer) as asked, redirect_stdout(StringIO()) as out:
            status = ask.interactive('apps: ' + text, jobs)
            return status, asked.call_count, perform, control, out.getvalue()

    def test_open_installed_catalog_entry_and_settings_screen(self):
        for text in ('open the weather app', 'play minesweeper', 'open the voice settings'):
            with self.subTest(text=text):
                status, questions, perform, _control, output = self.exercise(text)
                self.assertEqual((status, questions), (0, 0), output)
                self.assertIn('Close the new tab', output)
                self.assertEqual(perform.call_count, 1)
                self.assertFalse(perform.call_args.kwargs['install'])

    def test_only_personal_install_confirmation_counts(self):
        import needle_cli
        with patch('apps_kilix._ready', return_value=False), patch('apps_kilix.perform') as perform:
            record = needle_cli.run_apps_request(None, 'open the weather app',
                needle_cli.Options(human=True, assume_yes=True), lambda _: False)
            self.assertEqual(record['status'], 1)
            perform.assert_not_called()
        for answer in (False, True):
            status, questions, perform, _, output = self.exercise(
                'open the weather app', ready=False, answer=answer)
            self.assertIn('may install first', output)
            self.assertEqual((status, questions, perform.call_count), (int(not answer), 1, int(answer)))
            if answer:
                self.assertTrue(perform.call_args.kwargs['install'])

    def test_readiness_change_cannot_expand_or_replace_a_plan(self):
        for steps in ([True, False], [False, True]):
            status, _, perform, _, output = self.exercise('open the weather app', ready=steps, answer=True)
            self.assertEqual(status, 1, output)
            self.assertIn('changed', output)
            perform.assert_not_called()

    def test_model_alone_cannot_skip_the_question(self):
        import needle_cli
        import router
        text = 'open the weather app'
        with patch('apps_kilix._ready', return_value=True), patch('apps_kilix.perform') as perform:
            record = needle_cli.run_apps_calls(text, router.catalog_calls(text),
                needle_cli.Options(human=True, assume_yes=True), lambda _: False)
            self.assertEqual(record['status'], 1)
            perform.assert_not_called()

    def test_control_status_runs_but_mutations_wait(self):
        self.assertEqual(self.exercise('list audio devices')[:2], (0, 0))
        for text in ('set speech rate to 200 wpm', 'hide the clock'):
            for answer in (False, True):
                with self.subTest(text=text, answer=answer):
                    status, questions, app, control, output = self.exercise(text, answer=answer)
                    self.assertEqual((status, questions, app.call_count + control.call_count),
                                     (int(not answer), 1, int(answer)), output)

    def test_control_device_identity_checked_again_after_consent(self):
        import app_controls
        from app_controls_backend import Step
        text = 'mute microphone'
        steps = [Step(app_controls.parse(text), 'mute', device={'index': index}) for index in (2, 3)]
        with patch('app_controls_backend.prepare', side_effect=steps):
            status, questions, _, control, output = self.exercise(text, answer=True)
            self.assertEqual((status, questions), (1, 1), output)
            control.assert_not_called()

    @patch.dict('os.environ', {'KILIX_ASK_CONFIRM': 'always'})
    def test_ask_even_for_app_launch_and_status(self):
        for text in ('open the weather app', 'open the voice settings', 'list audio devices'):
            status, questions, app, control, _ = self.exercise(text)
            self.assertEqual((status, questions, app.call_count + control.call_count), (1, 1, 0))


class HumanQueries(unittest.TestCase):
    def exercise(self, request, *, answer=False):
        from contextlib import redirect_stdout
        from io import StringIO
        from subprocess import CompletedProcess
        import ask
        import commands_ask
        jobs = ask.Jobs(self.fail, commands_ask.NoProposal, confirm=self.fail, agent=False,
                        files_cwd='/example')
        reply = CompletedProcess([], 0, '{"complete": true, "results": []}')
        with patch('files_cli.subprocess.run', return_value=reply) as files, \
                patch('system_collect.Collector.collect', return_value={}) as system, \
                patch.object(ask, '_yes', return_value=answer) as asked, redirect_stdout(StringIO()) as out:
            result = ask.interactive(request, jobs)
            return result, asked.call_count, files.call_count, system.call_count, out.getvalue()

    def test_single_grammar_query_collects_once_and_preview_never_collects(self):
        for request, files, system in (('system: show memory', 0, 1),
                                        ('files: find pdf files in here', 1, 0),
                                        ('files: preview "small.txt" in here', 1, 0)):
            with self.subTest(request=request):
                result = self.exercise(request)
                self.assertEqual(result[:4], (0, 0, files, system), result[-1])
                result = self.exercise('plan ' + request, answer=True)
                self.assertEqual(result[:4], (0, 0, 0, 0), result[-1])

    def test_batch_queries_and_model_only_proposals(self):
        request = 'system: show memory and show disk space'
        result = self.exercise(request)
        self.assertEqual(result[:4], (1, 1, 0, 0), result[-1])
        self.assertEqual(self.exercise(request, answer=True)[:4], (0, 1, 0, 2))
        result = self.exercise('system: please list the processes eating memory lately', answer=True)
        self.assertEqual(result[1:4], (0, 0, 0), result[-1])

    @patch.dict('os.environ', {'KILIX_ASK_CONFIRM': 'always'})
    def test_always_can_decline_before_collection(self):
        for text in ('system: show memory', 'files: find pdf files in here'):
            with self.subTest(text=text):
                result = self.exercise(text)
                self.assertEqual(result[:4], (1, 1, 0, 0), result[-1])
                self.assertEqual(self.exercise(text, answer=True)[:2], (0, 1))

    def test_system_model_can_only_suggest_even_when_confirming(self):
        from unittest.mock import Mock
        import ask
        runtime = Mock(label='proposal')
        runtime.complete.return_value = {'function_calls': [
            {'name': 'processes', 'arguments': {'sort': 'memory'}}]}
        jobs = ask.Jobs(self.fail, lambda: runtime, confirm=self.fail, agent=False)
        with patch('system_collect.Collector.collect') as collect:
            record = jobs.run('system', 'please list the processes eating memory lately',
                              dry_run=False, assume_yes=True)
        self.assertEqual(record['items'][0]['outcome'], 'proposed')
        collect.assert_not_called()

    def test_changed_directory_needs_fresh_review(self):
        import ask
        jobs = ask.Jobs(self.fail, self.fail, confirm=self.fail, agent=False, files_cwd='/old')
        jobs.review = policy.Review()
        with patch('files_cli.subprocess.run') as run:
            text = 'find pdf files in here'
            self.assertEqual(jobs.run('files', text, dry_run=True)['status'], 0)
            jobs.files_cwd = '/new'
            self.assertEqual(jobs.run('files', text, dry_run=False, assume_yes=True)['status'], 1)
            run.assert_not_called()


class HumanLegacySessions(unittest.TestCase):
    def setUp(self):
        from pathlib import Path
        self.pane = {'pane_id': 42, 'coding_session': {'provider': 'codex', 'cwd': '/project',
                                                      'title': 'ci-watch', 'session_id': 'one'},
                     'activity': 'idle', 'broker': 'broker-42'}
        def fake(name, value):
            return self.enterContext(patch('agents_kilix.' + name, return_value=value))
        self.caller = fake('caller_info', (8, 'broker-8', '/project'))
        fake('resolve_dir', Path('/project'))
        fake('find_session', self.pane)
        fake('_listing', {'panes': [self.pane]})
        self.launch = fake('_listing_result', {'pane': {'pane_id': 43}})
        self.send = fake('_run', '')
        self.tmux = fake('subprocess.run', None)

    def exercise(self, text, *, answer=False, **options):
        from unittest.mock import Mock
        import needle_cli
        confirm = Mock(return_value=answer)
        record = needle_cli.run_agents_request(None, text, needle_cli.Options(human=True, **options),
                                               confirm, cwd='/project')
        return record, confirm

    def test_trust_resume_subagent_and_multiple_actions_wait(self):
        for text in ('start codex in /project', 'resume codex session 01a0dab8 in kilix',
                     'create a Codex sub-agent called Doc_2 in /work/src: Review tests',
                     'start codex in /project then wait for it to finish',
                     'wait for codex in kilix to ask me something, then tell it: yes'):
            with self.subTest(text=text):
                record, confirm = self.exercise(text, assume_yes=True)
                self.assertEqual(record['status'], 1)
                self.assertTrue(record['needs_confirmation'])
                self.assertEqual(confirm.call_count, 1)
                self.launch.assert_not_called()
                self.send.assert_not_called()
                self.tmux.assert_not_called()

    def test_failed_preflight_holds_even_the_first_launch(self):
        record, confirm = self.exercise('start codex in /project then tell it: run tests', answer=True)
        self.assertEqual(record['status'], 1)
        self.assertIn('idle', record['items'][1]['reason'])
        confirm.assert_not_called()
        self.launch.assert_not_called()

    def test_short_two_launch_request_needs_one_review_on_each_human_route(self):
        from pathlib import Path
        import ask
        import commands_ask
        self.enterContext(patch('agents_kilix.resolve_dir', side_effect=lambda d, **kw: Path(d)))
        text = 'start codex in /work and grok in /other: review'
        for answer in (False, True):
            for route in ('direct', 'agents: ', ''):
                with self.subTest(answer=answer, route=route):
                    self.launch.reset_mock()
                    if route == 'direct':
                        record, question = self.exercise(text, answer=answer, assume_yes=True)
                        status = record['status']
                        self.assertEqual(len(record['items']), 2)
                    else:
                        jobs = ask.Jobs(lambda _: commands_ask.NoProposal(), commands_ask.NoProposal,
                                        confirm=self.fail, agent=False, files_cwd='/project')
                        with patch.object(ask, '_yes', return_value=answer) as question, patch('builtins.print'):
                            status = ask.interactive(route + text, jobs)
                    question.assert_called_once()
                    self.assertEqual(status, int(not answer))
                    expected = [('codex', '/work'), ('grok', '/other')] if answer else []
                    submitted = [call.args[0] for call in self.launch.call_args_list]
                    self.assertEqual([(v[v.index('--agent') + 1], v[v.index('--cwd') + 1])
                                      for v in submitted], expected)

    def test_shows_elevated_effect_and_undo(self):
        record, confirm = self.exercise('start codex in /project', answer=True)
        self.assertIn('folder trust', confirm.call_args.args[0])
        self.assertIn('Close the new pane 43', record['items'][0]['undo'])
        self.assertEqual(self.launch.call_count, 1)

    def test_changed_launch_target_cannot_use_consent(self):
        self.caller.side_effect = [(8, 'original', None), (9, 'changed', None)]
        record, _ = self.exercise('start codex in /project', answer=True)
        self.assertEqual(record['status'], 1)
        self.launch.assert_not_called()

    def test_last_lookup_cannot_switch_an_approved_launch_to_another_caller(self):
        self.caller.side_effect = [(8, 'original', None)] * 2 + [(9, 'changed', None)]
        record, question = self.exercise('start codex in /project', answer=True)
        question.assert_called_once()
        self.assertEqual(record['status'], 1, record)
        self.launch.assert_not_called()

    def test_last_lookup_cannot_switch_an_approved_subagent_directory(self):
        from pathlib import Path
        text = 'create a Codex sub-agent called Doc_2 in /work/src: Review tests'
        with patch('agents_kilix.resolve_dir', side_effect=[Path('/a'), Path('/a'), Path('/b')]):
            record, question = self.exercise(text, answer=True)
        question.assert_called_once()
        self.assertEqual(record['status'], 1, record)
        self.tmux.assert_not_called()

    def test_direct_delivery_and_wait_stay_on_the_reviewed_session(self):
        for text in ('tell codex here: report tests', 'wait for codex here to finish',
                     'tell codex in pane 42 (ci-watch): report tests'):
            changed = dict(self.pane, coding_session=dict(self.pane['coding_session'], session_id='two'))
            snapshots = [{'panes': [p]} for p in (self.pane, changed, changed)]
            with self.subTest(text=text), patch('agents_kilix.find_session', side_effect=[self.pane, changed]), \
                    patch('agents_kilix._listing', side_effect=snapshots if 'pane' in text else snapshots[1:]):
                record, question = self.exercise(text, answer=True)
                self.assertEqual(record['status'], 1, record)
                self.assertIn('changed', record['items'][0]['reason'])
                question.assert_not_called()
                self.send.assert_not_called()

    def test_one_verified_message_or_wait(self):
        for text in ('tell codex in /project: run the tests', 'wait for codex in /project to finish'):
            record, confirm = self.exercise(text)
            self.assertEqual((record['status'], record['items'][0]['pane']), (0, 42))
            confirm.assert_not_called()
            self.assertTrue(self.send.called)
            self.send.reset_mock()
            with patch.dict('os.environ', {'KILIX_ASK_CONFIRM': 'always'}):
                record, confirm = self.exercise(text)
                self.assertEqual(record['status'], 1)
                confirm.assert_called_once()
                self.send.assert_not_called()

    def test_model_only_and_unresolved_sessions_never_auto_send(self):
        import needle_cli
        import agents
        import agents_kilix
        text = 'tell codex in /project: run the tests'
        record = needle_cli.run_agents_calls(text, agents.exact_calls(text),
            needle_cli.Options(human=True, assume_yes=True), confirm=lambda _: False)
        self.assertEqual(record['status'], 1)
        with patch('agents_kilix.find_session', side_effect=agents_kilix.AgentsError('ambiguous')):
            record, confirm = self.exercise(text, answer=True)
            self.assertEqual(record['status'], 1)
            confirm.assert_not_called()
        self.send.assert_not_called()

    def test_named_pane_has_the_same_checks_before_automatic_delivery(self):
        text = 'tell codex in pane 42 (ci-watch): report tests'
        for mismatch in ('ci-other', 'CI-watch', 'ci watch'):
            with self.subTest(label=mismatch):
                record, question = self.exercise(text.replace('ci-watch', mismatch), answer=True)
                self.assertEqual(record['status'], 1, record)
                self.send.assert_not_called()
                question.assert_not_called()
        with patch.dict('os.environ', {'KILIX_ASK_CONFIRM': 'always'}):
            record, question = self.exercise(text)
            question.assert_called_once()
            self.send.assert_not_called()
        record, question = self.exercise(text)
        question.assert_not_called()
        self.assertEqual(record['status'], 0, record)
        self.assertEqual(self.send.call_args_list[0].args[0],
                         ['agent-control', 'send', '42', '--expect-broker', 'broker-42',
                          '--text', 'report tests', '--submit'])

    def test_unread_tail_cannot_become_a_legacy_message_or_prompt(self):
        for head in ('tell codex here: ', 'start codex here with task '):
            for body in ('"ready" tomorrow', "'ready' twice", '“ready” if the build succeeds',
                         'ready; then delete the logs', 'ready and open calculator'):
                with self.subTest(head=head, body=body):
                    record, question = self.exercise(head + body, answer=True, assume_yes=True)
                    self.assertEqual(record['status'], 1, record)
                    self.assertTrue(record['note'] or record['items'])
                    question.assert_not_called()
                    self.send.assert_not_called()
                    self.launch.assert_not_called()

    def test_literal_message_can_contain_instructions_and_quotes(self):
        for body in ('if the tests fail, report "ready"', 'check "work" and report errors',
                     '"check and open calculator"'):
            with self.subTest(body=body):
                record, question = self.exercise('tell codex here: ' + body)
                self.assertEqual(record['status'], 0, record)
                self.assertIn(body, self.send.call_args_list[0].args[0])
                question.assert_not_called()
                self.send.reset_mock()

    def test_elevated_launch_requires_an_explicit_task_boundary(self):
        for tail in ('reboot', 'go to tab 2', 'delete the notes'):
            with self.subTest(tail=tail):
                record, question = self.exercise('start codex here and ' + tail, answer=True)
                self.assertEqual(record['status'], 1, record)
                self.assertEqual(record['items'], [])
                question.assert_not_called()
                self.launch.assert_not_called()
        record, question = self.exercise('start codex here with task "review notes"')
        question.assert_called_once()
        self.launch.assert_not_called()
        record, question = self.exercise('start codex here: ' + 'a' * 1025)
        self.assertIn('1024 bytes', str(record))
        self.launch.assert_not_called()
