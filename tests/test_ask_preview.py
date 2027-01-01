"""Preview is a request mode, including when the caller supplied --yes."""
import contextlib
import io
import json
import unittest
from unittest.mock import Mock, patch

from support import FakeKilix, desktop
import ask
import ask_policy
import commands_ask
import compact_runner
import needle_cli


class Preview(unittest.TestCase):
    def test_human_inventory_previews_do_not_read_the_snapshot(self):
        with patch("kilix.snapshot", side_effect=AssertionError("preview collected inventory")) as snapshot, \
                patch.object(ask, "_yes", side_effect=AssertionError("preview asked")):
            for prefix, text in ((["ask", "--plan"], "list panes"),
                                 (["panes", "--preview"], "list tabs"),
                                 (["ask", "--dry-run"], "show tabs and panes"),
                                 (["ask"], "preview: show pane 301 details"),
                                 (["panes"], "plan: show panes named editor and build")):
                with self.subTest(text=text), contextlib.redirect_stdout(io.StringIO()) as out:
                    self.assertEqual(needle_cli.main([*prefix, "--json", "--yes", text]), 0)
                    record = json.loads(out.getvalue())
                    self.assertEqual([i["outcome"] for i in record["items"]], ["would"])
            with contextlib.redirect_stdout(io.StringIO()) as out:
                self.assertEqual(ask.main(["--interactive", "preview: show pane 301"]), 0)
                self.assertIn("would", out.getvalue())
                self.assertIn("301", out.getvalue())
            snapshot.assert_not_called()

    def test_interactive_inventory_without_preview_still_reads_exactly_once(self):
        import kilix
        with patch("kilix.snapshot", return_value=kilix.Tree(desktop())) as snapshot, \
                patch.object(ask, "_yes", side_effect=AssertionError("ordinary read asked")), \
                contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(ask.main(["--interactive", "show pane 301"]), 0)
            self.assertIn("build", out.getvalue())
            snapshot.assert_called_once()

    def test_both_cli_forms_and_label_orders(self):
        with FakeKilix(desktop()) as fake, patch.object(ask, '_yes', side_effect=AssertionError('asked')):
            for request in ('preview close tab 2', 'plan only: close tab 2',
                            'please show me a preview of close tab 2',
                            'show only the plan for close tab 2',
                            'could you give me just a preview of close tab 2',
                            'show me only a dry run of close tab 2',
                            'dry run: close tab 2', 'panes: plan close tab 2',
                            'plan: panes: close tab 2', 'close tab 2, preview only',
                            'close tab 2 --dry-run', 'close tab 2 as a preview',
                            'show me a plan to close tab 2', 'preview: "close tab 2"',
                            'close tab 2 — preview', 'close tab 2 (plan only)',
                            'close tab 2, preview', 'close tab 2, just a plan'):
                for flags in (['--yes'], ['--interactive']):
                    with self.subTest(request=request, flags=flags), \
                            contextlib.redirect_stdout(io.StringIO()) as out:
                        self.assertEqual(ask.main(['--commands-backend', 'grammar', *flags, request]), 0)
                        self.assertIn('would close', out.getvalue())
            for prefix in (['ask', '--preview'], ['panes', '--plan'], ['panes', '--preview'],
                           ['panes'], []):
                request = 'split right' if len(prefix) == 2 else 'plan: split right'
                with self.subTest(prefix=prefix), contextlib.redirect_stdout(io.StringIO()) as out:
                    self.assertEqual(needle_cli.main([*prefix, '--yes', '--json', request]), 0)
                    self.assertEqual(json.loads(out.getvalue())['items'][0]['outcome'], 'would')
            self.assertEqual(fake.calls(), [])

    def test_interactive_preview_flag_and_system_suggestion_cannot_act_or_install(self):
        with FakeKilix(desktop()) as fake, contextlib.redirect_stdout(io.StringIO()), \
                patch.object(ask, '_yes', side_effect=AssertionError('asked')):
            for flag in ('--plan', '--dry-run', '--preview'):
                self.assertEqual(ask.main(['--interactive', flag, 'close tab 2']), 0)
            self.assertEqual(fake.calls(), [])
        with patch.object(needle_cli, 'open_runtime', side_effect=ValueError('no model')) as opened, \
                contextlib.redirect_stdout(io.StringIO()):
            text = 'please list the processes eating memory lately'
            for args in (['--plan', text], ['preview: ' + text]):
                needle_cli.main(['system', '--suggest', '--json', *args])
                self.assertFalse(opened.call_args.kwargs['may_install'])

    def test_command_preflight_never_turns_a_preview_into_an_act(self):
        jobs = ask.Jobs(None, None, agent=False, confirm=Mock(side_effect=AssertionError('asked')),
                        commands=commands_ask.Session())
        for text in ('preview: start codex here', 'agents: plan tell codex in pane 24: Check notes',
                     'open "Map 1.pdf" in kilix-pdf, plan only', 'plan: open calculator then open notepad'):
            with self.subTest(text=text), patch.object(compact_runner, 'run',
                    return_value={'status': 0, 'items': [{'outcome': 'would'}]}) as run:
                record = ask.ask(text, jobs, act=True, assume_yes=True)
                self.assertTrue(record['preview'])
                run.assert_called_once()
                self.assertTrue(run.call_args.kwargs['dry_run'])

    def test_preserves_literals_and_scoped_file_previews(self):
        for request in ('preview "notes.txt" in here', 'preview "plan only" in here',
                        'preview "note" in "./docs/plan only"', 'tell codex in pane 24: plan only',
                        'start codex here with task "Preview changes"', 'rename tab 1 to Plan',
                        'open preview.pdf in the PDF viewer', 'tell codex here: outline the plan only'):
            with self.subTest(request=request):
                self.assertEqual(ask_policy.preview(request), (request, False))

    def test_trailing_plan_keeps_the_entire_file_preview_query(self):
        for request in ('preview "notes.txt" in here', 'preview "plan only" in /work'):
            for ending in (', plan only', ' (preview)', ' --plan', ' as a dry run'):
                with self.subTest(request=request, ending=ending):
                    self.assertEqual(ask_policy.preview(request + ending), (request, True))

    def test_empty_preview_and_unread_preview_never_try_a_launcher_fallback(self):
        for text in ('preview', 'plan only:', 'preview: nonexistent topic'):
            with self.subTest(text=text), contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(ask.main(['--commands-backend', 'grammar', '--yes', text]), 1)

    def test_an_unread_preview_does_not_offer_an_unqualified_action(self):
        suggest = Mock(return_value=None)
        jobs = ask.Jobs(lambda _: commands_ask.NoProposal(), None, agent=False,
                        commands=commands_ask.Session(), confirm=self.fail, suggest=suggest)
        for prefix in ('preview: ', 'could you show only a plan for ', 'give me a preview of '):
            record = ask.ask(prefix + 'Codex in a split on the right, please.', jobs, act=True)
            self.assertTrue(record['preview'])
            self.assertNotIn('suggestion', record)
        suggest.assert_not_called()

    def test_plan_does_not_open_a_missing_models_installer(self):
        import argparse
        import asset
        args = argparse.Namespace(root=None)
        engine = needle_cli.LazyRuntime(lambda: needle_cli.open_runtime(args, may_install=True))
        with patch('tuning.preference', return_value=None), patch('sys.stdin.isatty', return_value=True), \
                patch('sys.stdout.isatty', return_value=True), patch('asset.install') as install, \
                patch('asset.from_installed', side_effect=asset.AssetError('is not installed')):
            with self.assertRaises(asset.AssetError):
                needle_cli.handle(engine, 'preview: rearrange those things')
            install.assert_not_called()
            self.assertFalse(needle_cli._planning.get())
