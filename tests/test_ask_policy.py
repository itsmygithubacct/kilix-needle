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
