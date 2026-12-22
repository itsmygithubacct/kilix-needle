"""Whole-phrase navigation, layout and single-target changes."""
import unittest
from unittest.mock import Mock

from support import FakeKilix, desktop
from actions import Action, interpret
import needle_cli
import panes_exact
import router


class PanePhrases(unittest.TestCase):
    def test_checked_arguments_and_targets(self):
        examples = {
            "new tab": ("open_tab", {}),
            "split left and run zsh": ("open_pane", {"side": "left", "program": "zsh"}),
            "open a new tab, please": ("open_tab", {}),
            'create a blank tab named "Part 2"': ("open_tab", {"name": "Part 2"}),
            "add another terminal pane": ("open_pane", {}),
            "new pane titled Thanks": ("open_pane", {"name": "Thanks"}),
            "open a pane called left": ("open_pane", {"name": "left"}),
            "make this pane wider by 5": ("resize_pane", {"direction": "wider", "amount": 5}),
            "resize current pane taller": ("resize_pane", {"direction": "taller", "amount": 2}),
            "make pane id 81 shorter by 1 row":
                ("resize_pane", {"pane": "id:81", "direction": "shorter", "amount": 1}),
            "rename this pane to Beta": ("rename_pane", {"pane": "current", "name": "Beta"}),
            "retitle pane id 99 as 'tab 2'": ("rename_pane", {"pane": "id:99", "name": "tab 2"}),
            'rename this tab to "tab 2"': ("rename_tab", {"name": "tab 2"}),
            "rename tab 3 to Test": ("rename_tab", {"tab": "3", "name": "Test"}),
            "rename the tab containing pane 81 to Ash":
                ("rename_tab", {"tab": "pane:81", "name": "Ash"}),
            "rename tab id 32 to Now": ("rename_tab", {"tab": "id:32", "name": "Now"}),
            "make it a grid": ("arrange_panes", {"layout": "grid"}),
            "arrange the panes in a grid": ("arrange_panes", {"layout": "grid"}),
            "stack the panes": ("arrange_panes", {"layout": "stack"}),
            "set the pane layout to splits": ("arrange_panes", {"layout": "splits"}),
            "switch to the tall layout": ("arrange_panes", {"layout": "tall"}),
            "focus tab 2": ("go_to_tab", {"tab": "2"}),
            "jump to the tab named 'first'": ("go_to_tab", {"tab": "name:first"}),
            "go to tab called 'Stage Two'": ("go_to_tab", {"tab": "name:stage two"}),
            "take me to pane id 414": ("go_to_pane", {"pane": "id:414"}),
            "focus pane #101": ("go_to_pane", {"pane": "id:101"}),
        }
        for text, (kind, args) in examples.items():
            with self.subTest(text=text):
                calls, canonical = panes_exact.admitted(text)
                self.assertEqual(interpret(canonical, calls), [Action(kind, args)])
                self.assertIn("panes", router.claims(text))
                self.assertIsNone(panes_exact.admitted(text + " when the tests pass"))
                self.assertIsNone(panes_exact.admitted("do not " + text))

    def test_no_partial_readings(self):
        for text in (
            "new tab and split below", "open pane right and open another one",
            "open a pane to the left and split", "open pane right or above",
            "add a tab unless it exists", "open a pane in tab 2", "new tab named tab",
            'open a tab called " untrimmed "', "rename this tab to Work In Progress",
            "rename this tab to --help", "make pane 99 shorter by 3 columns",
            "make pane 99 wider by 3 rows", "make this pane wider by 0",
            "make this pane wider by 51", "make this pane wider by 3%",
            "rename pane 9 to H and tab 8 to Y", "retitle the other tab as Work",
            "grid all windows", "use the tall layout in tab 7", "stack the panes and shut down",
            "go to tab named", "go to tab 3 in a different window", "focus pane 20, not 21",
        ):
            with self.subTest(text=text):
                self.assertIsNone(panes_exact.admitted(text))

    def test_a_normalized_argument_cannot_be_copied_from_another_word(self):
        for text in ('focus pane titled "Ｅditor"', 'jump to the pane named “ Editor ”',
                     'rename this pane to "ａ"', 'open a new tab named "ｔ"',
                     'close pane ²⁰⁰', 'go to tab ②', 'focus the Ｅditor pane',
                     'make pane 200, titled "Ｅditor", wider by 2',
                     'focus tab called "ｗork"', 'type "echo Ａ" in pane 301'):
            with self.subTest(text=text), FakeKilix(desktop()) as fake:
                self.assertIsNone(panes_exact.admitted(text))
                engine = Mock()
                result = needle_cli.run_request(engine, text, needle_cli.Options(human=True, assume_yes=True),
                                                self.fail)
                self.assertEqual(result['status'], 1, result)
                self.assertIn('preserve', result['note'])
                engine.complete.assert_not_called()
                self.assertEqual(fake.calls(), [])

    def test_scoped_close_and_input_never_use_a_different_tab(self):
        with FakeKilix(desktop()) as fake:
            for request in ('close the pane named build in this tab',
                            'find pane 301 in this tab and close it',
                            'run "pwd" in pane 301 in the current tab',
                            'In this tab, type "pwd" in the pane titled build'):
                with self.subTest(request=request):
                    record = needle_cli.run_request(Mock(), request, needle_cli.Options(assume_yes=True))
                    self.assertEqual(record['status'], 1)
                    item, = record['items']
                    self.assertEqual(item['args']['pane_scope'], 'current')
                    self.assertEqual(item['outcome'], 'unresolved')
            self.assertEqual(fake.calls(), [])

    def test_extra_numbers_outside_the_command_are_not_silent(self):
        for tail in (' in tab 2', ' and 302', ' or 302', ' 302', ' in this tab 2'):
            self.assertIsNone(panes_exact.admitted('type "pwd" in pane 301' + tail))
        calls, canonical = panes_exact.admitted('type "echo in this tab 2" in pane 301')
        action, = interpret(canonical, calls)
        self.assertNotIn('pane_scope', action.args)
        self.assertEqual(action.args['command'], 'echo in this tab 2')

    def test_a_second_submission_or_unexplained_instruction_cannot_disappear(self):
        for text in ('type "pwd" in pane 301 then hit Enter and press Enter',
                     'type "pwd" in pane 301; type it', 'type "pwd" in pane 301 and run it then run it',
                     'in pane 301 type and press enter "pwd" then press enter',
                     'type "pwd" and hit return in pane 301 and press enter',
                     'type "pwd" in pane 301 then find the pane',
                     'type "pwd" in pane 301 &&', 'type "echo Ａ" in pane 301',
                     'split right and run a shell and run a shell'):
            with self.subTest(text=text):
                self.assertIsNone(panes_exact.admitted(text))
        text = 'type "echo press enter" in pane 301 and press Enter'
        calls, _ = panes_exact.admitted(text)
        self.assertEqual(calls[0]['arguments']['command'], 'echo press enter')

    def test_resize_checks_both_identifiers_before_acting(self):
        data = desktop()
        data[0]["tabs"][1]["windows"][0]["columns"] = 80
        with FakeKilix(data) as fake:
            engine = Mock()
            for title, status in (("Editor", 0), ("htop", 1), ("edit", 1)):
                with self.subTest(title=title):
                    result = needle_cli.run_request(
                        engine, f'make pane 200, titled "{title}", wider by 3 cells',
                        needle_cli.Options(dry_run=status == 0, assume_yes=True))
                    self.assertEqual(result["status"], status)
                    if status:
                        self.assertIn("title", result["items"][0]["reason"])
            engine.complete.assert_not_called()
            self.assertEqual(fake.calls(), [])
