"""Reusing a replay must keep the snapshot, citations and binding intact."""
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from needle_logs import cli, facts, resolve, sources
from needle_logs.index import Index


class ReplayCacheTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        self.path = root / "screen.log"
        self.path.write_bytes(b"first line\r\nsecond line\r\n")
        self.cache = root / "cache/log.sqlite3"
        self.replay = Mock(wraps=sources._replayer())
        self.enterContext(patch.object(sources, "_replayer", return_value=self.replay))

    def read(self, operation="events", **arguments):
        args = {"operation": operation, "cache_path": str(self.cache), **arguments}
        if operation != "source" and "session" not in args:
            args.update(file=str(self.path), provider="raw")
        return cli.read(args)

    def test_reuse_keeps_pages_search_brief_and_citations(self):
        first = self.read(limit=1)
        self.assertTrue(first["has_more"], first)
        with patch.object(Index, "put", side_effect=AssertionError("unnecessary index replacement")):
            self.assertEqual(self.read(limit=1), first)
            second = self.read(limit=1, since_cursor=first["next_cursor"])
            event = second["events"][0]
            self.assertEqual(event["evidence"][0]["quote"], "second line")
            self.assertEqual(self.read("brief", limit=1)["events"], [event])
            search = self.read("search", query="second")
            self.assertEqual(search["event_matches"][0]["event_id"], event["event_id"])
            result = self.read("source", event_id=event["event_id"])
            self.assertEqual(result["records"][0]["text"], "second line")
            self.assertEqual(result["records"][0]["origin"]["replay"]["line"], 1)
        self.replay.assert_called_once()

    def test_a_change_replays_the_whole_source_and_invalidates_old_pages(self):
        first = self.read(limit=1)
        with self.path.open("ab") as stream:
            stream.write(b"third line\r\n")
        self.assertEqual(self.read(since_cursor=first["next_cursor"])["errors"][0]["code"], "cursor_invalid")
        self.assertEqual(len(self.read()["events"]), 3)
        old = self.path.stat()
        self.path.write_bytes(self.path.read_bytes().replace(b"first", b"other"))
        os.utime(self.path, ns=(old.st_atime_ns, old.st_mtime_ns))
        self.assertEqual(self.read()["events"][0]["evidence"][0]["quote"], "other line")
        replacement = self.path.with_suffix(".new")
        replacement.write_bytes(b"shorter\r\n")
        replacement.replace(self.path)
        self.assertEqual(len(self.read()["events"]), 1)
        self.assertEqual(self.replay.call_count, 4)

    def test_incomplete_or_missing_cached_rows_are_rebuilt(self):
        with patch.object(sources, "_replayer", return_value=None):
            self.assertEqual(self.read()["status"], "partial")
        expected = self.read()
        self.assertEqual(len(expected["events"]), 2)
        for table in ("events", "records", "evidence"):
            with Index(self.cache) as index, index.db:
                index.db.execute(f"DELETE FROM {table} WHERE rowid=(SELECT min(rowid) FROM {table})")
            self.assertEqual(self.read(), expected)
        with patch.object(facts, "VERSION", "next"):
            self.assertNotEqual(self.read()["pipeline"], expected["pipeline"])
        self.assertEqual(self.replay.call_count, 5)

    def test_session_is_rechecked_even_on_a_cache_hit(self):
        binding = resolve._bound(self.path, self.path.parent) | {
            "provider": "raw", "pane_id": 7, "source_kind": "raw", "path": str(self.path),
            "expected_broker_id": "b" * 16}
        self.assertEqual(self.read()["status"], "ok")
        with patch.object(resolve, "resolve_source",
                          side_effect=[binding, binding | {"expected_broker_id": "d" * 16}]):
            result = self.read(session="7")
        self.assertEqual(result["errors"][0]["code"], "source_changed")
        self.replay.assert_called_once()

    def test_cached_bytes_still_have_to_pass_the_source_race_check(self):
        self.assertEqual(self.read()["status"], "ok")
        with patch.object(sources, "_read_prefix", side_effect=[b"a", b"b"] * 2):
            raced = self.read()
        self.assertEqual(raced["errors"][0]["code"], "source_changed")
        self.assertFalse(raced["events"])
        self.replay.assert_called_once()

    def test_a_concurrent_refresh_cannot_substitute_another_snapshot(self):
        self.assertEqual(self.read()["status"], "ok")
        binding = {"provider": "raw", "source_kind": "raw", "path": str(self.path)}

        def update(_binding):
            self.path.write_bytes(b"different\r\n")
            self.assertEqual(self.read()["status"], "ok")

        with patch.object(resolve, "resolve_source", return_value=binding), \
                patch.object(resolve, "check_binding", side_effect=update):
            result = self.read(session="7")
        self.assertEqual(result["errors"][0]["code"], "source_changed")
        self.assertEqual(result["events"], [])


if __name__ == "__main__":
    unittest.main()
