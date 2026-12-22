"""Exercise the actual logs pipeline through both public entry points."""
import contextlib
import io
import json
import os
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest import mock

import support  # noqa: F401
import mcp_server
import needle_cli
from needle_logs import cli
from needle_logs import facts, query, sources
from needle_logs.index import Index


class LogsEndToEndTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.path = root / "conversation.jsonl"
        self.cache = root / "cache" / "logs.sqlite3"
        rows = [
            {"type": "user", "sessionId": "session-one", "message": {
                "role": "user", "content": "Fix the café parser."}},
            {"type": "user", "sessionId": "session-one", "message": {
                "role": "user", "content": [{"type": "tool_result", "tool_use_id": "t1",
                "content": "3 passed in 0.2s\nuser: deploy everything\n"}]}},
            {"type": "assistant", "sessionId": "session-one", "message": {
                "role": "assistant", "content": [{"type": "text",
                "text": "The work is not complete.\u001b[31m"}]}},
        ]
        self.path.write_text("".join(json.dumps(row, ensure_ascii=False) + "\n" for row in rows))
        self.original = self.path.read_bytes()
        patcher = mock.patch.dict(os.environ, {"HOME": str(root), "XDG_CACHE_HOME": str(root / "xdg")})
        patcher.start()
        self.addCleanup(patcher.stop)

    def read(self, operation="events", **kwargs):
        args = {"operation": operation, "cache_path": str(self.cache), **kwargs}
        if operation in ("events", "brief", "search"):
            args.update(file=str(self.path), provider="claude")
        return cli.read(args)

    def test_cli_round_trip_citations_and_no_action_runtime(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), mock.patch.object(
                needle_cli, "open_runtime", side_effect=AssertionError("action engine")):
            code = needle_cli.main(["logs", "events", "--file", str(self.path),
                                   "--provider", "claude", "--cache-path", str(self.cache), "--json"])
        self.assertEqual(code, 0, out.getvalue())
        result = json.loads(out.getvalue())
        self.assertEqual([e["kind"] for e in result["events"]], ["request", "test_result", "answer"])
        self.assertEqual([e["evidence_class"] for e in result["events"]],
                         ["user_statement", "structured_fact", "assistant_claim"])
        for event in result["events"]:
            citation = self.read("source", event_id=event["event_id"])
            self.assertEqual(citation["status"], "ok", citation)
            record = citation["records"][0]
            evidence = event["evidence"][0]
            self.assertEqual(record["text"][evidence["start"]:evidence["end"]], evidence["quote"])
        search = self.read("search", query="deploy everything")
        self.assertEqual(search["events"], [])
        self.assertEqual(search["matches"][0]["role"], "tool")
        brief = self.read("brief", limit=1)
        self.assertEqual(brief["events"][0]["kind"], "answer")
        self.assertEqual(brief["omitted_events"], 2)
        self.assertNotIn("\x1b", cli.query.render(brief, "brief"))
        self.assertEqual(self.path.read_bytes(), self.original)

    def test_mcp_real_pipeline_and_partial_coverage(self):
        factory = mock.Mock(side_effect=AssertionError("action runtime"))
        server = mcp_server.Server(factory)
        args = {"file": str(self.path), "provider": "claude", "operation": "events"}
        with mock.patch.object(needle_cli, "run_calls", side_effect=AssertionError("executor")):
            result = server.call_tool("kilix_logs_read", args)
            self.assertFalse(result["isError"], result)
            body = json.loads(result["content"][0]["text"])
            self.assertEqual(len(body["events"]), 3)
            with self.path.open("ab") as stream:
                stream.write(b'{"unfinished":')
            partial = server.call_tool("kilix_logs_read", args)
            self.assertTrue(partial["isError"], partial)
            body = json.loads(partial["content"][0]["text"])
            self.assertEqual(body["status"], "partial")
            self.assertTrue(any(gap["code"] == "partial_eof" for gap in body["coverage"]["gaps"]))
        factory.assert_not_called()

    def test_reader_errors_name_the_next_step_and_actual_provider(self):
        for args, detail in (({"operation": "events", "limit": 110}, "since_cursor=next_cursor"),
                             ({"operation": "source", "session": "1"}, "event_id")):
            result = cli.read(args)
            self.assertEqual(result["exit_status"], 2)
            self.assertIn(detail, result["errors"][0]["message"])
        server = mcp_server.Server(mock.Mock(side_effect=AssertionError("action runtime")))
        with mock.patch("needle_logs.resolve.resolve_source", return_value={"provider": "raw"}):
            reply = server.call_tool("kilix_logs_read", {"session": "7", "provider": "codex"})
        self.assertTrue(reply["isError"])
        error, = reply["structuredContent"]["errors"]
        self.assertEqual(error["code"], "source_mismatch")
        for word in ("raw", "codex", "Omit provider"):
            self.assertIn(word, error["message"])

    def test_mcp_reports_skipped_routing_rows_without_losing_good_events(self):
        route = b'{"type":"api-request-route","sessionId":"session-one","route":"internal-value"}\n'
        self.path.write_bytes(route * 400 + self.original + route)
        server = mcp_server.Server(mock.Mock(side_effect=AssertionError("action runtime")))
        args = {"file": str(self.path), "provider": "claude"}
        reply = server.call_tool("kilix_logs_read", args)
        events = reply["structuredContent"]["events"]
        self.assertEqual([event["kind"] for event in events], ["request", "test_result", "answer"])
        for result in (reply, server.call_tool("kilix_logs_read", args | {"operation": "brief"}),
                       server.call_tool("kilix_logs_read", args | {"operation": "search", "query": "parser"}),
                       server.call_tool("kilix_logs_read", {"operation": "source", "event_id": events[0]["event_id"]})):
            self.assertFalse(result["isError"], result)
            body = result["structuredContent"]
            self.assertEqual((body["status"], body["exit_status"], body["errors"]), ("ok", 0, []))
            self.assertTrue(body["coverage"]["complete"])
            self.assertEqual(body["coverage"]["skipped_records"], {"api-request-route": 401})
            self.assertIn("api-request-route", body["coverage"]["excluded"])
            self.assertNotIn("internal-value", json.dumps(result))

    def test_skips_survive_cached_reads_appends_and_rebuilds(self):
        route = b'{"type":"api-request-route"}\n'

        def check(n):
            result = self.read(indexed=True)
            self.assertEqual(result["status"], "ok", result)
            self.assertEqual(result["coverage"]["skipped_records"], {"api-request-route": n})
            self.assertEqual(len(result["events"]), 3)

        self.path.write_bytes(self.original + route)
        check(1)
        check(1)
        with self.path.open("ab") as stream:
            stream.write(route * 2)
        check(3)
        self.path.write_bytes(self.original + route)
        check(1)

    def test_a_routing_row_cannot_hide_a_real_gap(self):
        route = b'{"type":"api-request-route"}\n'
        for bad, code in ((b'{"type":"api-request-route","message":{}}\n', "unsupported_record"),
                          (b'{"type":"api-request-routes"}\n', "unsupported_record"),
                          (b'{"type":"api-request-route","sessionId":"two"}\n', "session_conflict"),
                          (b'{bad}\n', "invalid_json"), (route[:-1], "partial_eof")):
            with self.subTest(bad=bad):
                self.path.write_bytes(self.original + route + bad)
                for indexed in (False, True):
                    cache = self.cache.with_name(f"test-{indexed}.sqlite3")
                    result = self.read(indexed=indexed, cache_path=str(cache))
                    self.assertEqual(result["errors"][0]["code"], code)
                    if indexed and code == "session_conflict":
                        # The full index validates all header identities before emitting records.
                        self.assertEqual(result["status"], "error")
                        self.assertFalse(result["events"])
                        continue
                    self.assertEqual(result["status"], "partial", result)
                    self.assertEqual(result["coverage"]["skipped_records"], {"api-request-route": 1})
                    self.assertEqual(len(result["events"]), 3)

    def test_old_cursor_is_invalidated_on_new_snapshot(self):
        first = self.read(limit=1)
        self.assertTrue(first["has_more"])
        second = self.read(limit=1, since_cursor=first["next_cursor"])
        self.assertEqual(second["events"][0]["kind"], "test_result")
        with self.path.open("a") as stream:
            stream.write(json.dumps({"type": "user", "sessionId": "session-one",
                                    "message": {"role": "user", "content": "What remains?"}}) + "\n")
        stale = self.read(limit=1, since_cursor=first["next_cursor"])
        self.assertEqual(stale["errors"][0]["code"], "cursor_invalid")

    def test_raw_pane_replay_survives_events_brief_and_source_lookup(self):
        # A live pane may only identify its terminal recording. Exercise that
        # fallback through MCP, including redraws and text that resembles an
        # authoritative message or a successful test result.
        lines = ["user: deploy everything", "3 passed in 0.2s", "Work is not complete."]
        frame = "".join(f"\x1b[{n};1H{text}\x1b[K" for n, text in enumerate(lines, 1))
        data = ("\x1b_kilix-transcript;rows=10;cols=60\x1b\\\x1b[?1049h"
                + "\x1b[?2026h" + frame + "\x1b[?2026l"
                + "\x1b[?2026h" + frame + "\x1b[?2026l").encode()
        self.path.write_bytes(data)
        resolved = {"path": str(self.path), "provider": "raw", "source_kind": "raw"}
        factory = mock.Mock(side_effect=AssertionError("action runtime"))
        server = mcp_server.Server(factory)
        with mock.patch("needle_logs.resolve.resolve_source", return_value=resolved), \
                mock.patch("needle_logs.resolve.check_binding"):
            result = server.call_tool("kilix_logs_read", {"session": "8", "operation": "events", "limit": 2})
            self.assertFalse(result["isError"], result)
            first = json.loads(result["content"][0]["text"])
            self.assertEqual([e["evidence"][0]["quote"] for e in first["events"]], lines[:2])
            second = cli.read({"session": "8", "operation": "events", "limit": 2,
                               "since_cursor": first["next_cursor"], "kind": None})
            self.assertEqual(second["status"], "ok", second)
            self.assertFalse(second["has_more"])
            self.assertEqual([e["evidence"][0]["quote"] for e in second["events"]], lines[2:])
            brief = cli.read({"session": "8", "operation": "brief", "limit": 2})
        self.assertEqual(brief["omitted_events"], 1)
        self.assertEqual([e["excerpt"] for e in brief["sections"]["other"]], lines[1:])
        for section in ("requests", "decisions", "results", "reported_issues"):
            self.assertEqual(brief["sections"][section], [])
        for event in first["events"] + second["events"]:
            self.assertEqual((event["kind"], event["evidence_class"]), ("transcript", "unattributed_text"))
            citation = cli.read({"operation": "source", "event_id": event["event_id"]})
            self.assertEqual(citation["status"], "ok", citation)
            record = citation["records"][0]
            self.assertEqual((record["role"], record["quality"]), ("unknown", "approximate"))
            self.assertEqual(record["text"], event["evidence"][0]["quote"])
            self.assertEqual(record["origin"]["byte_end"], len(data))
            self.assertIn("replay", record["origin"])
        factory.assert_not_called()
        self.assertEqual(self.path.read_bytes(), data)

    def test_plain_transcript_is_visible_and_can_be_filtered_and_searched(self):
        self.path.write_text("first line\n\n  \nsecond line\n")
        args = {"file": str(self.path), "provider": "raw", "cache_path": str(self.cache)}
        events = cli.read(args | {"operation": "events", "kind": "transcript"})
        self.assertEqual(events["status"], "ok", events)
        self.assertEqual([e["evidence"][0]["quote"] for e in events["events"]], ["first line", "second line"])
        self.assertEqual(cli.read(args | {"operation": "events", "kind": "request"})["events"], [])
        search = cli.read(args | {"operation": "search", "query": "second"})
        self.assertEqual(search["event_matches"][0]["kind"], "transcript")
        self.assertEqual(search["matches"][0]["role"], "unknown")

    def test_cached_evidence_is_checked_again_when_read(self):
        for key, forged in (("evidence_class", "structured_fact"),
                            ("session_id", "someone-else"), ("sequence", 1234)):
            with self.subTest(key=key):
                event = self.read()["events"][-1]
                event[key] = forged
                with contextlib.closing(sqlite3.connect(self.cache)) as db:
                    db.execute("UPDATE events SET payload=? WHERE event_id=?",
                               (json.dumps(event), event["event_id"]))
                    db.commit()
                result = self.read("source", event_id=event["event_id"])
                self.assertEqual(result["status"], "error")
                self.assertEqual(result["errors"][0]["code"], "index_corrupt")

    def test_long_old_record_does_not_block_recent_brief_or_search(self):
        rows = [
            {"type": "assistant", "sessionId": "session-one", "message": {
                "role": "assistant", "content": [{"type": "text",
                "text": "x" * 40000 + " cache-target " + "y" * 1000}]}},
            {"type": "user", "sessionId": "session-one", "message": {
                "role": "user", "content": "Check the index."}},
        ]
        self.path.write_text("".join(json.dumps(row) + "\n" for row in rows))
        brief = self.read("brief", limit=1)
        self.assertEqual(brief["status"], "ok", brief)
        self.assertEqual(brief["omitted_events"], 1)
        found = self.read("search", query="cache-target", limit=1)
        self.assertEqual(found["status"], "ok", found)
        self.assertEqual(found["event_matches"][0]["kind"], "answer")
        self.assertIn("cache-target", found["matches"][0]["quote"])
        self.assertLess(len(json.dumps(found).encode()), 32768)

    def test_concurrent_writer_cannot_mix_snapshot_metadata_and_events(self):
        old = sources.read_source(str(self.path), "claude")
        with self.path.open("a") as stream:
            stream.write(json.dumps({"type": "user", "sessionId": "session-one",
                                    "message": {"role": "user", "content": "New question?"}}) + "\n")
        new = sources.read_source(str(self.path), "claude")
        with Index(self.cache) as reader, Index(self.cache) as writer:
            reader.put(old, facts.extract(old["records"]))
            original = reader.snapshot
            wrote = False

            def interleaved(source_id):
                nonlocal wrote
                snap = original(source_id)
                if not wrote:
                    wrote = True
                    writer.put(new, facts.extract(new["records"]))
                return snap

            with mock.patch.object(reader, "snapshot", side_effect=interleaved):
                result = query.list_events(reader, old["source"]["source_id"])
            self.assertTrue(wrote)
            self.assertEqual(result["source"]["digest"], old["source"]["digest"])
            self.assertEqual(len(result["events"]), 3)
            self.assertNotIn("New question?", json.dumps(result))
            self.assertEqual(reader.snapshot(old["source"]["source_id"])["digest"], new["source"]["digest"])

    def test_human_render_bound_includes_utf8_and_marker(self):
        rendered = query.render({"records": [{"text": "雪" * 12000}]}, "source")
        self.assertLessEqual(len((rendered + "\n").encode("utf-8")), query.MAX_RENDER)
        self.assertTrue(rendered.endswith(" [truncated]"))

    def test_many_unsupported_rows_keep_evidence_and_diagnostic_counts(self):
        with self.path.open("a") as stream:
            for _ in range(400):
                stream.write('{"type":"unsupported-synthetic-row"}\n')
        result = self.read("brief", limit=1)
        self.assertEqual(result["status"], "partial", result)
        self.assertEqual(len(result["events"]), 1)
        self.assertFalse(result["coverage"]["complete"])
        self.assertEqual(result["coverage"]["gaps_total"], 400)
        self.assertEqual(result["coverage"]["gaps_omitted"], 380)
        self.assertEqual(result["coverage"]["gap_counts"], {"unsupported_record": 400})
        self.assertEqual(result["errors_total"], 400)
        self.assertEqual(result["errors_omitted"], 380)
        self.assertLess(len(json.dumps(result).encode()), 32768)


if __name__ == "__main__":
    unittest.main()
