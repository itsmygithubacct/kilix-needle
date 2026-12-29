"""The connector after its terminal was replaced by a new one."""
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from support import FakeKilix, desktop
from actions import Action
import agents_kilix
import kilix
import mcp_server
import needle_cli
import pane_route
import pty_cli
from needle_logs import resolve

ROUTE = ("KITTY_PID", "KITTY_WINDOW_ID", "KITTY_LISTEN_ON",
         "KITTY_PUBLIC_KEY", "KILIX_RC_PASSWORD_FILE")
BROKER = "b" * 16
# `kilix` for the jobs that run it as a program. Its pane list goes through the
# toolkit's real refresh() and numbers_shown(), as `kilix-panes list` does.
PROGRAM = f"""#!{sys.executable}
import importlib.util, json, os, sys
argv = sys.argv[1:]
with open(os.environ["CALLS"], "a") as calls:
    calls.write(json.dumps(argv) + "\\n")
if argv == ["agent-control", "list"]:
    print(json.dumps({{"caller_pane": 300, "panes": [
        {{"pane_id": 300, "broker": "{'a' * 32}", "cwd": "/"}}]}}))
elif argv[:2] == ["panes", "list"]:
    spec = importlib.util.spec_from_file_location("toolkit", {str(pane_route._toolkit().__file__)!r})
    toolkit = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(toolkit)
    toolkit.refresh()
    toolkit.numbers_shown()
    print(json.dumps({{"schema": "kilix.panes/v1", "panes": [
        {{"pane_id": 200, "broker": {{"session_id": "{BROKER}"}}, "activity": "idle",
         "coding_session": {{"provider": "codex", "state": "live", "cwd": "/usr/bin", "session_id": "one"}}}}]}}))
else:
    print("{{}}")
"""
NEW = ("20", "300", "unix:@kilix-20", "1:new", "/new-password")


