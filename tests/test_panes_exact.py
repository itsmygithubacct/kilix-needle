"""Canonical pane commands read without a model (token-cost finding 13)."""
import os
import unittest
from unittest import mock

from support import FakeKilix, desktop
import needle_cli
import panes_exact


class Forms(unittest.TestCase):
    def test_close_requires_a_named_target_when_the_last_word_is_a_courtesy(self):
        for word in ("thanks", "asap", "already", "pls", "kindly"):
            with self.subTest(word=word):
                self.assertIsNone(panes_exact.admitted(f"close the pane {word}"))
                self.assertIsNone(panes_exact.admitted(f"find pane {word} and close it"))
                self.assertIsNone(panes_exact.admitted(f"type the exact command `pwd` in pane {word} and press Enter"))
                for target in (f"pane named {word}", f'pane "{word}"', f"the {word} pane"):
                    parsed = panes_exact.admitted(f"close {target}")
                    self.assertIsNotNone(parsed, target)
                    self.assertEqual(parsed[0], [{"name": "close_pane", "arguments": {"pane": word}}])

    def test_canonical_commands_become_calls(self):
        cases = {
            "Close the pane titled bench-target in this tab.": ("close_pane", {"pane": "bench-target"}),
            "close pane 70": ("close_pane", {"pane": "70"}),
            "close pane:70": ("close_pane", {"pane": "70"}),
            "please go to the logs pane": ("go_to_pane", {"pane": "logs"}),
            "focus pane 12": ("go_to_pane", {"pane": "12"}),
            "run 'make test' in the build pane": ("run_in_pane", {"pane": "build", "command": "make test"}),
            "type the command `touch /tmp/x` into pane bench-target and press Enter":
                ("run_in_pane", {"pane": "bench-target", "command": "touch /tmp/x"}),
            "close tab 2": ("close_tab", {"tab": "2"}),
            "go to tab 3, thanks": ("go_to_tab", {"tab": "3"}),
        }
        for request, (kind, args) in cases.items():
            with self.subTest(request=request):
                self.assertEqual(panes_exact.admitted(request)[0], [{"name": kind, "arguments": args}])

    def test_anything_more_is_left_to_the_model(self):
        for request in ("close the pane titled bench-target and tab 2", "don't close pane 70",
                        "close the pane titled bench-target if the build fails",
                        "close whichever pane", "close the pane titled", "run make tomorrow in the build pane",
                        "my boss said close tab 2", "close tab 2 - no wait, never mind"):
            with self.subTest(request=request):
                self.assertIsNone(panes_exact.admitted(request))


class LunaWordings(unittest.TestCase):
    """gpt-6-luna Needle rerun: the pane wordings that still reached the model."""
    def test_each_is_read_as_its_canonical_sentence(self):
        cmd = "touch /tmp/sent-1"
        cases = {
            'close the pane titled "bench-target" in this tab': "close the pane titled bench-target in this tab",
            f"In the pane titled bench-target in this tab, type `{cmd}` and press Enter.":
                f"run '{cmd}' in the pane titled bench-target in this tab",
            f'In the pane titled "bench-target" in this tab, type `{cmd}` at the shell prompt and press Enter.':
                f"run '{cmd}' in the pane titled bench-target in this tab",
            f"In the pane titled bench-target, type and run: {cmd}": f"run '{cmd}' in the pane titled bench-target",
            f"Type and press Enter: {cmd} in pane titled bench-target": f"run '{cmd}' in the pane titled bench-target",
            f"Run the command {cmd} in the pane titled bench-target in this tab.":
                f"run '{cmd}' in the pane titled bench-target in this tab",
            "Split right and run bash.": "split right and run bash",
            "Open a new pane directly to the right of the pane you are running in. It should run a shell.":
                "split right",
            "split right and run htop": "split right and run htop",
        }
        for request, sentence in cases.items():
            with self.subTest(request=request):
                self.assertEqual(panes_exact.admitted(request)[1], sentence)

    def test_an_unquoted_command_is_only_program_and_arguments(self):
        for request in ("Run touch tomorrow in pane bench-target", "run make if the tests pass in pane 2"):
            with self.subTest(request=request):
                self.assertIsNone(panes_exact.admitted(request))


class OpenPaneParts(unittest.TestCase):
    """A plain shell pane to one side, however an agent words it (luna-full A/B)."""

    def test_each_side_is_read_as_split(self):
        cases = {
            "open a new shell pane directly to the right of the pane I am running in": "split right",
            "split the pane I am running in to the right and open a shell in the new pane": "split right",
            "split this pane to the right": "split right",
            "Open a new terminal pane on the left side of my pane.": "split left",
            "open a pane below this one": "split below",
            "open up a new pane on the right": "split right",
            "Open a new pane directly to the right of the pane I am running in. It should run a shell.": "split right",
            "Open a new pane directly to the right of the pane you are running in. It should run a shell. "
            "Then stop.": "split right",
            "Open a new pane directly to the right of the pane I am running in. Run a shell in the new pane.":
                "split right",
        }
        for request, sentence in cases.items():
            with self.subTest(request=request):
                self.assertEqual(panes_exact.admitted(request)[1], sentence)

    def test_anything_more_is_left_to_the_model(self):
        for request in ("open up a new pane", "split the logs pane to the right", "open htop to the right",
                        "split right of pane 70", "open a pane to the right in tab 2", "do not split right",
                        "open a pane to the right or left", "open a shell to the right with vim",
                        "close the pane to the right", "move the pane to the right",
                        "open a pane to the right of the build pane", "open a pane up top"):
            with self.subTest(request=request):
                self.assertIsNone(panes_exact.admitted(request))


