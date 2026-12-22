"""The job router: features, the checked-in artifact, stages, and its gates."""
import json
import os
import shutil
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

import support  # noqa: F401 - cuts every route to the live desktop and store
import jobs
import router
import router_train

HERE = Path(__file__).resolve().parent.parent
GATES = frozenset(job.heldout for job in jobs.JOBS.values())


def model_sure_of(label: str, p: float = 0.99) -> router.Model:
    """A model that ranks `label` first with probability about p, whatever the text."""
    import math
    rest = (1 - p) / (len(router.LABELS) - 1)
    bias = [math.log(p if job == label else rest) for job in router.LABELS]
    return router.Model({"labels": list(router.LABELS), "idf": {}, "weights": {},
                         "bias": bias, "threshold": 0.7})


class Features(unittest.TestCase):
    def test_words_bigrams_and_letters_within_words(self):
        f = router.features("Go  to TAB")
        self.assertEqual(f["w:go"], 1)
        self.assertEqual(f["b:to tab"], 1)
        self.assertIn("c: go", f)
        self.assertIn("c:tab ", f)
        self.assertNotIn("c:o t", f)        # never across a word boundary
        f = router.features("split, then go")
        self.assertEqual((f["w:,"], f["b:split ,"]), (1, 1))     # punctuation is a word

    def test_text_is_bounded(self):
        self.assertEqual(router.features("x " * 100000), router.features("x " * 2000))


