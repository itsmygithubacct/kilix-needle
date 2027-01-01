"""The released panes model only answers when both assets are covered."""
import io
import json
import os
from pathlib import Path
from types import SimpleNamespace
import tempfile
import unittest
from unittest.mock import MagicMock, Mock, call, patch

import support  # noqa: F401
import asset
import needle_cli
import toolset
import tuning


MODEL = "needle2-kilix-panes"
DIGEST = "9a0b735e0eb0a976fb767343ddb0b1f78f0614c58bc318e5f24b961fefbab95f"


class PanesModel(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.multiple(tuning, APP_HOME=self.home, SELECTION=self.home / "model.json"))
        self.args = SimpleNamespace(engine=None, root="/models")
        self.weights = MagicMock(sha256=DIGEST)
        self.library = MagicMock()
        self.member = self.enterContext(patch.object(asset, "installed_member", return_value=self.weights))
        self.runtime = self.enterContext(patch.object(asset, "installed_library", return_value=self.library))
        self.base = self.enterContext(patch.object(needle_cli, "_image", return_value=MagicMock()))
        self.install = self.enterContext(patch.object(asset, "install", side_effect=AssertionError("install")))

    def test_default_uses_the_released_weights_and_runtime_with_the_panes_tools(self):
        with patch.dict(os.environ, KILIX_NEEDLE_LIBRARY="/unused"), \
                patch.object(asset, "library_from_file", side_effect=AssertionError("requires runtime")):
            opened = needle_cli.open_runtime(self.args)
        self.member.assert_called_once_with(MODEL, "tuned.cact", "/models")
        self.runtime.assert_called_once_with("/models")
        self.base.assert_not_called()
        self.assertIs(opened.engine.library, self.library)
        self.assertIs(opened.engine.weights, self.weights)
        self.assertEqual(opened.engine.tools, toolset.TOOLS)
        self.assertIs(opened.translate, toolset.to_actions)
        self.assertEqual(opened.label, "tuned qat-9")
        opened.close()
        self.library.close.assert_called_once()
        self.weights.close.assert_called_once()
        self.assertFalse(tuning.SELECTION.exists())

    def test_status_starts_the_same_model_and_reports_a_rejected_load(self):
        from libengine import LibEngineError
        with patch("libengine.LibEngine.start") as start:
            self.assertEqual(tuning.in_use(), "tuned qat-9")
            start.assert_called_once()
        self.assertIsNone(tuning.selected())
        with patch("libengine.LibEngine.start", side_effect=LibEngineError("rejected")):
            self.assertIn("runtime rejected", tuning.in_use())
        self.assertEqual(self.member.call_count, 2)
        self.assertEqual(self.runtime.call_count, 2)

    def test_missing_runtime_or_uncovered_model_falls_back_without_installing(self):
        for missing in (self.runtime, self.member):
            with self.subTest(missing=missing):
                missing.side_effect = asset.AssetUnavailable("unavailable")
                with patch("sys.stderr", io.StringIO()) as err, \
                        patch.object(asset, "from_installed", return_value=MagicMock()):
                    self.assertEqual(needle_cli.open_runtime(self.args).label, "base")
                    self.assertEqual(tuning.in_use(), "base")
                    self.assertEqual(err.getvalue(), "")
                missing.side_effect = None
                self.assertTrue(missing.called)
        self.assertEqual(self.base.call_count, 2)
        self.assertEqual(self.weights.close.call_count, 2)

    def test_other_weights_cannot_be_run_as_qat9(self):
        self.weights.sha256 = "a" * 64
        with patch("sys.stderr", io.StringIO()) as err:
            self.assertEqual(needle_cli.open_runtime(self.args).label, "base")
        self.assertIn("qat-9", err.getvalue())
        self.weights.close.assert_called_once()
        self.runtime.assert_not_called()

    def test_explicit_engine_and_other_jobs_ignore_the_panes_default(self):
        self.args.engine = "/base"
        self.assertEqual(needle_cli.open_runtime(self.args).label, "base")
        self.args.engine = None
        with patch.dict(os.environ, KILIX_NEEDLE_ENGINE="/base"):
            self.assertEqual(needle_cli.open_runtime(self.args).label, "base")
            with patch.object(asset, "from_file", return_value=MagicMock()) as engine:
                self.assertEqual(tuning.in_use(), "base")
                engine.assert_called_once_with("/base")
        for job in ("agents", "apps", "files", "admin"):
            with self.subTest(job=job):
                needle_cli.open_runtime(self.args, job=job)
        self.member.assert_not_called()
        self.runtime.assert_not_called()

    def test_personal_selection_wins_even_if_its_weights_go_missing(self):
        run = self.home / "mine"
        run.mkdir()
        (run / "tuned.cact").write_bytes(b"fixture")
        tuning.select(run, "b" * 64)
        with patch.object(asset, "load_verified", return_value=MagicMock()) as verified:
            self.assertEqual(needle_cli.open_runtime(self.args).label, "tuned mine")
            verified.assert_called_once_with(str(run / "tuned.cact"), "b" * 64, 7)
        (run / "tuned.cact").unlink()
        with patch("sys.stderr", io.StringIO()):
            self.assertEqual(needle_cli.open_runtime(self.args).label, "base")
        self.member.assert_not_called()

    def test_deselect_persists_even_without_a_prior_choice_and_default_restores_it(self):
        with patch("sys.stdout", io.StringIO()):
            self.assertEqual(tuning.main(["--deselect"]), 0)
        self.assertTrue(tuning.SELECTION.is_file())
        tuning.select(self.home / "other", "a" * 64, "agents")
        self.assertIsNone(tuning.selected())
        self.assertEqual(needle_cli.open_runtime(self.args).label, "base")
        self.member.assert_not_called()
        self.runtime.assert_not_called()
        with patch("sys.stdout", io.StringIO()):
            self.assertEqual(tuning.main(["--default"]), 0)
        self.assertEqual(needle_cli.open_runtime(self.args).label, "tuned qat-9")
        self.assertEqual(tuning.selected("agents")["run"], "other")

    def test_an_unknown_or_damaged_choice_never_enables_the_default(self):
        for data in (b"{broken", b"\xff", json.dumps({"schema": tuning.SELECTION_SCHEMA,
                                                     "jobs": {"panes": {"future": True}}}).encode()):
            tuning.SELECTION.write_bytes(data)
            self.assertEqual(needle_cli.open_runtime(self.args).label, "base")
            self.assertEqual(tuning.SELECTION.read_bytes(), data)
        self.member.assert_not_called()


