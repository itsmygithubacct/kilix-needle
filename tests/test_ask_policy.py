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