class Artifact(unittest.TestCase):
    def test_artifact_loads_and_matches_the_code_and_manifest(self):
        model = router.Model.load()
        manifest = json.loads((router.MODEL_DIR / "manifest.json").read_text())
        self.assertEqual(model.labels, router.LABELS)
        self.assertEqual(tuple(manifest["labels"]), router.LABELS)
        self.assertEqual(model.threshold, manifest["trainer"]["threshold"])

    def test_an_altered_artifact_is_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            copy = Path(tmp) / "router-model"
            shutil.copytree(router.MODEL_DIR, copy)
            data = json.loads((copy / "router.json").read_bytes())
            data["bias"][0] += 1.0
            (copy / "router.json").write_text(json.dumps(data))
            with self.assertRaisesRegex(router.RouterError, "digest"):
                router.Model.load(copy)

    def test_the_manifest_never_lists_a_gate_set(self):
        manifest = json.loads((router.MODEL_DIR / "manifest.json").read_text())
        gates = {job.heldout for job in jobs.JOBS.values()}
        self.assertFalse(gates & {source["path"] for source in manifest["sources"]})
        self.assertEqual(set(manifest["excluded_gate_sets"]), gates)

    def test_the_trainer_refuses_a_gate_set_before_opening_it(self):
        gate = jobs.JOBS["panes"].heldout
        manifest = {"sources": [{"path": gate, "rule": "eval", "job": "panes"}]}
        with mock.patch.object(router_train, "_lines", side_effect=AssertionError("opened")):
            with self.assertRaisesRegex(SystemExit, "gate set"):
                router_train.load_rows(manifest)

    def test_the_trainer_refuses_a_gate_set_under_any_name_before_reading_or_hashing(self):
        gate = jobs.JOBS["agents"].heldout
        with tempfile.TemporaryDirectory() as tmp:
            link = Path(tmp) / "alias.jsonl"
            link.symlink_to(HERE / gate)
            hard = Path(tmp) / "hard.jsonl"
            try:
                os.link(HERE / gate, hard)
            except OSError:
                hard = link
            spellings = ["./" + gate, str(HERE / gate), "evals/../" + gate, str(link), str(hard)]
            ordinary = {"path": "evals/router/none.jsonl", "rule": "labelled"}
            manifests = [{"sources": [{"path": name, "rule": "eval", "job": "agents"}]}
                         for name in spellings]
            manifests += [{"sources": [ordinary], "relabels": {"path": name}} for name in spellings]
            for manifest in manifests:
                with self.subTest(manifest), \
                        mock.patch.object(router_train, "_lines", side_effect=AssertionError("read")), \
                        mock.patch.object(router_train, "_sha", side_effect=AssertionError("hashed")):
                    with self.assertRaisesRegex(SystemExit, "gate set"):
                        router_train.load_rows(manifest)
                    with self.assertRaisesRegex(SystemExit, "gate set"):
                        router_train.check(manifest)

    def test_the_checker_refuses_a_probe_set_that_is_a_gate_set(self):
        gate = jobs.JOBS["panes"].heldout
        manifest = json.loads((router.MODEL_DIR / "manifest.json").read_text())
        with tempfile.TemporaryDirectory() as tmp:
            link = Path(tmp) / "probe.jsonl"
            link.symlink_to(HERE / gate)
            hard = Path(tmp) / "hard-probe.jsonl"
            try:
                os.link(HERE / gate, hard)
            except OSError:
                hard = link
            for probe in (link, hard, HERE / gate):
                with self.subTest(probe), mock.patch.object(router_train, "PROBE", probe), \
                        mock.patch.object(router_train, "_lines", side_effect=AssertionError("read")), \
                        mock.patch.object(router_train, "_sha", side_effect=AssertionError("hashed")):
                    with self.assertRaisesRegex(SystemExit, "gate set"):
                        router_train.check(manifest)
                    with self.assertRaisesRegex(SystemExit, "gate set"):
                        router_train.probe_texts()

    def test_training_stops_where_no_decrease_is_measurable(self):
        # A minimum the gradient tolerance cannot reach in double precision:
        # an ill-conditioned quadratic far from zero. Without the stop, the
        # line search accepts steps on rounding alone until max_iter.
        try:
            import numpy as np
        except ImportError:
            self.skipTest("training needs NumPy")
        a = np.logspace(0, 3, 40)
        c = np.random.default_rng(0).normal(size=40)
        evaluations = []

        def f(x):
            evaluations.append(1)
            r = x - c
            return 1e6 + 0.5 * float(a @ (r * r)), a * r

        x = router_train.lbfgs(f, np.zeros(40), max_iter=3000, gtol=1e-30)
        self.assertLess(len(evaluations), 500)
        self.assertLess(float(np.abs(x - c).max()), 1e-3)

    def test_the_trainer_refuses_one_text_with_two_labels(self):
        with tempfile.TemporaryDirectory() as tmp:
            a, b = Path(tmp) / "a.jsonl", Path(tmp) / "b.jsonl"
            a.write_text(json.dumps({"request": "Go to tab 2", "job": "panes"}) + "\n")
            b.write_text(json.dumps({"request": "go to  tab 2", "job": "apps"}) + "\n")
            manifest = {"sources": [{"path": str(a), "rule": "labelled"},
                                    {"path": str(b), "rule": "labelled"}]}
            with self.assertRaisesRegex(SystemExit, "labelled both"):
                router_train.load_rows(manifest)

    @unittest.skipUnless(shutil.which("python3"), "python3")
    def test_retraining_from_the_manifest_reproduces_the_artifact(self):
        try:
            import numpy  # noqa: F401
        except ImportError:
            self.skipTest("training needs NumPy")
        manifest = json.loads((router.MODEL_DIR / "manifest.json").read_text())
        self.assertEqual(router_train.check(manifest), 0)


