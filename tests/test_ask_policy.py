"""Execution authority comes from the effect, reading and resolved identity."""
import unittest
from unittest.mock import patch

import support
import ask_policy as policy


class Policy(unittest.TestCase):
    def test_complete_unique_single_actions(self):
        for kind in ('list_panes', 'list_tabs', 'file_query', 'system_query', 'control_status',
                     'open_file', 'launch', 'settings', 'wait', 'tell', 'agent', 'open_pane',
                     'open_tab', 'go_to_pane', 'go_to_tab', 'resize_pane', 'rename_pane',
                     'rename_tab', 'arrange_panes'):
            with self.subTest(kind=kind):
                self.assertTrue(policy.automatic(kind, exact=True, unique=True))
                self.assertFalse(policy.automatic(kind, exact=False, unique=True))
                self.assertFalse(policy.automatic(kind, exact=True, unique=False))
                self.assertFalse(policy.automatic(kind, exact=True, unique=True, count=2))

    def test_unknown_or_stronger_effects_always_need_consent(self):
        for kind in ('program', 'run_in_pane', 'close_tab', 'close_pane', 'kill', 'delete',
                     'overwrite', 'remove', 'install', 'service', 'power', 'control_change',
                     'show', 'game', 'pane_stat', 'subagent', 'resume', 'other', ''):
            with self.subTest(kind=kind):
                self.assertFalse(policy.automatic(kind, exact=True, unique=True))

    def test_always_and_invalid_settings_are_conservative(self):
        for mode in ('always', 'ALWAYS', '', 'disabled', 'typo'):
            with self.subTest(mode=mode), patch.dict('os.environ', {'KILIX_ASK_CONFIRM': mode}):
                for kind in ('list_tabs', 'agent', 'open_file', 'rename_pane', 'wait'):
                    self.assertFalse(policy.automatic(kind, exact=True, unique=True))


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
