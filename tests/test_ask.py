"""`ask`: a routed request runs its job unchanged; an unsure route never acts."""
import io
import json
import os
from pathlib import Path
import shlex
import tempfile
import sys
import unittest
from unittest import mock

from support import FakeKilix, desktop
import ask
import history
import mcp_server
import needle_cli
import router


def route(stage, job=None, candidates=(), claims=(), p=0.95):
    return router.Route(stage, job, p, 0.5, [("none", 0.01)], list(claims), list(candidates))


class FakeJobs:
    """Records each run; answers with a scripted record per job."""

    def __init__(self, records=None):
        self.records = records or {}
        self.runs = []

    def run(self, job, request, *, dry_run, assume_yes=False):
        self.runs.append((job, dry_run, assume_yes, history._quiet.get()))
        return dict(self.records.get(job, {"request": request, "status": 0, "note": "",
                                           "items": [{"kind": "k", "outcome": "would" if dry_run
                                                      else "done"}]}))


REFUSED = {"request": "x", "status": 1, "note": "", "items": [{"kind": "k", "outcome": "refused"}]}


class Pipeline(unittest.TestCase):
    def test_admits_reads_each_jobs_plan_record(self):
        self.assertTrue(ask.admits("panes", {"items": [{"outcome": "would"}]}))
        self.assertTrue(ask.admits("apps", {"items": [{"outcome": "skipped"}]}))
        self.assertFalse(ask.admits("panes", {"items": [{"outcome": "refused"}]}))
        self.assertFalse(ask.admits("panes", {"items": [{"outcome": "unresolved"}]}))
        self.assertTrue(ask.admits("files", {"status": 0, "plan": [{"kind": "find_files"}]}))
        self.assertFalse(ask.admits("files", {"status": 1, "plan": []}))
        self.assertFalse(ask.admits("system", None))

    def test_a_sure_route_runs_its_job_once_and_says_so(self):
        jobs = FakeJobs()
        with mock.patch.object(router, "route", return_value=route(1, "apps")):
            plan = ask.ask("open the pdf viewer", jobs, act=False)
            done = ask.ask("open the pdf viewer", jobs, act=True, assume_yes=True)
        self.assertEqual(jobs.runs, [("apps", True, False, False), ("apps", False, True, False)])
        self.assertEqual(plan["route"]["job"], "apps")
        self.assertEqual(done["route"]["stage"], 1)

    def test_a_job_label_names_its_job_and_passes_the_rest_unchanged(self):
        jobs = FakeJobs()
        with mock.patch.object(router, "route", side_effect=AssertionError("routed")):
            record = ask.ask("agents: start codex in /x", jobs, act=False)
            spaced = ask.ask("  Agents :  start codex in /x", jobs, act=False)
        self.assertEqual(jobs.runs, [("agents", True, False, False)] * 2)
        self.assertEqual(record["request"], "start codex in /x")
        self.assertEqual(spaced["request"], "start codex in /x")
        self.assertEqual(record["route"], {"stage": "forced", "job": "agents",
                                           "note": "the request names the agents job"})

    def test_only_a_runnable_jobs_label_is_taken(self):
        for request in ("tmux: list sessions", "note: close tab 2", "agents:", "close tab 2: now",
                        "http://x: start codex", "agents:\x1fstart codex in /x",
                        "agents:\u2028start codex in /x", "agents\u00a0: start codex"):
            jobs = FakeJobs()
            with self.subTest(request=request), \
                    mock.patch.object(router, "route", return_value=route(1, "panes")) as routed:
                ask.ask(request, jobs, act=False)
            routed.assert_called_once_with(request)

    def test_a_job_label_cannot_contradict_the_chosen_job(self):
        with self.assertRaises(ValueError):
            ask.ask("agents: start codex in /x", FakeJobs(), act=False, job="panes")
        with self.assertRaises(ValueError):
            ask.ask("agents: start codex in /x", FakeJobs(), act=True, route=route(1, "panes"))
        jobs = FakeJobs()
        ask.ask("agents: start codex in /x", jobs, act=True, route=router.Route("forced", "agents"))
        self.assertEqual(jobs.runs, [("agents", False, False, False)])

    def test_no_yes_widens_the_agents_jobs_consent(self):
        jobs = ask.Jobs(lambda job: None, lambda: None, confirm=needle_cli._never, agent=True)
        seen = {}

        def agents(engine, request, options, confirm, cwd=None):
            seen["options"] = options
            return {"status": 0, "items": []}
        with mock.patch.object(needle_cli, "run_agents_request", agents):
            jobs.run("agents", "start codex in /x", dry_run=False, assume_yes=True)
        self.assertFalse(seen["options"].assume_yes)

    def test_none_and_named_jobs_run_nothing(self):
        import desktop_windows
        jobs = FakeJobs()
        with mock.patch.object(router, "route", return_value=route(1, "none")):
            record = ask.ask("what is a monad", jobs, act=True)
        self.assertEqual((record["status"], jobs.runs), (1, []))
        # Inside WSL the desktop is Windows', so a desktop request names the windows job.
        for wsl, job, cli in ((False, "tmux", "kilix-needle tmux"), (False, "pty", "kilix-needle pty"),
                              (False, "desktop", "kilix-needle desktop"), (False, "logs", "kilix-needle logs"),
                              (True, "desktop", "kilix-needle windows"), (True, "pty", "kilix-needle pty")):
            with mock.patch.object(router, "route", return_value=route(0, job, claims=[job])), \
                    mock.patch.object(desktop_windows, "in_wsl", return_value=wsl):
                record = ask.ask("do the thing", jobs, act=True, assume_yes=True)
            self.assertEqual(record["status"], 1)
            self.assertIn(cli, record["hint"])
            self.assertIn(f"for the {cli.split()[-1]} job", record["note"])
            self.assertEqual(jobs.runs, [])

    def test_a_session_list_names_both_controllers_until_one_is_specified(self):
        jobs = FakeJobs()
        for text in ("list sessions", "show sessions"):
            record = ask.ask(text, jobs, act=True, assume_yes=True)
            self.assertEqual(record["route"]["stage"], "clarify")
            self.assertIn("kilix-needle tmux --socket /abs/socket", record["hint"])
            self.assertIn("kilix-needle pty", record["hint"])
            self.assertEqual(jobs.runs, [])
        for text in ("list tmux sessions", "list sessions windows and panes"):
            self.assertEqual(ask.ask(text, jobs, act=True)["route"]["job"], "tmux")

    def test_logs_handoff_is_an_accepted_cli_command(self):
        from needle_logs.cli import _parser
        for term in ("error", "two words", "-option", "don't expand $HOME"):
            request = f'search the session in pane 12 for "{term}"'
            with mock.patch.object(router, "model", side_effect=AssertionError("loaded a router model")):
                record = ask.ask(request, FakeJobs(), act=False)
            self.assertEqual(record["route"]["job"], "logs")
            hint = record["hint"].split("  (MCP:", 1)[0]
            command = shlex.split(hint)
            self.assertEqual(command[:2], ["kilix-needle", "logs"])
            args = _parser().parse_args(command[2:])
            self.assertEqual((args.operation, args.session, args.query), ("search", "12", term))
        self.assertTrue(ask._named("logs", "which recording should I look at?")["hint"].startswith(
            "kilix-needle logs --help "))

    def test_stage_2_plans_quietly_and_never_acts(self):
        jobs = FakeJobs({"system": REFUSED})
        with mock.patch.object(router, "route",
                               return_value=route(2, candidates=["system", "panes"], p=0.5)):
            plan = ask.ask("show me htop", jobs, act=False)
            act = ask.ask("show me htop", jobs, act=True, assume_yes=True)
        self.assertTrue(all(dry and quiet for _job, dry, _yes, quiet in jobs.runs))
        self.assertEqual(plan["route"], {**plan["route"], "stage": 2, "job": "panes"})
        self.assertEqual(act["status"], 1)
        self.assertIn("planned, not run", act["note"])
        self.assertIn("kilix-needle ", act["hint"])

    def test_handoff_commands_preserve_the_request_as_one_shell_argument(self):
        request = 'focus window "Café d\'été"'
        hint = ask._named("desktop", request)["hint"]
        self.assertEqual(shlex.split(hint.split("  (MCP:", 1)[0])[-1], request)
        jobs = FakeJobs({"system": REFUSED})
        with mock.patch.object(router, "route", return_value=route(2, candidates=["system", "panes"])):
            hint = ask.ask(request, jobs, act=True)["hint"]
        command = hint.split("that job: ", 1)[1].split(" (MCP:", 1)[0]
        self.assertEqual(shlex.split(command), ["kilix-needle", request])

    def test_two_or_no_admitting_plans_ask_the_person(self):
        for records in ({}, {"system": REFUSED, "panes": REFUSED}):
            jobs = FakeJobs(records)
            with mock.patch.object(router, "route",
                                   return_value=route(2, candidates=["system", "panes"], p=0.5)):
                record = ask.ask("show me htop", jobs, act=True, assume_yes=True)
            self.assertEqual((record["status"], record["route"]["stage"]), (1, "clarify"))
            self.assertEqual(ask.no_job(record["route"]), bool(records))
            self.assertIn("system: show memory", record["hint"])
            self.assertIn("panes: split right and run htop", record["hint"])

    def test_a_router_failure_fails_closed(self):
        jobs = FakeJobs()
        with mock.patch.object(router, "route", side_effect=RuntimeError("boom")):
            record = ask.ask("anything at all", jobs, act=True, assume_yes=True)
        self.assertEqual((record["status"], record["route"]["stage"]), (1, "clarify"))
        self.assertEqual(jobs.runs, [])

    def test_stage_2_asks_every_candidate_and_takes_the_one_that_admits(self):
        files = {"status": 0, "plan": [{"kind": "find_files"}], "items": []}
        jobs = FakeJobs({"system": REFUSED, "files": files})
        with mock.patch.object(router, "route",
                               return_value=route(2, candidates=["system", "panes", "files"], p=0.5)):
            record = ask.ask("show me htop", jobs, act=False)
        self.assertEqual([run[0] for run in jobs.runs], ["system", "panes", "files"])
        self.assertEqual(record["route"]["stage"], "clarify")       # panes and files both admit
        jobs = FakeJobs({"system": REFUSED, "files": REFUSED})
        with mock.patch.object(router, "route",
                               return_value=route(2, candidates=["system", "panes", "files"], p=0.5)):
            record = ask.ask("show me htop", jobs, act=False)
        self.assertEqual((record["route"]["stage"], record["route"]["job"]), (2, "panes"))

    def test_two_jobs_work_runs_nothing(self):
        jobs = FakeJobs()
        record = ask.ask("split right and open solitaire", jobs, act=True, assume_yes=True)
        self.assertEqual((record["status"], record["route"]["stage"], jobs.runs), (1, "multi", []))
        self.assertIn("its own request", record["note"])
        # The apps grammar would take "split right" as a button after "hide";
        # full-width and mathematical conjunctions are conjunctions to it too.
        for text in ("hide the clock ｔｈｅｎ split right",
                     "hide the clock \U0001d69d\U0001d691\U0001d68e\U0001d697 split right",
                     "close tab 2 && hide the clock"):
            jobs = FakeJobs()
            record = ask.ask(text, jobs, act=True, assume_yes=True)
            self.assertEqual((record["status"], record["route"]["stage"], jobs.runs), (1, "multi", []), text)

    def test_a_default_job_acts_only_when_it_alone_admits_an_unsure_route(self):
        unsure = dict(return_value=route(2, candidates=["system", "panes"], p=0.5))
        jobs = FakeJobs({"system": REFUSED})
        with mock.patch.object(router, "route", **unsure):
            record = ask.ask("close tab 2", jobs, act=True, assume_yes=True, default="panes")
        self.assertEqual(jobs.runs[-1], ("panes", False, True, False))
        self.assertEqual((record["status"], record["route"]["job"]), (0, "panes"))
        for records, why in (({"panes": REFUSED}, "another job admits"),
                             ({}, "two jobs admit")):
            jobs = FakeJobs(records)
            with self.subTest(why), mock.patch.object(router, "route", **unsure):
                record = ask.ask("close tab 2", jobs, act=True, assume_yes=True, default="panes")
            self.assertTrue(all(dry for _job, dry, _yes, _quiet in jobs.runs), why)
            self.assertEqual(record["status"], 1)
        for failure in (dict(side_effect=RuntimeError("boom")),
                        dict(return_value=router.Route("error", None, note="router failed")),
                        dict(return_value=router.Route("error", None, candidates=["panes"],
                                                       note="router failed"))):
            jobs = FakeJobs()
            with self.subTest(failure), mock.patch.object(router, "route", **failure):
                record = ask.ask("close tab 2", jobs, act=True, assume_yes=True, default="panes")
            self.assertEqual(record["status"], 1)
            self.assertTrue(all(dry for _job, dry, _yes, _quiet in jobs.runs))

    def test_a_default_jobs_failing_plan_is_its_answer_when_nothing_admits(self):
        class Failing(FakeJobs):
            def run(self, job, request, **kw):
                if job == "panes":
                    raise LookupError("panes model missing")
                return super().run(job, request, **kw)
        unsure = route(2, candidates=["system", "panes"], p=0.5)
        with mock.patch.object(router, "route", return_value=unsure):
            with self.assertRaisesRegex(LookupError, "panes model"):
                ask.ask("arrange my workspace", Failing({"system": REFUSED}), act=True, default="panes")
            record = ask.ask("arrange my workspace", Failing({"system": REFUSED}), act=True)
        self.assertEqual(record["route"]["stage"], "clarify")

    def test_a_route_context_ends_with_its_request(self):
        self.assertIsNone(history._route.get())
        with history.routed({"stage": 0, "job": "panes"}):
            self.assertEqual(history._route.get()["job"], "panes")
            with history.routed({"stage": 1, "job": "files"}), history.quiet():
                self.assertTrue(history._quiet.get())
            self.assertEqual(history._route.get()["job"], "panes")
        self.assertIsNone(history._route.get())
        with self.assertRaises(RuntimeError), history.routed({"stage": 0, "job": "panes"}), \
                history.quiet():
            raise RuntimeError("job failed")
        self.assertEqual((history._route.get(), history._quiet.get()), (None, False))
        entries = []
        with mock.patch.object(history, "_append",
                               lambda folder, line: entries.append(json.loads(line))):
            with mock.patch.object(router, "route", return_value=route(1, "files")):
                ask.ask("find pdf files in Downloads", FakeJobs(), act=False)
            history.record("panes", "x", None, None, None, needle_cli.Options(),
                           {"status": 0, "items": []}, 0.0)
        self.assertNotIn("route", entries[-1])     # the next, explicit request carries none

    def test_the_history_records_the_route(self):
        entries = []
        with mock.patch.object(history, "_append",
                               lambda folder, line: entries.append(json.loads(line))):
            jobs = FakeJobs()

            class Recording(FakeJobs):
                def run(self, job, request, **kw):
                    history.record(job, request, None, None, None, needle_cli.Options(),
                                   {"status": 0, "items": []}, 0.0)
                    return super().run(job, request, **kw)
            jobs = Recording()
            with mock.patch.object(router, "route", return_value=route(1, "files")):
                ask.ask("find pdf files in Downloads", jobs, act=False)
            with history.quiet():
                history.record("panes", "x", None, None, None, needle_cli.Options(),
                               {"status": 0, "items": []}, 0.0)
        self.assertEqual(len(entries), 1)
        self.assertEqual(entries[0]["route"]["job"], "files")
        self.assertEqual(entries[0]["route"]["stage"], 1)