class Stages(unittest.TestCase):
    def test_one_grammar_reading_routes_without_the_classifier_deciding(self):
        route = router.route("split right and run htop")
        self.assertEqual((route.stage, route.job), (0, "panes"))
        self.assertEqual(route.claims, ["panes"])

    def test_a_sure_classifier_routes_at_stage_1(self):
        route = router.route("what is the capital of france")
        self.assertEqual((route.stage, route.job), (1, "none"))
        self.assertGreaterEqual(route.p, router.model().threshold)

    def test_a_claim_against_a_sure_classifier_is_unsure(self):
        with mock.patch.object(router, "claims", return_value=["tmux"]):
            route = router.route("send 'npm run dev' to the pane below", model_sure_of("panes"))
        self.assertEqual((route.stage, route.job), (2, None))
        self.assertEqual(route.candidates, ["tmux", "panes"])

    def test_an_empty_pane_or_tab_needs_no_classifier_endorsement(self):
        for unit in ('pane', 'tab'):
            for text in (f'create a new {unit}', f'create a blank {unit}',
                         f'add a terminal {unit}', f'open a fresh {unit}'):
                with self.subTest(text=text):
                    self.assertEqual(router.route(text, model_sure_of('none')).job, 'panes')
                    self.assertIsNone(router.route(text, model_sure_of('apps')).job)
                    self.assertFalse(router._claims_panes(text + ' unless it is busy'))
        for text in ('split right and run htop', 'close pane 45', 'type "ls" in pane 45'):
            self.assertIsNone(router.route(text, model_sure_of('none')).job)

    def test_below_the_threshold_the_top_jobs_are_candidates(self):
        model = model_sure_of("system", 0.5)
        with mock.patch.object(router, "claims", return_value=[]):
            route = router.route("anything", model)
        self.assertEqual((route.stage, route.job), (2, None))
        self.assertEqual(route.candidates[0], "system")
        self.assertNotIn("none", route.candidates)

    def test_an_exact_apps_reading_routes_below_the_threshold(self):
        # Stage 0 is the grammar's decision, not the classifier's: an apps claim
        # routes even when the classifier is unsure of everything.
        model = model_sure_of("none", 0.4)
        for text in ("fancy a round of joustix", "hide the clock", "I'm bored, open solitaire",
                     "mute the microphone", "set the font size to 16", "pause the music"):
            route = router.route(text, model)
            self.assertEqual((route.stage, route.job, route.claims), (0, "apps", ["apps"]), text)

    def test_a_system_status_control_is_left_to_the_system_job(self):
        self.assertEqual(router.claims("how much memory is free"), ["system"])

    def test_an_apps_reading_that_leaves_another_jobs_clause_is_no_claim(self):
        for text in ("split right and open solitaire", "show memory and hide the clock"):
            self.assertNotIn("apps", router.claims(text), text)

    def test_the_apps_shortcut_reads_what_propose_and_interpret_read(self):
        import apps
        for name in ("evals/apps/dev.jsonl", "evals/apps/test.jsonl"):
            for line in (HERE / name).read_text().splitlines():
                text = json.loads(line)["request"]
                full, fast = apps.propose(text), router._apps_calls(text)
                if fast != full:      # propose offers one named call when nothing is supported
                    self.assertEqual(fast, [], text)
                    self.assertFalse(any(isinstance(r, apps.Action)
                                         for r in apps.interpret(text, full)), text)
                results = apps.interpret(text, full) if full else []
                whole = bool(results) and all(isinstance(r, apps.Action) for r in results)
                if not whole:         # the shortcut never claims what interpret refuses
                    self.assertFalse(router._claims_apps(text) and
                                     __import__("app_controls").parse(text) is None, text)
        self.assertNotIn("apps", router.claims("show the clock and hide the clock"))

    def test_the_apps_reading_is_the_requests_own_when_another_caller_replaces_the_cache(self):
        # Another caller's reading lands in the one-entry cache just after each
        # one is stored (review round 4): every answer is still its own text's,
        # and a request with two jobs' work still acts on nothing.
        import sys
        other = "hide the clock"
        replacement = (other, router._apps_reading(other))

        def trace(frame, event, _arg):
            if frame.f_code is router._apps_admitted.__code__ and event == "line" \
                    and router._apps_last[0] == frame.f_locals.get("text") != other:
                router._apps_last = replacement
            return trace

        def interleaved(call, *args):
            router._apps_last = (None, None)
            sys.settrace(trace)
            try:
                return call(*args)
            finally:
                sys.settrace(None)
        text = "hide the clock followed by split right"
        reading, admitted = interleaved(router._apps_admitted, text)
        self.assertEqual((reading, admitted), router._apps_reading(text))
        self.assertEqual(len(reading.parts), 2)
        for text in ("hide the clock followed by split right",
                     "hide the clock followed by split right and hide the battery",
                     "hide the clock and battery followed by split right"):
            route = interleaved(router.route, text)
            self.assertEqual((route.stage, route.candidates), ("multi", ["panes", "apps"]), text)

    def test_the_apps_reading_is_cached_by_the_exact_text(self):
        # A text that reads the same after normalising is still its own: over
        # the length limit, it reads nothing.
        import apps
        router._apps_admitted("hide the clock")
        self.assertEqual(router._apps_admitted("hide" + " " * apps.MAX_REQUEST + "the clock"), (None, []))

    def test_the_apps_name_index_finds_every_named_call(self):
        # Against searching every call's every name, over every spent request.
        import re
        import apps
        every = [(call, [re.compile(rf"(?<![\w]){re.escape(name)}(?![\w])")
                         for name in apps._object_names(call)]) for call in apps.CANDIDATE_CALLS]
        names = [n for n in sorted((HERE / "evals").rglob("*.jsonl"))
                 if str(n.relative_to(HERE)) not in GATES and "results" not in n.parts]
        found = 0
        for name in names:
            for line in name.read_text(encoding="utf-8").splitlines():
                row = json.loads(line) if line.strip() else {}
                text = row.get("request") if isinstance(row, dict) else None
                if not isinstance(text, str):
                    continue
                plain = apps._plain_words(text)
                expected = [call for call, patterns in every if any(p.search(plain) for p in patterns)]
                self.assertEqual(router._apps_named(plain), expected, text)
                found += bool(expected)
        self.assertGreater(found, 500)

    def test_two_jobs_work_in_one_request_goes_back_as_two(self):
        # However sure the classifier is of one of them: that job would act on
        # its own clause and drop the other.
        whole = "split right and open solitaire"
        real = router.model()

        class SureOfTheWhole:
            threshold = real.threshold

            def __init__(self, job):
                self.job = job

            def rank(self, text):       # the clauses are ranked as the real model ranks them
                if text != whole:
                    return real.rank(text)
                return [(self.job, 0.99)] + [(j, 0.01 / 9) for j in router.LABELS if j != self.job]

        for model in (model_sure_of("panes", 0.5), SureOfTheWhole("panes"), SureOfTheWhole("apps")):
            route = router.route(whole, model)
            self.assertEqual((route.stage, route.job, route.candidates), ("multi", None, ["panes", "apps"]))
        for text, both in (("find pdf files in Downloads and show memory", ["files", "system"]),
                           ("close pane 3 and start codex in ~/x", ["panes", "agents"]),
                           ("close tab 2. start claude in ~/gpu_terminal", ["panes", "agents"]),
                           ("close tab 2 — show memory", ["panes", "system"]),
                           ("close tab 2\nshow memory", ["panes", "system"]),
                           ("split right;open solitaire", ["panes", "apps"]),
                           ("split right\uff1bopen solitaire", ["panes", "apps"]),
                           ("split right\u2014open solitaire", ["panes", "apps"]),
                           ("split right\u2028open solitaire", ["panes", "apps"]),
                           ("- close tab 2\n- show memory", ["panes", "system"]),
                           ("\t* split right\n\t* open solitaire", ["panes", "apps"]),
                           ("  \u2022 close tab 2\n  \u2022 show memory", ["panes", "system"]),
                           # Any indentation, a checkbox, other bullets.
                           ("\u1680* close tab 2\n\u1680* show memory", ["panes", "system"]),
                           ("  - [ ] close tab 2\n  - [x] show memory", ["panes", "system"]),
                           ("[ ] close tab 2\n[ ] show memory", ["panes", "system"]),
                           ("  \u25cf close tab 2\n  \u25cf show memory", ["panes", "system"]),
                           ("+ close tab 2\n+ show memory", ["panes", "system"]),
                           ("split right&&show memory", ["panes", "system"])):
            route = router.route(text)
            self.assertEqual((route.stage, route.job, route.candidates), ("multi", None, both), text)
        # One job's grammar reading all of it is not two jobs.
        self.assertEqual(router.route("start codex in /tmp and split right").job, "agents")
        # Nor is a quoted command that names other jobs' work, escaped quotes included.
        for quote, end in (("\u201c", "\u201d"), ("`", "`"), ('"', '"'), ("'", "'")):
            text = f"execute {quote}echo hello; show memory; close tab 2; echo done{end} below"
            self.assertEqual(router.route(text).job, "panes", text)
        for text in ('run "echo \\"hello; show memory; close tab 2; done\\"" in the pane on the left',
                     # a backslash pair is one backslash, not an escaped quote
                     'execute "echo \\\\hello; show memory; close tab 2; echo done" below',
                     # $'...' escapes its quote; '...' does not
                     "run $'echo \\' ; show memory; close tab 2; echo done' in the pane on the left"):
            self.assertEqual(router.route(text).job, "panes", text)

    def test_an_apps_reading_of_another_jobs_clause_is_no_claim(self):
        # The apps grammar reads "split right" as the split-right button; alone,
        # that clause is the panes job's.
        for text in ("hide the clock then split right", "hide the clock and split right",
                     "hide the clock, split right", "split right\u3002hide the clock",
                     # The grammars read NFKC text: full-width and mathematical
                     # letters spell the same conjunctions.
                     "hide the clock \uff54\uff48\uff45\uff4e split right",
                     "hide the clock \uff41\uff4e\uff44 split right",
                     "hide the clock \U0001d69d\U0001d691\U0001d68e\U0001d697 split right",
                     # As the apps grammar divides it, and a shell's "&&".
                     "hide the clock followed by split right", "hide the clock: split right",
                     "close tab 2 && hide the clock", "close tab 2&&hide the clock"):
            route = router.route(text)
            self.assertEqual((route.stage, route.job, route.candidates), ("multi", None, ["panes", "apps"]), text)
        # Naming the button is the apps job's.
        for text in ("hide the clock and the split right button", "hide the split right button"):
            route = router.route(text)
            self.assertEqual((route.stage, route.job), (0, "apps"), text)
        # Contested, but only one job reads a clause alone: a choice, not an action.
        reader = mock.Mock(side_effect=lambda part, *_: "panes" if part == "split right" else None)
        with mock.patch.object(router, "_clause_reader", reader):
            route = router.route("hide the clock then split right")
        self.assertEqual((route.stage, route.job, route.candidates), (2, None, ["panes", "apps"]))

    def test_another_jobs_clause_is_found_as_the_whole_clause_reader_finds_it(self):
        real = router.model()

        class Unsure:           # below the threshold on every clause: the slow path
            threshold = 0.99

            def rank(self, text):
                return real.rank(text)

        texts = [json.loads(line)["request"] for name in
                 ("evals/router/confusables.jsonl", "evals/router/spent-heldout-v1.jsonl",
                  "evals/router/window-words.jsonl", "evals/apps/test.jsonl")
                 for line in (HERE / name).read_text().splitlines() if line.strip()]
        parts = sorted({part for text in texts for part in router.clauses(text)})
        self.assertGreater(len(parts), 500)
        for model in (real, Unsure()):
            for part in parts:
                whole = router._clause_reader(part, model, model.threshold)
                self.assertEqual(router._other_reader(part, model, model.threshold, "apps"),
                                 None if whole == "apps" else whole, part)
        # And every way the classifier and the grammars can fall out.
        import itertools
        jobs_ = ("panes", "apps", "system", "agents")
        for top, p in itertools.product(("panes", "apps", "system", "none"), (0.5, 0.99)):
            model = model_sure_of(top, p)
            for n in range(len(jobs_) + 1):
                for reading in itertools.combinations(jobs_, n):
                    fake = {job: (lambda _text, job=job: job in reading) for job in router.CLAIMS}
                    with mock.patch.dict(router.CLAIMS, fake):
                        whole = router._clause_reader("x", model, model.threshold)
                        other = router._other_reader("x", model, model.threshold, "apps")
                    self.assertEqual(other, None if whole == "apps" else whole, (top, p, reading))

    def test_a_clause_reading_the_classifier_contests_is_not_another_jobs_work(self):
        # The apps grammar reads "show one pane at a time" (as the clock); the
        # classifier is sure that clause is the panes job's, as at stage 0.
        self.assertEqual(router.claims("show one pane at a time"), ["apps"])
        route = router.route("switch to the previous tab, then show one pane at a time")
        self.assertEqual((route.stage, route.job), (1, "panes"))

    def test_clauses_split_at_breaks_but_not_inside_quotes_or_an_agents_task(self):
        import apps
        cases = {"split right; open solitaire": ["split right", "open solitaire"],
                 "split right, then open solitaire": ["split right", "open solitaire"],
                 "close tab 2 — show memory": ["close tab 2", "show memory"],
                 "close tab 2 - show memory": ["close tab 2", "show memory"],
                 "close tab 2\nshow memory": ["close tab 2", "show memory"],
                 "I'm bored, open solitaire": ["I'm bored", "open solitaire"],
                 "run 'make && make test and deploy' in the pane below":
                     ["run 'make && make test and deploy' in the pane below"],
                 "start codex in ~/x: fix the tests and push": ["start codex in ~/x: fix the tests and push"],
                 # Only an agent's task: anything else after a colon is still clauses.
                 "close tab 2: and show memory": ["close tab 2:", "show memory"],
                 "set it to v1.2 and show memory": ["set it to v1.2", "show memory"],
                 # Compact breaks: no space needed after a semicolon, full-width
                 # punctuation, a dash or a line break; a hyphen is a word's.
                 "split right;open solitaire": ["split right", "open solitaire"],
                 "split right\uff1bopen solitaire": ["split right", "open solitaire"],
                 "split right\u3002hide the clock": ["split right", "hide the clock"],
                 "split right\u2014open solitaire": ["split right", "open solitaire"],
                 "split right\u2028open solitaire": ["split right", "open solitaire"],
                 "set volume to 0.5;show memory": ["set volume to 0.5", "show memory"],
                 "open notes.txt in split-right": ["open notes.txt in split-right"],
                 # A list's bullets and numbers are not its words.
                 "- close tab 2\n- show memory": ["close tab 2", "show memory"],
                 "1. close tab 2\n2) show memory": ["close tab 2", "show memory"],
                 "* close tab 2\u2029\u2022 show memory": ["close tab 2", "show memory"],
                 "\t* split right\n\t* open solitaire": ["split right", "open solitaire"],
                 "  \u2022 close tab 2\n  \u25e6 show memory": ["close tab 2", "show memory"],
                 # NFKC, as the grammars read it; a shell's "&&".
                 "hide the clock \uff54\uff48\uff45\uff4e split right": ["hide the clock", "split right"],
                 "close tab 2 && hide the clock": ["close tab 2", "hide the clock"],
                 "close tab 2&&hide the clock": ["close tab 2", "hide the clock"],
                 # A backslash escapes a quote inside one.
                 'run "echo \\"a; show memory\\"" below': ['run "echo \\"a; show memory\\"" below'],
                 'run "echo \\\\a; show memory" below': ['run "echo \\\\a; show memory" below'],
                 "run $'a\\'; show memory' below": ["run $'a\\'; show memory' below"],
                 # Any indentation before a bullet, and a checkbox after it.
                 "\u1680* close tab 2\n\u1680* show memory": ["close tab 2", "show memory"],
                 "  - [ ] close tab 2\n  - [x] show memory": ["close tab 2", "show memory"],
                 "  \u25cf close tab 2\n  \u25cb show memory": ["close tab 2", "show memory"],
                 # Every kind of quote is one payload.
                 "execute \u201cecho hello; show memory; close tab 2\u201d below":
                     ["execute \u201cecho hello; show memory; close tab 2\u201d below"],
                 "execute `echo hello; show memory; close tab 2` below":
                     ["execute `echo hello; show memory; close tab 2` below"],
                 'execute "echo hello; show memory; close tab 2" below':
                     ['execute "echo hello; show memory; close tab 2" below'],
                 "execute \u2018echo hello; show memory\u2019 below":
                     ["execute \u2018echo hello; show memory\u2019 below"]}
        for text, parts in cases.items():
            self.assertEqual(router.clauses(text), parts, text)
        self.assertEqual(router.clauses("x " * apps.MAX_REQUEST), [])

    def test_a_router_failure_is_unsure_not_a_guess(self):
        for text in ("show me htop so I can check the cpu", "split right and run htop"):
            with mock.patch.object(router, "model", side_effect=router.RouterError("gone")):
                route = router.route(text)
            self.assertEqual((route.stage, route.job, route.candidates), ("error", None, []), text)

    def test_grammar_only_package_routes_exact_requests_and_clarifies_the_rest(self):
        import ask
        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.object(router, "MODEL_DIR", Path(tmp) / "router-model"), \
                mock.patch.object(router, "_model", None):
            self.assertEqual(router.route("split right").stage, "error")
            (Path(tmp) / "router-grammar-only").touch()
            for text, job in (("split right", "panes"), ("show recent files in here", "files")):
                route = router.route(text)
                self.assertEqual((route.stage, route.job, route.p), (0, job, None))
                self.assertIn(job, ask.explain(text))
            for text in ("hide the clock then split right", "hide the clock followed by split right"):
                route = router.route(text)
                self.assertEqual((route.stage, route.job, route.candidates), ("multi", None, ["panes", "apps"]))
            with mock.patch.object(router, "claims", return_value=["apps", "panes"]):
                self.assertEqual(router.route("an overlapping request").stage, 2)
            route = router.route("tell me a joke")
            self.assertEqual((route.stage, route.job, route.candidates), (2, None, []))
            router.MODEL_DIR.mkdir()
            self.assertEqual(router.route("split right").stage, "error")

    def test_an_altered_artifact_routes_nothing(self):
        with tempfile.TemporaryDirectory() as tmp:
            copy = Path(tmp) / "router-model"
            shutil.copytree(router.MODEL_DIR, copy)
            data = json.loads((copy / "router.json").read_bytes())
            data["bias"][0] += 1.0
            (copy / "router.json").write_text(json.dumps(data))
            with mock.patch.object(router, "MODEL_DIR", copy), mock.patch.object(router, "_model", None):
                route = router.route("close tab 2")
        self.assertEqual((route.stage, route.job), ("error", None))
        self.assertIn("digest", route.note)

    def test_a_grammar_that_fails_routes_nothing(self):
        broken = dict(router.CLAIMS, panes=mock.Mock(side_effect=RuntimeError("parser bug")))
        with mock.patch.object(router, "CLAIMS", broken):
            route = router.route("close tab 2")
        self.assertEqual((route.stage, route.job), ("error", None))
        self.assertIn("RuntimeError", route.note)

    def test_a_parser_fault_is_not_a_refusal(self):
        # Each grammar's own refusal type is "not this job's"; any other error,
        # a plain ValueError included, routes nothing.
        import desktop_grammar
        import files_job
        import pty_job
        import tmux_job
        for module in (files_job, pty_job, tmux_job, desktop_grammar):
            with mock.patch.object(module, "parse", side_effect=ValueError("parser bug")):
                route = router.route("close tab 2")
            self.assertEqual((route.stage, route.job), ("error", None), module.__name__)
            self.assertIn("ValueError", route.note)

    def test_the_router_reads_only_the_text(self):
        import kilix
        with mock.patch.object(kilix, "snapshot", side_effect=AssertionError("live state read")), \
                mock.patch("subprocess.run", side_effect=AssertionError("process started")):
            for text in ("close the logs pane", "is docker running", "focus the firefox window"):
                router.route(text)

    def test_routing_stays_under_five_milliseconds(self):
        # The whole route, grammars included, in CPU time (a busy machine
        # stretches wall time, not the work), over every job's test requests.
        # Requests naming an app cost most (p95 about 6 ms on apps alone).
        model = router.model()
        names = ["evals/router/probe.jsonl", "evals/test.jsonl"] + \
                [f"evals/{job}/test.jsonl" for job in ("agents", "apps", "files", "system")]
        texts = [json.loads(line)["request"] for name in names
                 for line in (HERE / name).read_text().splitlines() if line.strip()]
        for text in texts:
            router.route(text, model)
        best = {}
        for _ in range(3):      # each request's best of three: interference only adds
            for text in texts:
                start = time.thread_time()
                router.route(text, model)
                best[text] = min(best.get(text, 1.0), time.thread_time() - start)
        timings = sorted(best.values())
        self.assertLess(timings[int(0.95 * len(timings))], 0.005)