class RestoredPane(unittest.TestCase):
    """The agent was in pane 200 of a terminal that is gone. The new terminal
    calls its pane 300 and gave the number 200 to somebody else's pane."""

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name)
        (self.home / "config").mkdir()
        exited = subprocess.Popen(["/bin/true"])
        exited.wait()
        # As Codex passes it: without KITTY_PID, which the socket name carries.
        self.old = {"KITTY_LISTEN_ON": f"unix:@kilix-{exited.pid}", "KITTY_WINDOW_ID": "200",
                    "KITTY_PUBLIC_KEY": "1:old", "KILIX_RC_PASSWORD_FILE": "/old-password",
                    "KILIX_HOME": str(self.home), "XDG_RUNTIME_DIR": str(self.home),
                    "KITTY_PTY_BROKER_SESSION": "a" * 32}
        patch = mock.patch.dict(os.environ, self.old)
        patch.start()
        self.addCleanup(patch.stop)
        os.environ.pop("KITTY_PID", None)
        toolkit = pane_route._toolkit()
        self.assertIsNotNone(toolkit, "this checkout's toolkit has no route refresh")
        def forget():
            toolkit._asked.clear()
            toolkit._replaced = False
        forget()
        self.addCleanup(forget)
        patch = mock.patch.object(toolkit, "_running", side_effect=NEW[0].__eq__)
        patch.start()
        self.addCleanup(patch.stop)

    def helper(self, source):
        (self.home / "config/frontend_route.py").write_text(source)

    def answers(self):
        self.helper("print(" + repr("\n".join(map("=".join, zip(ROUTE, NEW)))) + ")")

    def test_this_pane_is_the_new_number_not_the_reused_one(self):
        self.answers()
        with FakeKilix(desktop()):
            step = kilix.resolve(Action("close_pane", {"pane": "current"}), kilix.snapshot())
        self.assertEqual(step.commands[0][0], ("close-window", "--match=id:300"))
        self.assertEqual(tuple(os.environ[name] for name in ROUTE), NEW)

    def test_a_remembered_number_is_refused_until_the_panes_are_listed(self):
        self.answers()
        for request in ("close pane 200", "go to pane 200", "rename tab id 1 to x", "close tab 2"):
            with self.subTest(request=request), FakeKilix(desktop()) as fake:
                record = needle_cli.run_request(None, request, needle_cli.Options(assume_yes=True))
                self.assertEqual(record["items"][0]["outcome"], "unresolved", record)
                self.assertIn("List the panes", record["items"][0]["reason"])
                self.assertEqual(fake.calls(), [])      # nothing after the list
        with FakeKilix(desktop()) as fake:
            for request in ("go to pane 200", "show pane 200", "list tabs", "go to pane 200"):
                record = needle_cli.run_request(None, request, needle_cli.Options())
            self.assertEqual(record["items"][0]["outcome"], "unresolved")
            record = needle_cli.run_request(None, "go to tab 2", needle_cli.Options())
            self.assertEqual(record["items"][0]["outcome"], "done", record)     # a place, as shown
        # The list gives the panes of one Kilix window; an old number can be in the other.
        with FakeKilix(desktop() + [{"id": 2, "tabs": [{"id": 90, "windows": [{"id": 900}]}]}]):
            needle_cli.run_request(None, "list panes", needle_cli.Options())
        self.assertIn("List the panes", pane_route.stated())
        with FakeKilix(desktop()) as fake:
            needle_cli.run_request(None, "list panes", needle_cli.Options())
            record = needle_cli.run_request(None, "go to pane 200", needle_cli.Options())
            self.assertEqual(record["items"][0]["outcome"], "done", record)
            self.assertEqual(fake.calls()[-1][0], ["focus-window", "--match=id:200"])

    def program(self):
        path = self.home / "kilix"
        path.write_text(PROGRAM)
        path.chmod(0o700)
        os.environ.update(CALLS=str(self.home / "calls"), KILIX_NEEDLE_KILIX=str(path))
        patch = mock.patch.object(kilix, "KILIX", str(path))
        patch.start()
        self.addCleanup(patch.stop)

    def sent(self):
        calls = map(json.loads, (self.home / "calls").read_text().splitlines())
        return [argv[2] for argv in calls if argv[:2] == ["agent-control", "send"]]

    def test_no_message_goes_to_a_remembered_number(self):
        self.answers()
        self.program()
        server = mcp_server.Server(mock.Mock(side_effect=AssertionError("loaded a model")))
        self.addCleanup(server.close)

        def ask(tool, request):
            record = server.call_tool(tool, {"request": request, "confirm_risky": True})
            return json.dumps(record["structuredContent"])
        # A lookup by directory lists the panes, but shows them to nobody.
        self.assertIn('"done"', ask("kilix_agents_act", "tell codex in /usr/bin: first"))
        self.assertEqual(self.sent(), ["200"])
        for tool in ("kilix_agents_act", "kilix_ask_act"):
            self.assertIn("List the panes", ask(tool, "tell codex in pane 200: run the tests"))
        with self.assertRaisesRegex(agents_kilix.AgentsError, "List the panes"):
            agents_kilix.find_pane("200", caller_pane=300, snapshot=[])     # as Ask's steps call it
        self.assertEqual(self.sent(), ["200"])
        # The broker id says which pane is meant, whatever its number is now.
        ask("kilix_agents_act", f"tell pane 200 with broker {BROKER}: run the tests")
        self.assertEqual(self.sent(), ["200", "200"])
        pane_route.listed()
        ask("kilix_agents_act", "tell codex in pane 200: run the tests")
        self.assertEqual(self.sent(), ["200", "200", "200"])

    def test_no_message_goes_to_a_number_when_the_terminal_was_not_found(self):
        self.helper("")     # `kilix` still finds it from its parents, as PROGRAM does
        self.program()
        for broker in (None, "c" * 16):
            with self.subTest(broker=broker), self.assertRaisesRegex(
                    agents_kilix.AgentsError, "has broker" if broker else "name the pane by its broker"):
                agents_kilix.find_pane("200", broker=broker, caller_pane=300)

    def test_nothing_is_read_from_a_remembered_number(self):
        self.answers()
        self.program()
        with self.assertRaises(resolve.ResolveError) as raised:
            resolve.resolve_source("200")
        self.assertEqual(raised.exception.code, "pane_renumbered")
        with self.assertRaises(resolve.ResolveError) as raised:
            resolve.resolve_source("no such title")
        self.assertEqual(raised.exception.code, "not_found")
        self.assertIn("List the panes", pane_route.stated())    # that list was not shown either
        never = mock.Mock(side_effect=AssertionError("read the session"))
        record = pty_cli.run("which session is pane 200", backend=never)
        self.assertEqual(record["refused"], "pane_renumbered", record)
        with FakeKilix(desktop()):
            record = needle_cli.run_request(None, "show pane 200", needle_cli.Options())
        self.assertIn("List the panes", record["note"])

    def test_a_planned_step_is_not_sent_to_a_newer_terminal(self):
        # Planned before the restart, performed after it: the old address must
        # stay, so that the command fails instead of reaching another pane.
        step = kilix.resolve(Action("close_pane", {"pane": "current"}), kilix.Tree(desktop()))
        self.answers()
        with FakeKilix(desktop()) as fake:
            kilix.perform(step)
            self.assertEqual(fake.calls()[-1][0], ["close-window", "--match=id:200"])
        self.assertEqual(os.environ["KITTY_LISTEN_ON"], self.old["KITTY_LISTEN_ON"])

    def test_a_refusal_is_the_reason_given(self):
        self.helper("import sys\nprint('run codex --no-daemon', file=sys.stderr)\nsys.exit(3)")
        with FakeKilix(desktop()) as fake:
            fake.answer(stderr=b"connection refused", status=1)
            with self.assertRaisesRegex(kilix.KilixError, "terminal of this pane has exited: "
                                                          "run codex --no-daemon"):
                pane_route.refresh()
                kilix._run(["get-text"])
        self.assertEqual(os.environ["KITTY_WINDOW_ID"], "200")

    def shared_server(self, listing):
        """Kilix refuses the pane and answers --listing with ``listing``."""
        self.helper("import sys\nif sys.argv[1:] == ['--listing']:\n    print(" + repr(listing) + ")\n"
                    "else:\n    print('shared Codex app-server', file=sys.stderr)\n    sys.exit(3)")

    def test_a_shared_codex_server_lists_panes_and_does_nothing_else(self):
        terminal = [pair for pair in zip(ROUTE, NEW) if pair[0] != "KITTY_WINDOW_ID"]
        self.shared_server("\n".join(map("=".join, terminal)))
        with FakeKilix(desktop()) as fake:
            # What the list request is given, and that it names no pane.
            real, given = subprocess.run, []
            def run(argv, **options):
                if argv[-1] == "ls":
                    given.append(options["env"])
                return real(argv, **options)
            with mock.patch.object(kilix.subprocess, "run", side_effect=run):
                for request in ("list panes", "list tabs", "list panes and tabs"):
                    record = needle_cli.run_request(None, request, needle_cli.Options())
                    self.assertEqual(record["status"], 0, record)
                    self.assertTrue(record["items"])
            for environment in given:
                self.assertEqual([(n, environment.get(n)) for n in ROUTE if n != "KITTY_WINDOW_ID"], terminal)
                self.assertNotIn("KITTY_WINDOW_ID", environment)
                self.assertNotIn("KITTY_PTY_BROKER_SESSION", environment)
            self.assertIsNone(kilix.snapshot(listing=True).caller)
            self.assertFalse((self.home / "kilix-pane-numbers").exists())
            for request in ("show pane 200", "close pane 200", "go to pane 200"):
                record = needle_cli.run_request(None, request, needle_cli.Options(assume_yes=True))
                self.assertEqual(record["status"], 1, record)
            self.assertEqual(fake.calls(), [])
        self.assertEqual({n: os.environ.get(n) for n in self.old}, self.old)

    def test_an_answer_that_names_a_pane_is_not_a_list_route(self):
        for answer in ("\n".join(map("=".join, zip(ROUTE, NEW))), "KITTY_PID=20", ""):
            with self.subTest(answer=answer):
                self.shared_server(answer)
                pane_route.refresh()
                self.assertEqual(pane_route.listing(), {})

    def test_a_running_terminal_is_left_alone(self):
        self.helper("raise SystemExit('started')")
        with mock.patch.object(pane_route._toolkit(), "_running", return_value=True):
            pane_route.refresh()
        self.assertEqual(os.environ["KITTY_WINDOW_ID"], "200")
        self.assertEqual(pane_route.refused(), "")

    def test_a_toolkit_without_it_changes_nothing(self):
        with mock.patch.object(pane_route, "_toolkit", return_value=None):
            pane_route.refresh()
            self.assertEqual(pane_route.refused(), "")


if __name__ == "__main__":
    unittest.main()