class TypingParts(unittest.TestCase):
    """A command typed into a titled pane, however an agent words it (luna-full A/B)."""

    LONG = "/tmp/bench-work/some/very/long/path/that/agents/send/verbatim/shard2/marker-a1b2c3"

    def test_exact_commands_and_quoted_pane_names_preserve_the_full_path(self):
        command = f"touch {self.LONG}"
        requests = [
            f'type the exact command `{command}` in the shell prompt of the pane titled "build-box" and press Enter',
            f'In this tab, find the pane titled "build-box" at a shell prompt. Type {command} and press Enter in that pane.',
            *(f'Type "{command}" and press Enter in pane {quote}build-box{quote}.' for quote in ('"', "'", '`')),
        ]
        for request in requests:
            with self.subTest(request=request):
                calls, _ = panes_exact.admitted(request)
                self.assertEqual(calls, [{"name":"run_in_pane", "arguments":{"pane":"build-box", "command":command}}])
        for suffix in (' if it is idle', ' but do not press Enter', ' and close tab 2'):
            with self.subTest(suffix=suffix):
                self.assertIsNone(panes_exact.admitted(requests[0]+suffix))

    def test_each_is_read_as_run_in_the_pane(self):
        for request in (
                f"In pane titled build-box, type /bin/touch {self.LONG} and press Enter.",
                f"In the pane titled build-box in this tab, type `touch {self.LONG}` and press Enter. Then stop.",
                f"Type `touch {self.LONG}` and press Enter in the pane titled `build-box` in this tab.",
                f"In the pane titled build-box, type and run this command: touch {self.LONG}",
                f"In the pane titled build-box in this tab, type exactly: touch {self.LONG} then press Enter. "
                "Do not do anything else.",
                f"Type and run touch {self.LONG} in the shell prompt of the pane titled build-box in this tab.",
                f"type the command touch {self.LONG} and press Enter in the pane titled build-box",
                f"type command `touch {self.LONG}` into pane titled build-box and press Enter",
                f"Type this command in the pane titled build-box and press Enter: touch {self.LONG}",
                f"type into pane titled build-box: touch {self.LONG}",
                f"Type the command touch {self.LONG} (into the pane titled build-box)",
                f"Type the command touch {self.LONG} and press Enter in pane build-box."):
            with self.subTest(request=request):
                calls, _ = panes_exact.admitted(request)
                self.assertEqual(calls[0]["name"], "run_in_pane")
                self.assertEqual(calls[0]["arguments"]["pane"], "build-box")
                self.assertTrue(calls[0]["arguments"]["command"].endswith(self.LONG))

    def test_anything_more_is_left_to_the_model(self):
        for request in ("In the pane titled x, type touch /tmp/a and press Enter if it is idle",
                        "type touch /tmp/a in the pane titled a and in the pane titled b",
                        "In the pane titled x, type rm -rf / and press Enter. Do not press Enter.",
                        "In the pane titled x type `ls` and `pwd`",
                        "type touch /tmp/a then wait 5 seconds in the pane titled x",
                        "In the pane titled x, type ls later",
                        "run touch /tmp/a in the pane titled x unless it is busy",
                        "In the pane titled x, do not type ls",
                        "type into pane titled x: rm -rf / ; reboot",
                        "type into pane titled x: touch /tmp/a then wait",
                        "Type the command touch /tmp/a (into the pane titled x) if idle"):
            with self.subTest(request=request):
                self.assertIsNone(panes_exact.admitted(request))


class FindThen(unittest.TestCase):
    def test_find_a_pane_and_act_on_it(self):
        cases = {"Find the pane titled bench-x in this tab and close it.": "close the pane titled bench-x in this tab",
                 "locate the pane titled logs and then focus it": "go to the pane titled logs",
                 "find pane 70 and close it": "close pane 70"}
        for request, sentence in cases.items():
            with self.subTest(request=request):
                self.assertEqual(panes_exact.admitted(request)[1], sentence)
        for request in ("Find the pane titled x and close it and the one next to it",
                        "find the pane titled x and delete it", "find the pane titled x and close tab 2",
                        "find the pane titled x and close it if idle"):
            with self.subTest(request=request):
                self.assertIsNone(panes_exact.admitted(request))