class Compatibility(unittest.TestCase):
    """Every request in the spent panes sets that the panes job admits stays with
    panes: a sure route never sends one elsewhere (unsure ones are answered by
    the panes job in the no-verb default). The current gate set is never read."""

    def test_spent_panes_requests_are_never_routed_away(self):
        gate = jobs.JOBS["panes"].heldout
        names = ["evals/dev.jsonl", "evals/test.jsonl"] + \
                [f"evals/heldout-v{i}.jsonl" for i in range(2, 15)]
        self.assertNotIn(gate, names)
        model = router.model()
        away, seen = [], 0
        for name in names:
            for line in (HERE / name).read_text().splitlines():
                case = json.loads(line) if line.strip() else {}
                if not case.get("expect"):
                    continue
                seen += 1
                route = router.route(case["request"], model)
                if route.stage in (0, 1) and route.job != "panes":
                    away.append((name, case["request"], route.job))
        self.assertGreater(seen, 1500)
        self.assertEqual(away, [])

    def test_the_agent_guides_no_verb_examples_stay_with_panes(self):
        # Kilix's docs/AGENTS.md teaches these as `kilix-needle "REQUEST"` calls.
        for text in ("split right", "run 'pwd' in the pane titled build",
                     "focus pane 12", "close pane 12"):
            route = router.route(text)
            self.assertEqual((route.stage, route.job), (0, "panes"), text)


if __name__ == "__main__":
    unittest.main()
