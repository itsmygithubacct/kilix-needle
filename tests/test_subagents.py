"""Fresh tmux launches use the same admission path in the CLI, Ask and MCP."""
from contextlib import redirect_stdout
import io
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest import mock

import support  # noqa: F401

import agents
import agents_kilix
import commands_ask
import mcp_server
import needle_cli
import router


class Subagents(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory(prefix="trusted space ")
        self.addCleanup(directory.cleanup)
        self.cwd = str(Path(directory.name).resolve())
        self.request = ("start a Claude subagent named Review-1 here with model "
                        "claude-opus-5-5 and medium effort to review the  change")
        self.call = {"name": "subagent", "arguments": {
            "agent": "claude", "session": "Review-1", "dir": "here",
            "model": "claude-opus-5-5", "effort": "medium", "prompt": "review the  change"}}

    def test_training_forms_and_new_variants_are_exact_without_a_model(self):
        path = Path(__file__).resolve().parents[1] / "evals/router/agents-tmux.jsonl"
        requests = [json.loads(row)["request"] for row in path.read_text().splitlines()]
        self.assertEqual(len(set(requests)), 36)
        requests += [
            self.request, "create a Codex sub-agent called Doc_2 in /work/src: Review tests",
            "spawn a tmux agent called check using Grok here",
            "open Claude in a new tmux session named docs with low effort",
            "tb-agent triage grok --new -C ~/repo --prompt Inspect the last patch",
            "launch a codex subagent named tests in the needle repo",
            "start a new tmux session named build running Claude here",
            "launch a subagent named inspect using Codex here",
            "run a Grok agent in tmux named regressions",
            "start a Claude subagent via tb-agent named audit",
            "open a new tmux session with Codex in ~/work",
            "spawn Grok in tmux",
        ]
        with mock.patch.object(router, "model", side_effect=AssertionError("no classifier")):
            for request in requests:
                with self.subTest(request=request):
                    route = router.route(request)
                    self.assertEqual((route.stage, route.job), (0, "agents"))
                    self.assertFalse(commands_ask.Session.recognizes(request))
                    calls = agents.exact_calls(request)
                    self.assertTrue(calls)
                    self.assertEqual([c["name"] for c in calls], ["subagent"])
        self.assertEqual(agents.exact_calls(self.request), [self.call])
        self.assertEqual(agents.exact_calls("start codex in /work")[0]["name"], "agent")

    def test_a_proposal_cannot_change_or_drop_any_field(self):
        for key in self.call["arguments"]:
            for change in (True, False):
                with self.subTest(key=key, change=change):
                    args = dict(self.call["arguments"])
                    if change:
                        args[key] = "other"
                    else:
                        del args[key]
                    result, = agents.interpret(self.request, [dict(self.call, arguments=args)])
                    self.assertIsInstance(result, agents.Refusal)
        for bad in (dict(self.call, name="agent"),
                    dict(self.call, arguments=dict(self.call["arguments"], attach=True))):
            result, = agents.interpret(self.request, [bad])
            self.assertIsInstance(result, agents.Refusal)

    def test_unknown_forms_do_not_turn_into_pane_launches_or_load_a_model(self):
        engine = mock.Mock()
        for request in ("tb-agent bad.name codex", "tb-agent a:1 grok", "tb-agent -x claude",
                        "tb-agent bad qwen", "tb-agent test codex -- --yolo",
                        "tb-agent job claude --prompt /quit", "tb-agent job codex --prompt -",
                        "tb-agent check grok -C /work/../other", "tb-agent check grok; whoami",
                        "start a codex subagent named a && echo x",
                        "open codex in a tmux session named",
                        "start a claude subagent in /work with model --help",
                        "start a grok subagent with uncertain effort",
                        "start a Claude subagent named name to exit",
                        "launch a Grok subagent here to review the changes and start a Codex subagent",
                        "run a Codex subagent here to " + "é" * 513,
                        "run a Codex subagent here to test\u202eex",
                        "start a Claude subagent\nhere", "run a grok subagent\tin /work"):
            with self.subTest(request=request), mock.patch.object(agents_kilix, "perform") as act:
                self.assertIsNone(agents.exact_calls(request))
                record = needle_cli.run_agents_request(engine, request, needle_cli.Options(), cwd=self.cwd)
                self.assertEqual(record["status"], 1)
                act.assert_not_called()
        engine.complete.assert_not_called()

    def test_cli_baseline_rejects_other_jobs_without_loading_the_runtime(self):
        for request in ("do some unspecified work", "kilix-needle apps open a game"):
            with redirect_stdout(io.StringIO()) as log, \
                    mock.patch.object(needle_cli, "open_runtime", side_effect=AssertionError()):
                code = needle_cli.main(["agents", "--baseline", "--json", request])
                self.assertEqual(code, 1)
                self.assertFalse(json.loads(log.getvalue())["items"])

    def test_preview_preserves_provider_options_and_sends_nothing(self):
        for provider, flags in (("Claude", ["--effort", "high"]),
                                ("Codex", ["-c", 'model_reasoning_effort="high"']),
                                ("Grok", ["--reasoning-effort", "high"])):
            request = f"launch a {provider} subagent here with high effort to review tests"
            with mock.patch.object(subprocess, "run") as run:
                result = needle_cli.run_agents_request(None, request,
                                                       needle_cli.Options(dry_run=True), cwd=self.cwd)
                run.assert_not_called()
            entry, = result["items"]
            self.assertEqual(entry["outcome"], "would")
            self.assertEqual(entry["argv"], ["tb-agent", provider.lower() + "-<auto>",
                                             provider.lower(), "--new", "-C", self.cwd,
                                             "--timeout", "120", "--prompt", "-", "--", *flags])
            self.assertIn("bypasses approval", entry["summary"])

    def reply(self, **changes):
        data = dict(ok=True, created=True, launched=True, state="prompt_sent",
                    ready=False, idle=False, prompt_sent=True, permissions_bypassed=True,
                    agent="claude", session="Review-1", pid=123, pane="Review-1:0.0", cwd=self.cwd)
        data.update(changes)
        return subprocess.CompletedProcess([], 0, json.dumps(data), "")

    def test_mcp_plan_and_act_use_the_callers_directory_and_stdin(self):
        server = mcp_server.Server(lambda *args: self.fail("loaded runtime"))
        with mock.patch.object(agents_kilix, "calling_cwd", return_value=self.cwd), \
                mock.patch.object(subprocess, "run", return_value=self.reply()) as run:
            plan = server.call_tool("kilix_agents_plan", {"request": self.request})["structuredContent"]
            run.assert_not_called()
            act = server.call_tool("kilix_agents_act", {"request": self.request})["structuredContent"]
            run.assert_called_once()
        self.assertEqual(act["status"], 0)
        self.assertEqual(act["items"][0]["tmux_pane"], "Review-1:0.0")
        self.assertEqual(run.call_args.args[0], plan["items"][0]["argv"])
        self.assertEqual(run.call_args.kwargs["input"], "review the  change")
        self.assertNotIn("review the  change", run.call_args.args[0])
        self.assertFalse(run.call_args.kwargs.get("shell"))
        with mock.patch.object(agents_kilix, "calling_cwd",
                               side_effect=agents_kilix.AgentsError("unknown")), \
                mock.patch.object(subprocess, "run") as run:
            refused = server.call_tool("kilix_agents_act", {"request": self.request})
            self.assertEqual(refused["structuredContent"]["status"], 1)
            run.assert_not_called()

    def test_bad_receipts_and_errors_never_echo_terminal_data_or_retry(self):
        bad = [self.reply(**{key: value}) for key, value in
               (("session", "other"), ("created", False), ("launched", False),
                ("cwd", "/wrong"), ("agent", "grok"), ("pid", True), ("pane", "x:0.0"),
                ("state", "ready"), ("prompt_sent", False), ("permissions_bypassed", False))]
        bad += [subprocess.CompletedProcess([], code, '{"screen":"PRIVATE"}', "PRIVATE")
                for code in (0, 1, 3, 4, 5, 6)]
        bad += [subprocess.CompletedProcess([], 0, "PRIVATE", "PRIVATE")]
        for result in bad:
            with mock.patch.object(subprocess, "run", return_value=result) as run:
                record = needle_cli.run_agents_request(None, self.request, needle_cli.Options(), cwd=self.cwd)
                run.assert_called_once()
            self.assertEqual(record["status"], 1)
            self.assertNotIn("PRIVATE", json.dumps(record))
            if result.returncode == 3:
                self.assertEqual(record["items"][0]["state"], "login_required")
            if result.returncode == 6:
                self.assertEqual(record["items"][0]["state"], "conflict")