class PanesInstall(unittest.TestCase):
    def test_install_preserves_the_offline_root_and_separate_screens(self):
        for flags, expected in [
            ([], ["needle2", "needle2-runtime", MODEL]),
            (["--stock"], ["needle2"]),
            (["--panes"], ["needle2-runtime", MODEL]),
            (["--runtime"], ["needle2", "needle2-runtime"]),
            (["--tuning"], ["needle2", "needle2-train", "needle2-runtime"]),
        ]:
            with self.subTest(flags=flags), patch.object(asset, "_installed_spec", side_effect=asset.AssetError()), \
                    patch.object(asset, "install", return_value="/dir") as install, patch("sys.stdout", io.StringIO()):
                self.assertEqual(needle_cli.main(["install", *flags, "--from", "/files", "--root", "/root"]), 0)
                self.assertEqual(install.call_args_list, [
                    call("/root", supplied="/files", asset_id=item) for item in expected
                ])

    def test_targeted_choices_cannot_be_combined_with_unrelated_models(self):
        for option in ("--stock", "--panes"):
            for other in ("--commands", "--tuning", "--runtime"):
                with self.subTest(option=option, other=other), patch("sys.stderr", io.StringIO()), \
                        patch.object(asset, "install") as install, self.assertRaises(SystemExit) as error:
                    needle_cli.main(["install", option, other])
                self.assertEqual(error.exception.code, 2)
                install.assert_not_called()

    def test_existing_install_requires_both_complete_assets_without_reprompting(self):
        import hashlib
        with tempfile.TemporaryDirectory() as temp:
            base = Path(temp)
            manifests = {}
            for name, member in [("needle2-runtime", "runtime.whl"), (MODEL, "tuned.cact")]:
                folder = base / name
                folder.mkdir()
                (folder / member).write_bytes(b"fixture")
                item = SimpleNamespace(path=member, bytes=7, sha256=hashlib.sha256(b"fixture").hexdigest())
                manifests[name] = (SimpleNamespace(files=[item]), str(folder))
            with patch.object(asset, "_installed_spec", side_effect=lambda name, root: manifests[name]), \
                    patch.object(asset, "install") as install, patch("sys.stdout", io.StringIO()):
                self.assertEqual(needle_cli.main(["install", "--panes"]), 0)
                for name, member in [("needle2-runtime", "runtime.whl"), (MODEL, "tuned.cact")]:
                    path = base / name / member
                    path.unlink()
                    with self.subTest(asset=name), patch("sys.stderr", io.StringIO()) as err:
                        self.assertEqual(needle_cli.main(["install", "--panes"]), 1)
                        self.assertIn(name, err.getvalue())
                        self.assertFalse(path.exists())
                        path.write_bytes(b"damaged")
                        self.assertEqual(needle_cli.main(["install", "--panes"]), 1)
                        self.assertEqual(path.read_bytes(), b"damaged")
                    path.write_bytes(b"fixture")
                install.assert_not_called()

    def test_declining_the_actual_panes_screen_installs_nothing(self):
        _content, first_use, _lic = asset._content()
        reader, writer = Mock(), Mock()
        reader.isatty.return_value = writer.isatty.return_value = True
        reader.readline.return_value = "no\n"
        writer.buffer = io.BytesIO()
        with tempfile.TemporaryDirectory() as root, patch.object(first_use, "install_with_agreement") as install:
            with self.assertRaisesRegex(asset.AssetError, "not accepted"):
                asset.install(root, stdin=reader, stdout=writer, asset_id=MODEL)
            install.assert_not_called()
            self.assertEqual(list(Path(root).iterdir()), [])
        screen = writer.buffer.getvalue()
        self.assertIn(b"needle2-kilix-panes-20270101-v9", screen)
        self.assertIn(b"Apache License", screen)
        self.assertIn(b"fine-tuned the weights", screen)
        self.assertIn("To accept, type exactly", str(writer.write.call_args_list))