class Mcp(unittest.TestCase):
    def setUp(self):
        os.environ["KITTY_WINDOW_ID"] = "300"
        self.addCleanup(os.environ.pop, "KITTY_WINDOW_ID", None)

    def call(self, name, **arguments):
        server = mcp_server.Server(lambda job="panes": (_ for _ in ()).throw(AssertionError("model")))
        return server.call_tool(name, arguments)["structuredContent"]

    def test_ask_plan_routes_an_exact_pane_command_and_runs_nothing(self):
        with FakeKilix(desktop()) as fake:
            record = self.call("kilix_ask_plan", request="close tab 2")
            self.assertEqual([c for c in fake.calls() if c[0][0] not in ("ls", "list")], [])
        self.assertEqual((record["route"]["stage"], record["route"]["job"]), (0, "panes"))
        self.assertEqual(record["items"][0]["outcome"], "would")

    def test_ask_act_takes_exactly_the_panes_jobs_consent(self):
        with FakeKilix(desktop()) as fake:
            refused = self.call("kilix_ask_act", request="close tab 2")
            self.assertEqual([c for c in fake.calls() if c[0][0] not in ("ls", "list")], [])
            done = self.call("kilix_ask_act", request="close tab 2", confirm_risky=True)
            self.assertEqual(len([c for c in fake.calls() if c[0][0] == "close-tab"]), 1)
        self.assertEqual(refused["items"][0]["outcome"], "skipped")
        self.assertEqual(done["items"][0]["outcome"], "done")

    def test_routed_file_read_reports_the_same_mcp_error_as_a_direct_read(self):
        server = mcp_server.Server(lambda job="panes": None)
        with tempfile.TemporaryDirectory() as folder, mock.patch("agents_kilix.calling_cwd", return_value=None):
            for exists in (False, True):
                if exists:
                    (Path(folder) / "readme.txt").write_text("hello")
                request = f'preview "readme.txt" in {folder}'
                direct = server.call_tool("kilix_files_read", {"request": request})
                routed = server.call_tool("kilix_ask_act", {"request": "files: " + request})
                self.assertEqual(direct["isError"], not exists, direct)
                self.assertEqual(routed["isError"], direct["isError"], routed)
                self.assertEqual(routed["structuredContent"]["status"], direct["structuredContent"]["status"])

    def test_routed_file_scope_uses_the_caller_and_requires_it_for_relative_paths(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            caller = root / "caller"
            caller.mkdir()
            (caller / "marker.txt").write_text("caller")
            (root / "marker.txt").write_text("server")
            with mock.patch("os.getcwd", return_value=str(root)), \
                    mock.patch("agents_kilix.calling_cwd", return_value=str(caller)):
                record = self.call("kilix_ask_act", request='files: preview "marker.txt" in here')
                self.assertEqual(record["observation"]["results"][0]["text"], "caller")
            with mock.patch("agents_kilix.calling_cwd", return_value=None):
                for tool in ("kilix_ask_act", "kilix_ask_plan"):
                    for scope in ("here", "this folder", "./caller"):
                        record = self.call(tool, request=f'files: preview "marker.txt" in {scope}')
                        self.assertEqual(record["status"], 1)
                        self.assertIsNone(record["observation"])
                        self.assertIn("absolute directory", record["note"])

    def test_ask_tools_refuse_other_arguments(self):
        server = mcp_server.Server(lambda job="panes": None)
        with self.assertRaises(ValueError):
            server.call_tool("kilix_ask_plan", {"request": "x", "confirm_risky": True})
        with self.assertRaises(ValueError):
            server.call_tool("kilix_ask_act", {"request": "x", "socket": "/tmp/s"})
        with self.assertRaises(ValueError):
            server.call_tool("kilix_ask_act", {"request": "  "})

    def test_only_a_real_true_is_consent(self):
        server = mcp_server.Server(lambda job="panes": None)
        with FakeKilix(desktop()) as fake:
            for consent in ("true", "false", 1, 0, None, [True], {"yes": True}):
                with self.subTest(consent), self.assertRaises(ValueError):
                    server.call_tool("kilix_ask_act", {"request": "close tab 2",
                                                       "confirm_risky": consent})
            self.assertEqual([c for c in fake.calls() if c[0][0] not in ("ls", "list")], [])


class Cli(unittest.TestCase):
    def setUp(self):
        os.environ["KITTY_WINDOW_ID"] = "300"
        self.addCleanup(os.environ.pop, "KITTY_WINDOW_ID", None)

    def main(self, argv, stdin=""):
        saved = sys.stdin, sys.stdout
        sys.stdin, sys.stdout = io.StringIO(stdin), io.StringIO()
        try:
            status = needle_cli.main(argv)
            return status, sys.stdout.getvalue()
        finally:
            sys.stdin, sys.stdout = saved

    def test_the_no_verb_default_answers_with_panes_when_only_panes_admits(self):
        unsure = route(2, candidates=["system", "panes"], p=0.5)
        with FakeKilix(desktop()), mock.patch.object(router, "route", return_value=unsure):
            status, out = self.main(["--dry-run", "close tab 2"])
            status_json, out_json = self.main(["--dry-run", "--json", "close tab 2"])
        with FakeKilix(desktop()):
            _s, panes = self.main(["panes", "--dry-run", "close tab 2"])
        self.assertEqual((status, out), (0, panes))         # exactly the panes job's output
        record = json.loads(out_json)
        self.assertEqual((record["route"]["stage"], record["route"]["job"]), (2, "panes"))
        with FakeKilix(desktop()) as fake, mock.patch.object(router, "route", return_value=unsure):
            status, _out = self.main(["--agent", "--yes", "close tab 2"])
            closed = [c for c in fake.calls() if c[0][0] == "close-tab"]
        self.assertEqual((status, len(closed)), (0, 1))     # as before routing

    def test_an_unsure_human_route_stops_at_the_only_admitted_plan(self):
        for text in ("close tab 2", "split right"):
            unsure = route(2, candidates=["panes", "files"], p=0.5)
            with FakeKilix(desktop()) as fake, mock.patch.object(router, "route", return_value=unsure):
                status, out = self.main(["--yes", "--json", text])
                self.assertEqual(status, 1)
                self.assertIn("planned, not run", json.loads(out)["note"])
                self.assertEqual(fake.calls(), [])

    def test_the_no_verb_default_never_acts_on_a_clarification_or_a_failure(self):
        cases = {"clarification": dict(return_value=route(2, candidates=["system", "agents"], p=0.5)),
                 "router error": dict(side_effect=RuntimeError("boom")),
                 "error route": dict(return_value=router.Route("error", None, note="digest")),
                 "two jobs": dict(return_value=router.Route("multi", None, candidates=["panes", "apps"]))}
        for name, how in cases.items():
            with self.subTest(name), FakeKilix(desktop()) as fake, \
                    mock.patch.object(router, "route", **how), \
                    mock.patch.object(ask.Jobs, "run", side_effect=lambda job, *a, **k:
                                      {"status": 0, "items": [{"outcome": "would"}]}
                                      if job == "agents" else {"status": 1, "items": []}):
                status, out = self.main(["--agent", "--yes", "--json", "close tab 2"])
                self.assertEqual([c for c in fake.calls() if c[0][0] not in ("ls", "list")], [])
            record = json.loads(out)
            self.assertEqual(status, 1, name)
            self.assertIsNone(record["route"]["job"] if name != "clarification" else None)
            if name in ("router error", "error route"):
                self.assertIn("kilix-needle panes", record["hint"])

    def test_the_no_verb_default_sends_a_sure_route_elsewhere(self):
        with mock.patch.object(router, "route", return_value=route(1, "none")):
            status, out = self.main(["--json", "what is the capital of france"])
        record = json.loads(out)
        self.assertEqual((status, record["route"]["job"]), (1, "none"))

    def test_the_panes_verb_is_not_routed(self):
        with FakeKilix(desktop()), mock.patch.object(router, "route",
                                                      side_effect=AssertionError("routed")):
            status, out = self.main(["panes", "--dry-run", "close tab 2"])
        self.assertEqual(status, 0)
        self.assertIn("would close", out)

    def test_interactive_acts_only_on_yes(self):
        with FakeKilix(desktop()) as fake, mock.patch.object(sys, "stdin") as stdin:
            stdin.isatty.return_value = True
            stdin.readline.return_value = "n\n"
            saved = sys.stdout
            sys.stdout = io.StringIO()
            try:
                declined = ask.main(["--interactive", "close tab 2"])
                out = sys.stdout.getvalue()
                stdin.readline.return_value = "y\n"
                accepted = ask.main(["--interactive", "--", "close tab 2"])
            finally:
                sys.stdout = saved
            closed = [c for c in fake.calls() if c[0][0] == "close-tab"]
        self.assertEqual(declined, 1)
        self.assertIn("route: panes", out)
        self.assertIn("not run", out)
        self.assertEqual(accepted, 0)
        self.assertEqual(len(closed), 1)

    def test_interactive_acts_on_a_labelled_request_only_on_yes(self):
        for answer, wanted_status, wanted_closes in (("n\n", 1, 0), ("y\n", 0, 1)):
            with self.subTest(answer=answer), FakeKilix(desktop()) as fake, \
                    mock.patch.object(sys, "stdin") as stdin, \
                    mock.patch.object(router, "route", side_effect=AssertionError("routed")):
                stdin.isatty.return_value = True
                stdin.readline.return_value = answer
                saved, sys.stdout = sys.stdout, io.StringIO()
                try:
                    status = ask.main(["--interactive", "panes: close tab 2"])
                    out = sys.stdout.getvalue()
                finally:
                    sys.stdout = saved
                closed = [c for c in fake.calls() if c[0][0] == "close-tab"]
            self.assertEqual(status, wanted_status)
            self.assertEqual(len(closed), wanted_closes)
            self.assertIn("route: panes (the request names the panes job)", out)

    def test_interactive_takes_only_y_or_yes(self):
        for answer in ("yesterday\n", "ye\n", "\n", "n\n", "y es\n", "no yes\n"):
            with self.subTest(answer), FakeKilix(desktop()) as fake, \
                    mock.patch.object(sys, "stdin") as stdin:
                stdin.isatty.return_value = True
                stdin.readline.return_value = answer
                saved, sys.stdout = sys.stdout, io.StringIO()
                try:
                    status = ask.main(["--interactive", "close tab 2"])
                finally:
                    sys.stdout = saved
                self.assertEqual([c for c in fake.calls() if c[0][0] == "close-tab"], [])
            self.assertEqual(status, 1)

    def test_interactive_cannot_force_a_job_or_a_yes(self):
        for extra in (["--job", "panes"], ["--agent"], ["--yes"], ["--json"]):
            with self.subTest(extra), FakeKilix(desktop()) as fake, \
                    mock.patch.object(sys, "stdin") as stdin, \
                    mock.patch.object(sys, "stderr", io.StringIO()):
                stdin.isatty.return_value = True
                stdin.readline.return_value = "y\n"
                with self.assertRaises(SystemExit) as caught:
                    ask.main(["--interactive", *extra, "close tab 2"])
                self.assertEqual(caught.exception.code, 2)
                self.assertEqual([c for c in fake.calls() if c[0][0] not in ("ls", "list")], [])

    def test_an_interrupted_ask_exits_1(self):
        with mock.patch.object(ask, "interactive", side_effect=KeyboardInterrupt), \
                mock.patch.object(sys, "stderr", io.StringIO()):
            self.assertEqual(ask.main(["--interactive", "close tab 2"]), 1)

    def test_interactive_never_offers_yes_for_an_unsure_route(self):
        unsure = route(2, candidates=["system", "panes"], p=0.5)
        with FakeKilix(desktop()) as fake, mock.patch.object(router, "route", return_value=unsure), \
                mock.patch.object(ask, "_yes", side_effect=AssertionError("asked")):
            saved = sys.stdout
            sys.stdout = io.StringIO()
            try:
                status = ask.main(["--interactive", "close tab 2"])
            finally:
                sys.stdout = saved
            self.assertEqual([c for c in fake.calls() if c[0][0] == "close-tab"], [])
        # The panes plan admits "close tab 2", so a plan was shown: not "no job".
        self.assertEqual(status, 1)

    def test_no_job_has_its_own_status_and_every_other_failure_stays_1(self):
        cases = (
            ("none", route(1, "none"), ask.NO_JOB),
            ("unsure, no plan admits it", route(2, candidates=["system", "panes"], p=0.5), ask.NO_JOB),
            ("two jobs", router.Route("multi", None, candidates=["panes", "apps"]), 1),
            ("two admitted jobs", route(2, candidates=["pty", "tmux"], claims=["pty", "tmux"]), 1),
            ("router error", router.Route("error", None, note="router failed"), 1),
        )
        # A plan that admits the request is covered by the unsure-route test above.
        refuse = {"status": 1, "items": []}
        for name, chosen, wanted in cases:
            plans = lambda job, *a, **k: refuse  # noqa: E731
            for mode in (["--interactive"], ["--yes"]):
                with self.subTest(name=name, mode=mode), FakeKilix(desktop()) as fake, \
                        mock.patch.object(router, "route", return_value=chosen), \
                        mock.patch.object(ask, "_yes", side_effect=AssertionError("asked")), \
                        mock.patch.object(ask.Jobs, "run", side_effect=plans):
                    saved, sys.stdout = sys.stdout, io.StringIO()
                    try:
                        status = ask.main([*mode, "--", "what is the capital of france"])
                    finally:
                        sys.stdout = saved
                    self.assertEqual([c for c in fake.calls() if c[0][0] not in ("ls", "list")], [])
                self.assertEqual(status, wanted, (name, mode))
        # Plans, JSON records and agents keep their old statuses.
        for extra in (["--plan"], ["--json"], ["--agent", "--yes"], ["--yes", "--json"]):
            with self.subTest(extra=extra), FakeKilix(desktop()), \
                    mock.patch.object(router, "route", return_value=route(1, "none")):
                saved, sys.stdout = sys.stdout, io.StringIO()
                try:
                    status = ask.main([*extra, "what is the capital of france"])
                finally:
                    sys.stdout = saved
            self.assertEqual(status, 1, extra)

    def test_an_inventory_read_is_shown_without_asking(self):
        with FakeKilix(desktop()) as fake, mock.patch.object(ask, "_yes", side_effect=AssertionError("asked")):
            saved, sys.stdout = sys.stdout, io.StringIO()
            try:
                status = ask.main(["--interactive", "list my panes"])
                out = sys.stdout.getvalue()
            finally:
                sys.stdout = saved
            self.assertEqual([c for c in fake.calls() if c[0][0] not in ("ls", "list")], [])
        self.assertEqual(status, 0)
        self.assertIn("done: pane", out)
        self.assertNotIn("not run", out)
        # A plan that would act still asks, even next to a read.
        with FakeKilix(desktop()), mock.patch.object(ask, "_yes", return_value=False) as asked:
            saved, sys.stdout = sys.stdout, io.StringIO()
            try:
                self.assertEqual(ask.main(["--interactive", "close tab 2"]), 1)
            finally:
                sys.stdout = saved
        asked.assert_called_once()
        # Only the inventory's own reads count; any other "done" still asks.
        done = {"status": 0, "items": [{"kind": "close_tab", "args": {}, "outcome": "done", "summary": "x"}]}
        with FakeKilix(desktop()), mock.patch.object(router, "route", return_value=route(1, "panes")), \
                mock.patch.object(ask.Jobs, "run", return_value=done), \
                mock.patch.object(ask, "_yes", return_value=False) as asked:
            saved, sys.stdout = sys.stdout, io.StringIO()
            try:
                self.assertEqual(ask.main(["--interactive", "close tab 2"]), 1)
            finally:
                sys.stdout = saved
        asked.assert_called_once()

    def test_a_declined_plan_is_not_no_job(self):
        with FakeKilix(desktop()), mock.patch.object(sys, "stdin") as stdin:
            stdin.isatty.return_value = True
            stdin.readline.return_value = "n\n"
            saved, sys.stdout = sys.stdout, io.StringIO()
            try:
                status = ask.main(["--interactive", "close tab 2"])
            finally:
                sys.stdout = saved
        self.assertEqual(status, 1)


if __name__ == "__main__":
    unittest.main()
