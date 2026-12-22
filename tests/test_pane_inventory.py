"""Inventory requests never load a model or execute pane mutations."""
import unittest
from unittest.mock import patch

from support import FakeKilix, desktop
import actions
import kilix
import mcp_server
import router


class Inventory(unittest.TestCase):
    def test_inventory_is_claimed_by_the_routed_panes_job(self):
        for request in ('panes', 'tabs', 'list panes', 'show tabs', 'show panes', 'show me all tabs',
                        'Please list Kilix panes and tabs.'):
            with self.subTest(request=request), FakeKilix(desktop()) as fake:
                self.assertTrue(router._claims_panes(request))
                self.assertEqual(router._route(request, None).job, 'panes')
                server = mcp_server.Server(lambda *args: self.fail('inventory loaded the model'))
                result = server.call_tool('kilix_ask_plan', {'request': request})
                record = result['structuredContent']
                self.assertEqual(record['status'], 0, record)
                self.assertEqual(record['route']['job'], 'panes')
                self.assertTrue(record['items'])
                # Routing also reads the app catalog; it must never send input.
                self.assertEqual(fake.calls(), [(['list'], None)])

    def test_inventory_bypasses_model_and_mutations(self):
        for tool in ("kilix_act", "kilix_plan"):
            for request in ("list panes", "list tabs", "show me all panes",
                            "Please list Kilix panes and tabs.", "get existing tabs",
                            "panes", "tabs", "Kilix panes", "PANES?", "all panes",
                            "panes and tabs", "tabs and panes", "current panes",
                            "the existing tabs please", "list open panes"):
                with self.subTest(tool=tool, request=request), FakeKilix(desktop()) as fake:
                    def forbidden(*args):
                        self.fail("inventory must not load the model")
                    server = mcp_server.Server(forbidden)
                    result = server.call_tool(tool, {"request": request})
                    self.assertFalse(result["isError"])
                    items = result["structuredContent"]["items"]
                    self.assertTrue(items)
                    self.assertTrue(all(i["kind"].startswith("list_") for i in items))
                    self.assertEqual(fake.calls(), [])
                    expected = desktop()[0]["tabs"]
                    if "panes" in request.lower():
                        self.assertEqual({i["pane_id"] for i in items if "pane_id" in i},
                                         {w["id"] for t in expected for w in t["windows"]})

    def test_inventory_has_a_plain_rendering(self):
        # `kilix ask "list my panes"` prints this form, the one an operator reads.
        import ask
        with FakeKilix(desktop()):
            server = mcp_server.Server(lambda *args: self.fail('inventory loaded the model'))
            record = server.call_tool('kilix_ask_plan', {'request': 'list my panes'})['structuredContent']
        text = ask.render(record)
        for tab in desktop()[0]['tabs']:
            for window in tab['windows']:
                self.assertIn(f"pane {window['id']} in tab {tab['id']}", text)

    def test_snapshot_failure_cannot_fall_back_to_model(self):
        for request in ("list panes", "panes", "tabs"):
            with self.subTest(request=request), patch(
                    "kilix.snapshot", side_effect=kilix.KilixError("unavailable")):
                server = mcp_server.Server(lambda: self.fail("model fallback"))
                result = server.call_tool("kilix_act", {"request": request})
                self.assertEqual(result["structuredContent"]["status"], 1)
                self.assertEqual(result["structuredContent"]["note"], "unavailable")

    def test_inspection_cannot_admit_model_creation(self):
        for request in ("list panes", "show tabs", "inspect the panes", "find pane 128",
                        "panes", "tabs", "Kilix panes", "panes and tabs"):
            for kind in ("open_pane", "open_tab"):
                with self.subTest(request=request, kind=kind):
                    result = actions.interpret(request, [{"name": kind, "arguments": {}}])
                    self.assertTrue(result)
                    self.assertTrue(all(isinstance(item, actions.Refusal) for item in result))

    def test_explicit_creation_still_admitted(self):
        for request, kind in (("open a pane", "open_pane"), ("open a tab", "open_tab"),
                              ("open panes", "open_pane"), ("open tabs", "open_tab")):
            result = actions.interpret(request, [{"name": kind, "arguments": {}}])
            self.assertEqual(result, [actions.Action(kind, {})])

    def test_inventory_cannot_swallow_creation_or_compound_requests(self):
        for request in ("open panes", "open tabs", "new tabs", "create panes",
                        "list panes and open a tab", "show panes then close pane 128"):
            with self.subTest(request=request):
                self.assertIsNone(actions.inventory_unit(request))


