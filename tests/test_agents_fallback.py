"""A proposal cannot add a missing reading. A different spelling can still match one."""
import os
import unittest
from unittest.mock import Mock, patch

import support  # noqa: F401
import agents
import agents_kilix
import ask
import commands_ask
import commands_contract
import history
import mcp_server
import needle_cli


class AgentFallback(unittest.TestCase):
    unreadable = ("do not start codex in /work", "if ready start codex in /work",
                  "start codex in /work, cancel that", "tell codex in /work:",
                  "tell pane 7: /exit", "tell codex in pane 7 (bad label!): go",
                  "message only the existing session in pane 7. Do not start a new agent. Send: go")

    def test_an_absent_reading_rejects_even_well_formed_proposals(self):
        proposals = [
            {"name": "agent", "arguments": {"agent": "codex", "dir": "/work"}},
            {"name": "tell", "arguments": {"session": "codex@/work", "text": "go"}},
            {"name": "wait", "arguments": {"session": "codex@/work", "for": "idle"}},
            {"name": "subagent", "arguments": {"agent": "codex", "dir": "here"}},
        ]
        for text in self.unreadable:
            with self.subTest(text=text):
                self.assertIsNone(agents.parse(text, None))
                for calls in [[], proposals, *([call] for call in proposals)]:
                    results = agents.interpret(text, calls)
                    self.assertFalse(any(isinstance(r, agents.Action) for r in results))
                self.assertFalse(commands_contract.admit(
                    text, [{"name": "start_codex", "arguments": {"directory": "/work"}}],
                    published=True).actions)

    def test_neither_history_nor_unreadable_input_loads_an_engine(self):
        loader = Mock(side_effect=AssertionError("unexpected model"))
        server = mcp_server.Server(loader)
        self.addCleanup(server.close)
        requests = (*self.unreadable, "open codex in /work: check\nfirst", "x" * 2049)
        with patch.object(agents_kilix, "calling_cwd", return_value="/work"), \
                patch.object(agents_kilix, "perform") as run, \
                patch.dict(os.environ, {"KILIX_NEEDLE_HISTORY": "1"}), \
                patch.object(history, "_append") as append:
            for tool, prefix in (("kilix_agents_act", ""), ("kilix_ask_plan", "agents: ")):
                for text in requests:
                    with self.subTest(tool=tool, text=text):
                        result = server.call_tool(tool, {"request": prefix + text})
                        self.assertTrue(result["isError"])
                        self.assertEqual(result["structuredContent"]["status"], 1)
                        self.assertTrue(result["structuredContent"]["note"])
            self.assertEqual(append.call_count, 2 * len(requests))
        run.assert_not_called()
        loader.assert_not_called()

    def test_a_parsed_but_unmatched_resume_still_gets_a_checked_proposal(self):
        # The matcher removes a trailing "session" from a proposed title.
        text = "resume codex session titled issue session in /work"
        self.assertIsNotNone(agents.parse(text, None))
        self.assertIsNone(agents.exact_calls(text))
        engine = Mock(label="stub")
        plan = needle_cli.Options(dry_run=True)
        with patch.object(agents_kilix, "perform", return_value=[]) as perform:
            record = needle_cli.run_agents_request(engine, text, plan, baseline=True)
            self.assertEqual(record["status"], 1)
            engine.complete.assert_not_called()
            for resume, status in (("wrong session", 1), ("issue session session", 0)):
                engine.complete.return_value = {"function_calls": [
                    {"name": "agent", "arguments": {"dir": "/work", "agent": "codex",
                                                    "resume": resume}}]}
                record = needle_cli.run_agents_request(engine, text, plan)
                self.assertEqual(record["status"], status)
            self.assertEqual(engine.complete.call_count, 2)
            perform.assert_called_once()
            self.assertEqual(perform.call_args.args[0][0].args["resume"], "issue session")

    def test_shared_ask_keeps_the_reason_without_a_second_proposal(self):
        provider = Mock(side_effect=AssertionError("unexpected command model"))
        session = commands_ask.Session("lfm2", provider=provider)
        jobs = ask.Jobs(lambda job: commands_ask.NoProposal(), None, agent=True,
                        confirm=needle_cli._never, commands=session)
        result = ask.ask("agents: tell pane 7:", jobs, act=False)
        self.assertEqual(result["status"], 1)
        self.assertIn("text is missing", result["note"])
        provider.assert_not_called()


if __name__ == "__main__":
    unittest.main()