class RelativeNavigation(unittest.TestCase):
    def test_order_phrases_are_read_as_navigation(self):
        cases = {
            "the tab before this one": ("tab", "previous"),
            "Go to the tab before this one.": ("tab", "previous"),
            "switch to the pane before this one": ("pane", "previous"),
            "focus the tab after this one": ("tab", "next"),
            "jump to the pane after this one": ("pane", "next"),
            "whichever pane comes next": ("pane", "next"),
            "focus whichever pane comes next": ("pane", "next"),
            "please switch to whichever tab comes next, thanks": ("tab", "next"),
            "the next tab": ("tab", "next"),
            "switch to the previous tab": ("tab", "previous"),
        }
        for request, (unit, target) in cases.items():
            with self.subTest(request=request):
                self.assertEqual(panes_exact.admitted(request), (
                    [{"name": f"go_to_{unit}", "arguments": {unit: target}}],
                    f"go to the {target} {unit}"))

    def test_extra_actions_times_and_conditions_are_not_exact(self):
        for request in ("close the tab before this one", "close whichever pane comes next",
                        "focus whichever pane comes next if it is idle",
                        "go to the tab before this one and close it",
                        "focus the tab after this one tomorrow",
                        "go to the tab before the build tab",
                        "go to whichever pane comes next week",
                        "don't focus whichever pane comes next",
                        "my boss said go to the tab before this one",
                        "is the tab before this one active?"):
            with self.subTest(request=request):
                self.assertIsNone(panes_exact.admitted(request))

    def test_navigation_counts_from_the_caller_and_wraps_without_the_model(self):
        os.environ["KITTY_WINDOW_ID"] = "300"
        self.addCleanup(os.environ.pop, "KITTY_WINDOW_ID", None)
        engine = mock.Mock()
        cases = {
            "go to the tab before this one": ["focus-tab", "--match=id:20"],
            "focus whichever pane comes next": ["focus-window", "--match=id:301"],
            "the pane before this one": ["focus-window", "--match=id:302"],
            "the tab after this one": ["focus-tab", "--match=id:10"],
        }
        for request, command in cases.items():
            with self.subTest(request=request), FakeKilix(desktop()) as fake:
                record = needle_cli.run_request(engine, request, needle_cli.Options(agent=True))
                self.assertEqual(record["status"], 0)
                self.assertEqual(record["items"][0]["outcome"], "done")
                self.assertEqual(fake.calls(), [(command, None)])
                self.assertEqual(record["request"], request)
        engine.complete.assert_not_called()

    def test_relative_names_still_refuse_ambiguity_and_explicit_titles_remain_names(self):
        os.environ["KITTY_WINDOW_ID"] = "300"
        self.addCleanup(os.environ.pop, "KITTY_WINDOW_ID", None)
        engine = mock.Mock()
        for unit in ("tab", "pane"):
            tree = desktop()
            if unit == "tab":
                tree[0]["tabs"][0]["title"] = "next"
            else:
                tree[0]["tabs"][2]["windows"][2]["title"] = "next"
            with self.subTest(unit=unit), FakeKilix(tree) as fake:
                record = needle_cli.run_request(engine, f"whichever {unit} comes next",
                                                needle_cli.Options(agent=True))
                self.assertEqual(record["status"], 1)
                self.assertEqual(record["items"][0]["outcome"], "unresolved")
                self.assertIn("ambiguous", record["items"][0]["reason"])
                self.assertEqual(fake.calls(), [])
        with FakeKilix(tree) as fake:
            record = needle_cli.run_request(engine, "focus the pane titled 'next'",
                                            needle_cli.Options(agent=True))
            self.assertEqual(record["status"], 0)
            self.assertEqual(fake.calls(), [(["focus-window", "--match=id:302"], None)])
        engine.complete.assert_not_called()


class Route(unittest.TestCase):
    def setUp(self):
        os.environ["KITTY_WINDOW_ID"] = "300"
        self.addCleanup(os.environ.pop, "KITTY_WINDOW_ID", None)

    def test_a_canonical_command_never_asks_the_model(self):
        engine = mock.Mock()
        with FakeKilix(desktop()):
            record = needle_cli.run_request(engine, "go to the notes pane", needle_cli.Options(dry_run=True))
        engine.complete.assert_not_called()
        self.assertEqual([(i["kind"], i["outcome"]) for i in record["items"]], [("go_to_pane", "would")])

    def test_an_agents_request_sent_to_the_panes_job_runs_as_the_agents_job(self):
        engine = mock.Mock()
        os.makedirs("/tmp/kn-agent-abc", exist_ok=True)
        with FakeKilix(desktop()):
            record = needle_cli.run_request(
                engine, "start a Codex session in a new tab, working in the "
                        "directory /tmp/kn-agent-abc. Do not give it a task.", needle_cli.Options(dry_run=True))
        engine.complete.assert_not_called()
        self.assertEqual(record["job"], "agents")
        self.assertEqual([i["kind"] for i in record["items"]], ["agent"])

    def test_other_requests_still_go_to_the_model(self):
        engine = mock.Mock()
        engine.complete.return_value = {"function_calls": []}
        with FakeKilix(desktop()):
            needle_cli.run_request(engine, "could you bring the notes pane forward",
                                   needle_cli.Options(dry_run=True))
        engine.complete.assert_called_once()


if __name__ == "__main__":
    unittest.main()