class PaneDetails(unittest.TestCase):
    def query(self, text, data=None, tool="kilix_ask_plan"):
        server = mcp_server.Server(lambda *a: self.fail("read loaded the model"))
        with FakeKilix(data or desktop()) as fake:
            result = server.call_tool(tool, {"request": text})
            self.assertFalse([call for call in fake.calls() if call[0] != ["list"]])
        return result["structuredContent"]

    def test_exact_inspection_has_priority_over_tmux_without_a_socket(self):
        for text in ("show pane 200", "show pane 200 details", "inspect the Kilix pane #200",
                     "get info on pane id 200", "Could you show me details for pane 200?",
                     "find the pane titled editor", "describe pane named 'Editor'"):
            with self.subTest(text=text):
                self.assertEqual(router.route(text).job, "panes")
                self.assertEqual(router._route(text, None).job, "panes")
                result = self.query(text)
                self.assertEqual(result["status"], 0)
                item, = result["items"]
                self.assertEqual((item["pane_id"], item["tab_id"], item["command"]),
                                 (200, 20, "vim"))
                self.assertIn("vim", item["summary"])
        self.assertEqual(router.route("show tmux pane %12").job, "tmux")

    def test_list_keeps_target_order_and_exact_titles(self):
        data = desktop()
        panes = data[0]["tabs"][2]["windows"]
        panes[1]["title"] = "editor and tests"
        panes[2]["title"] = "100"
        for text, ids in (
            ("list id, title and command for panes 302, 100 and 200", [302, 100, 200]),
            ("list panes 301 and pane 302 with their ids, titles, and commands", [301, 302]),
            ('list panes named "editor and tests" and "100" (id, title, command)', [301, 302]),
            ("list panes titled ‘100’ and “editor and tests” with their commands", [302, 301]),
            ('show the id, title, command of the panes titled htop, editor and "100"', [201, 200, 302]),
            ("list all panes including id title and command", [100, 200, 201, 300, 301, 302]),
        ):
            with self.subTest(text=text):
                result = self.query(text, data, "kilix_act")
                self.assertEqual([i["pane_id"] for i in result["items"]], ids)
                self.assertTrue(all(i["command"] for i in result["items"]))

    def test_no_partial_or_fuzzy_match(self):
        data = desktop()
        data[0]["tabs"][2]["windows"][1]["title"] = "EDITOR"
        for text in ("show pane named editor", "show panes 200 and 988",
                     "show panes named htop and edit", "show pane named vim",
                     "show pane named ‘htop ’", "show panes named “htop” and “ｅditor”"):
            with self.subTest(text=text):
                result = self.query(text, data)
                self.assertEqual(result["status"], 1)
                self.assertEqual(result["items"], [])

    def test_inventory_requires_a_complete_reading(self):
        for text in ("show pane", "show pane 0", "show pane -2", "show pane 201.2",
                     "show pane 100 in tab 11", "show pane named logs or lint",
                     "show pane 301 when ready", "show pane 301 then close it",
                     "show panes 100 and rename tab 4", "list panes 101,",
                     "list id, title and secret for panes 100 and 200",
                     "list panes named 'unterminated", "list panes 100 or 200",
                     "list panes called ‘editor”", "show pane titled “editor” if ready",
                     "show pane 301 details except command", "show pane 100 and 200",
                     "show pane 100 and quit", "show pane 301 if it exists",
                     "show the pane on the right", "show pane 301 last 5 lines"):
            with self.subTest(text=text):
                self.assertIsNone(actions.inventory_unit(text))

    def test_bad_inspection_never_reaches_a_mutating_fallback(self):
        for text in ("show pane 200 and close pane 100", "show pane 200 in tab 8",
                     "list all panes 100", "inspect pane 200 if ready"):
            with self.subTest(text=text):
                record = self.query(text, tool="kilix_act")
                self.assertEqual(record["status"], 1)
                self.assertIn("show pane ID details", record["hint"])
                self.assertNotIn("close", record["hint"])

    def test_command_is_only_the_program_and_rendering_is_plain_text(self):
        data = desktop()
        pane = data[0]["tabs"][0]["windows"][0]
        pane["foreground_processes"][0]["cmdline"] += ["private-argument"]
        pane["title"] = "bad\x1b[0m\nline"
        row, = self.query("show pane 100", data, "kilix_plan")["items"]
        self.assertEqual(row["command"], "tail")
        self.assertNotIn("private-argument", repr(row))
        self.assertNotIn("\x1b", row["summary"])
        self.assertNotIn("\n", row["summary"])
