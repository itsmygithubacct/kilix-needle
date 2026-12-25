import support  # isolate live desktop and state before imports
from contextlib import redirect_stdout
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import agents_kilix as ak
import ask
import commands_ask
import compact
import compact_runner as runner


SOURCE={'pane_id':1,'broker':'a'*16}
TARGET={'pane_id':90,'broker':'b'*16}


class WorkflowTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name)
        self.host=runner.Host()
        self.calls=[]
        self.activity='idle'
        self.provider='claude'
        self.broker=TARGET['broker']
        self.missing=False
        self.copies=1
        self.start_status='created'
        self.journal=runner.Journal(self.root/'journal')
        self.patch('caller_info',return_value=(1,SOURCE['broker'],str(self.root)))
        self.patch('resolve_dir',return_value=self.root)
        self.patch('_listing',side_effect=self.listing)
        self.patch('_run',side_effect=self.send)
        p=patch.object(self.host,'dispatch',side_effect=self.dispatch);p.start();self.addCleanup(p.stop)
        p=patch.object(runner.apps_kilix,'_ready',return_value=True);self.ready=p.start();self.addCleanup(p.stop)
        p=patch.object(runner.compact_ready,'app_location',return_value=None);p.start();self.addCleanup(p.stop)
        p=patch.object(runner.compact_ready,'observe',return_value={'outcome':'pending'});p.start();self.addCleanup(p.stop)
        # One observation per call unless a test sets the clock itself.
        p=patch.object(runner,'LAUNCH_WAIT',0);p.start();self.addCleanup(p.stop)

    def patch(self,name,**kwargs):
        p=patch.object(ak,name,**kwargs);p.start();self.addCleanup(p.stop)

    def listing(self,argv):
        self.assertEqual(argv,['panes','list','--json'])
        panes=[] if self.missing else [{'pane_id':90+i,'broker':{'session_id':self.broker},
            'cwd':str(self.root),'activity':self.activity,
            'coding_session':{'provider':self.provider,'cwd':str(self.root)} if self.provider else None}
            for i in range(self.copies)]
        return {'panes':panes}

    def send(self,argv,timeout=30):
        self.calls.append(argv)
        self.assertEqual(argv[:2],['agent-control','send'])
        return '{}'

    def dispatch(self,request):
        self.calls.append(request)
        status='planned' if request['dry_run'] else self.start_status
        return {'status':status,'evidence':{'pane':dict(TARGET,tab_id=5,os_window_id=2)}}

    def run_request(self,request='start claude here',**kwargs):
        return runner.run(request,compact.exact_calls(request) or [],host=self.host,journal=self.journal,
                          operation_id='test-op',cwd=str(self.root),**kwargs)

    def mutations(self):
        return [c for c in self.calls if isinstance(c,list) or not c['dry_run'] and c['operation']!='operation.status']

    def test_ready_launch_requires_current_agent_evidence(self):
        result=self.run_request()
        self.assertEqual(result['items'][0]['outcome'],'done')
        self.assertTrue(result['items'][0]['evidence']['agent_startup_verified'])
        self.assertFalse(result['items'][0]['evidence']['completion_verified'])

    def test_pending_launch_can_be_observed_without_replaying(self):
        self.activity='starting';self.provider=None
        result=self.run_request()
        self.assertEqual(result['items'][0]['outcome'],'pending')
        self.activity='idle';self.provider='claude'
        self.assertEqual(self.run_request()['status'],0)
        self.assertEqual(len(self.mutations()),1)

    def clock(self,on_sleep=lambda now:None):
        """A clock that only sleeping advances; returns the list of sleeps."""
        now=[100.0];sleeps=[]
        def sleep(seconds):
            sleeps.append(seconds);now[0]+=seconds;on_sleep(now[0]-100)
        for name,value in (('time',lambda:now[0]),('monotonic',lambda:now[0]),('sleep',sleep)):
            p=patch.object(runner.time,name,side_effect=value);p.start();self.addCleanup(p.stop)
        p=patch.object(runner,'LAUNCH_WAIT',15);p.start();self.addCleanup(p.stop)
        return sleeps

    def test_agent_that_becomes_ready_in_the_wait_is_done_in_one_call(self):
        self.activity='starting';self.provider=None
        def progress(elapsed):
            if elapsed>=1:self.provider='claude';self.activity='agent'
            if elapsed>=3:self.activity='idle'
        sleeps=self.clock(progress)
        result=self.run_request()
        self.assertEqual((result['status'],result['items'][0]['outcome']),(0,'done'))
        self.assertEqual(sum(sleeps),3)
        self.assertEqual(len(self.mutations()),1)

    def test_agent_waiting_for_sign_in_stays_pending_and_names_its_pane(self):
        self.activity='agent'
        sleeps=self.clock()
        result=self.run_request()
        self.assertEqual((result['status'],result['items'][0]['outcome']),(1,'pending'))
        self.assertFalse(result['items'][0]['evidence']['agent_startup_verified'])
        self.assertEqual(sum(sleeps),15)
        self.assertEqual(len(self.mutations()),1)
        shown=commands_ask.render(result)
        self.assertIn('pending: pane 90. claude opened but is not ready',shown)
        self.assertIn('sign-in',shown)

    def test_interrupted_wait_keeps_the_receipt_and_never_replays(self):
        self.activity='agent'
        def interrupt(_elapsed):raise KeyboardInterrupt
        self.clock(interrupt)
        with self.assertRaises(KeyboardInterrupt):self.run_request()
        [record]=(self.root/'journal').glob('*.json')
        saved=json.loads(record.read_text())['items'][0]
        self.assertEqual(saved['receipt']['evidence']['pane']['pane_id'],90)
        self.activity='idle'
        self.assertEqual(self.run_request()['status'],0)
        self.assertEqual(len(self.mutations()),1)

    def test_new_codex_without_a_session_log_is_ready_at_its_empty_composer(self):
        self.activity='agent';self.provider='codex'
        result=self.run_request('start codex here')
        item=result['items'][0]
        self.assertEqual((result['status'],item['outcome']),(0,'done'))
        self.assertTrue(item['evidence']['agent_startup_verified'])
        self.assertEqual(item['evidence']['activity'],'agent')
        [check]=[c for c in self.calls if c['operation']=='agent.deliver']
        self.assertTrue(check['dry_run'])
        self.assertEqual((check['source'],check['target']),(SOURCE,TARGET))
        self.assertEqual(len(self.mutations()),1)

    def test_codex_at_a_refused_screen_or_in_another_state_stays_pending(self):
        self.provider='codex'
        original=self.dispatch
        def refuse(request):
            if request['operation']!='agent.deliver':return original(request)
            self.calls.append(request)
            return {'status':'blocked','error':'Codex composer is not visible'}
        with patch.object(self.host,'dispatch',side_effect=refuse):
            self.activity='agent'
            self.assertEqual(self.run_request('start codex here')['items'][0]['outcome'],'pending')
        checks=[c for c in self.calls if c['operation']=='agent.deliver']
        self.assertEqual(len(checks),1)
        self.activity='waiting'
        self.assertEqual(self.run_request('start codex here')['items'][0]['outcome'],'pending')
        self.assertEqual(len([c for c in self.calls if c['operation']=='agent.deliver']),1)
        self.assertEqual(len(self.mutations()),1)

    def test_wait_for_a_working_session_still_observes_once(self):
        self.activity='working'
        sleeps=self.clock()
        self.assertEqual(self.run_request('wait for claude here to finish')['items'][0]['outcome'],'pending')
        self.assertEqual(sleeps,[])

    def test_retry_uses_only_the_remaining_startup_time(self):
        self.activity = 'agent'
        with patch.object(runner.time, 'time', return_value=72):
            self.assertEqual(self.run_request()['items'][0]['outcome'], 'pending')
        sleeps = self.clock()
        result = self.run_request()
        self.assertEqual(sum(sleeps), 2)
        self.assertEqual(result['items'][0]['outcome'], 'timed_out')
        self.assertTrue(result['reused_operation'])
        self.assertEqual(len(self.mutations()), 1)
        self.activity = 'idle'
        self.assertEqual(self.run_request()['items'][0]['outcome'], 'done')
        self.assertEqual(sum(sleeps), 2)
        self.assertEqual(len(self.mutations()), 1)

    def test_startup_rejects_a_pane_replaced_while_waiting(self):
        self.activity = 'agent'
        sleeps = self.clock(lambda elapsed: setattr(self, 'broker', 'changed'))
        result = self.run_request()
        self.assertEqual(result['items'][0]['outcome'], 'failed')
        self.assertEqual(sum(sleeps), runner.LAUNCH_POLL)
        self.assertEqual(len(self.mutations()), 1)

    def test_observation_error_retains_the_original_pane(self):
        with patch.object(self.host, 'observe', side_effect=OSError('interrupted')):
            first = self.run_request()['items'][0]
        self.assertEqual(first['outcome'], 'uncertain')
        self.assertEqual(first['receipt']['evidence']['pane']['pane_id'], 90)
        with patch.object(self.host, 'recover', side_effect=AssertionError('receipt lost')):
            self.assertEqual(self.run_request()['items'][0]['outcome'], 'done')
        self.assertEqual(len(self.mutations()), 1)

    def test_late_startup_times_out_without_replay_and_can_be_observed_later(self):
        self.activity='starting';self.provider=None
        with patch.object(runner.time,'time',return_value=100):self.run_request()
        with patch.object(runner.time,'time',return_value=131):
            self.assertEqual(self.run_request()['items'][0]['outcome'],'timed_out')
        self.activity='idle';self.provider='claude'
        self.assertEqual(self.run_request()['status'],0)
        self.assertEqual(len(self.mutations()),1)

    def test_failed_launch_is_not_done(self):
        self.activity='failed';self.provider=None
        self.assertEqual(self.run_request()['items'][0]['outcome'],'failed')
        self.run_request()
        self.assertEqual(len(self.mutations()),1)

    def test_uncertain_launch_queries_receipt_and_never_resubmits(self):
        self.start_status='uncertain'
        self.assertEqual(self.run_request()['items'][0]['outcome'],'uncertain')
        self.start_status='created'
        self.assertEqual(self.run_request()['status'],0)
        self.assertEqual(len(self.mutations()),1)
        self.assertEqual(self.calls[-1]['operation'],'operation.status')

    def test_duplicate_completed_request_does_not_launch_again(self):
        first=self.run_request();second=self.run_request()
        self.assertEqual(first['items'],second['items'])
        self.assertFalse(first['reused_operation'])
        self.assertTrue(second['reused_operation'])
        self.assertEqual(len(self.mutations()),1)

    def test_operation_id_cannot_change_meaning(self):
        self.run_request()
        with self.assertRaises(runner.WorkflowError):self.run_request('start codex here')
        self.assertEqual(len(self.mutations()),1)

    def test_identity_reuse_never_verifies_startup(self):
        self.broker='c'*16
        self.assertEqual(self.run_request()['items'][0]['outcome'],'failed')

    def test_missing_observed_directory_is_not_inferred_from_the_caller(self):
        pane=self.listing(['panes','list','--json'])['panes'][0]
        pane.pop('cwd');pane['coding_session'].pop('cwd')
        with patch.object(self.host,'snapshot',return_value=[pane]):
            self.assertEqual(self.run_request()['items'][0]['outcome'],'failed')

    def test_wait_observes_same_existing_session(self):
        self.activity='working'
        self.assertEqual(self.run_request('wait for claude here to finish')['items'][0]['outcome'],'pending')
        self.activity='idle'
        self.assertEqual(self.run_request('wait for claude here to finish')['status'],0)
        self.assertEqual(self.mutations(),[])

    def ask_jobs(self, confirm=None):
        session = commands_ask.Session(host=self.host, journal=self.journal, cwd=str(self.root))
        return ask.Jobs(None, None, confirm=confirm or self.fail, agent=False, commands=session)

    def test_unique_session_is_messaged_once_without_a_question(self):
        self.provider = 'codex'
        jobs = self.ask_jobs()
        out = io.StringIO()
        with patch.object(ask, '_yes', side_effect=AssertionError('asked')), redirect_stdout(out):
            self.assertEqual(ask.interactive('tell codex in pane 90: Check  notes', jobs), 0)
        self.assertIn('submitted: message to codex in pane 90', out.getvalue())
        self.assertNotIn('would', out.getvalue())
        [sent] = self.mutations()
        self.assertEqual(sent[sent.index('--text') + 1], 'Check  notes')
        self.assertEqual(sent[sent.index('--expect-broker') + 1], self.broker)

    def test_auto_consent_does_not_carry_over_to_a_new_broker(self):
        self.provider = 'codex'
        jobs = self.ask_jobs()
        text = 'tell codex here: Verify the docs'
        plan = ask.ask(text, jobs, act=False)
        self.assertFalse(plan['needs_confirmation'])
        self.broker = 'f' * 16
        result = ask.ask(text, jobs, act=True)
        self.assertEqual(result['status'], 1)
        self.assertIn('changed', result['note'])
        self.assertEqual(self.mutations(), [])

    def test_directory_message_cannot_follow_a_session_change_inside_a_pane(self):
        self.provider = 'codex'
        request = 'tell codex here: Verify the docs'
        jobs = self.ask_jobs()
        first = self.listing(['panes', 'list', '--json'])
        later = self.listing(['panes', 'list', '--json'])
        first['panes'][0]['coding_session']['session_id'] = 'original'
        later['panes'][0]['coding_session']['session_id'] = 'replacement'
        with patch.object(ak, '_listing', side_effect=[first, later, later]):
            self.assertFalse(ask.ask(request, jobs, act=False)['needs_confirmation'])
            result = ask.ask(request, jobs, act=True)
        self.assertEqual(result['status'], 1)
        self.assertIn('changed', result['note'])
        self.assertEqual(self.mutations(), [])

    def test_directory_message_rechecks_uniqueness_and_liveness_at_submission(self):
        self.provider = 'codex'
        request = 'tell codex here: Verify the docs'
        for change in ('ended', 'replacement', 'second match'):
            with self.subTest(change=change):
                first = self.listing(['panes', 'list', '--json'])
                later = self.listing(['panes', 'list', '--json'])
                pane = later['panes'][0]
                if change == 'second match':
                    later['panes'].append(dict(pane, pane_id=91, broker='d' * 16))
                elif change == 'replacement':
                    pane['coding_session']['session_id'] = 'replacement'
                else:
                    pane['coding_session']['state'] = 'ended'
                with patch.object(ak, '_listing', side_effect=[first, first, later]):
                    result = ask.ask(request, self.ask_jobs(), act=True)
                self.assertEqual(result['status'], 1)
                self.assertEqual(self.mutations(), [])

    def test_verified_start_has_a_receipt_and_reversal_advice(self):
        self.provider = 'codex'
        result = ask.ask('start codex here in a new pane below', self.ask_jobs(), act=True)
        self.assertEqual(result['status'], 0)
        self.assertFalse(result['needs_confirmation'])
        self.assertIn('pane 90', ask.render(result))
        self.assertIn('Close the new pane 90', ask.render(result))
        self.assertEqual(len(self.mutations()), 1)

    def test_human_no_verb_cli_uses_the_verified_launcher_without_folder_trust(self):
        import needle_cli
        self.provider = 'codex'
        with patch.object(runner, 'Host', return_value=self.host), \
                patch.object(runner, 'Journal', return_value=self.journal), \
                patch.object(ak, 'perform', side_effect=AssertionError('legacy launch')), \
                patch.object(needle_cli, 'open_runtime', side_effect=AssertionError('model')), \
                patch.object(needle_cli, '_terminal_confirm', side_effect=AssertionError('asked')), \
                redirect_stdout(io.StringIO()) as output:
            self.assertEqual(needle_cli.main(['--json', 'start codex here']), 0)
            record = json.loads(output.getvalue())
        self.assertEqual(record['route']['job'], 'commands')
        request, = self.mutations()
        self.assertEqual(request['operation'], 'agent.launch')
        self.assertIs(request['params']['trust_folder'], False)

    def test_no_verb_preview_of_named_pdf_and_pane_message_never_acts(self):
        import needle_cli
        self.provider = 'codex'
        (self.root / 'A B.pdf').write_bytes(b'%PDF-1.4\n')
        for text in ('preview open "A B.pdf" in kilix-pdf', 'plan: tell codex in pane 90: review'):
            with self.subTest(text=text), patch.object(runner, 'Host', return_value=self.host), \
                    patch.object(runner, 'Journal', return_value=self.journal), \
                    patch.object(needle_cli, 'open_runtime', side_effect=AssertionError('model')), \
                    redirect_stdout(io.StringIO()) as output:
                self.assertEqual(needle_cli.main(['--yes', '--json', text]), 0)
                self.assertTrue(json.loads(output.getvalue())['preview'])
                self.assertEqual(self.mutations(), [])

    def test_no_verb_preflight_error_returns_one_record_without_a_fallback(self):
        import needle_cli
        self.copies = 2
        self.provider = 'codex'
        with patch.object(runner, 'Host', return_value=self.host), \
                patch.object(runner, 'Journal', return_value=self.journal), \
                patch.object(ak, 'perform', side_effect=AssertionError('legacy fallback')), \
                patch.object(needle_cli, 'open_runtime', side_effect=AssertionError('model')), \
                redirect_stdout(io.StringIO()) as output:
            self.assertEqual(needle_cli.main(['--json', '--yes', 'tell codex here: check docs']), 1)
        record = json.loads(output.getvalue())
        self.assertEqual(record['items'][0]['outcome'], 'refused')
        self.assertTrue(record['items'][0]['reason'])
        self.assertEqual(self.mutations(), [])

    def test_preflighted_viewer_runs_without_a_prompt_but_never_claims_early_success(self):
        path = self.root / 'Atlas.pdf'
        path.write_bytes(b'%PDF-1.4\n')
        result = ask.ask('open Atlas.pdf in kilix-pdf', self.ask_jobs(), act=True)
        self.assertFalse(result['needs_confirmation'])
        self.assertEqual(result['items'][0]['outcome'], 'pending')
        self.assertIn('Atlas.pdf', ask.render(result))
        self.assertIn('Close the new tab containing pane 90', ask.render(result))
        self.assertEqual(len(self.mutations()), 1)

    def test_wait_and_multiple_actions_use_different_consent(self):
        self.provider = 'codex'
        questions = []
        jobs = self.ask_jobs(questions.append)
        self.assertEqual(ask.ask('wait for pane 90', jobs, act=True)['status'], 0)
        self.assertEqual(questions, [])
        result = ask.ask('open calculator then open notepad', jobs, act=True)
        self.assertEqual(result['status'], 1)
        self.assertEqual(len(questions), 1)
        self.assertIn('kilix-calculator', questions[0])
        self.assertIn('kilix-notepad', questions[0])
        self.assertEqual(self.mutations(), [])

    @unittest.mock.patch.dict('os.environ', {'KILIX_ASK_CONFIRM': 'always'})
    def test_replacement_session_needs_its_own_confirmation(self):
        self.provider = 'codex'
        session = commands_ask.Session(host=self.host, journal=self.journal, cwd=str(self.root))
        jobs = ask.Jobs(None, None, confirm=lambda _: False, agent=False, commands=session)
        request = 'tell codex here: check the notes'

        def replace_session(_question):
            self.broker = 'f' * 16
            return True

        output = io.StringIO()
        with patch.object(ask, '_yes', side_effect=replace_session), redirect_stdout(output):
            self.assertEqual(ask.interactive(request, jobs), 1)
        self.assertIn('pane 90', output.getvalue())
        self.assertIn('confirm again', output.getvalue())
        self.assertEqual(self.mutations(), [])
        self.assertFalse(list(self.journal.root.glob('*.json')))
        with patch.object(ask, '_yes', return_value=True), redirect_stdout(output):
            self.assertEqual(ask.interactive(request, jobs), 0)
        [sent] = self.mutations()
        self.assertEqual(sent[sent.index('--expect-broker') + 1], self.broker)

    def test_missing_or_multiple_target_never_receives_message(self):
        for copies in (0,2):
            self.copies=copies
            with self.assertRaises(ak.AgentsError):self.run_request('tell claude here: say "ready"')
            self.assertEqual(self.mutations(),[])

    def test_modal_target_receives_nothing(self):
        self.activity='waiting'
        with self.assertRaises(runner.WorkflowError):self.run_request('tell claude here: say "ready"')
        self.assertEqual(self.mutations(),[])

    def test_literal_message_submitted_once_without_claiming_task_completion(self):
        request='tell claude here: say "ready"'
        result=self.run_request(request)
        self.assertEqual(result['items'][0]['outcome'],'submitted')
        self.assertFalse(result['items'][0]['receipt']['completion_verified'])
        self.run_request(request)
        self.assertEqual(len(self.mutations()),1)
        argv=self.mutations()[0]
        self.assertEqual(argv[argv.index('--text')+1],'say "ready"')

    def test_transport_error_does_not_repeat_message(self):
        with patch.object(ak,'_run',side_effect=ak.AgentsError('timeout')):
            result=self.run_request('tell claude here: check it')
        self.assertEqual(result['items'][0]['outcome'],'uncertain')
        self.assertEqual(self.run_request('tell claude here: check it')['items'][0]['outcome'],'uncertain')
        self.assertEqual(self.mutations(),[])

    def test_entire_batch_preflight_prevents_earlier_side_effects(self):
        self.ready.return_value=False
        with self.assertRaises(runner.WorkflowError):self.run_request('start claude here and open the pdf viewer')
        self.assertEqual(self.mutations(),[])

    def test_viewer_receipt_stays_pending_until_readiness_is_known(self):
        result=self.run_request('open the pdf viewer')
        self.assertEqual(result['items'][0]['outcome'],'pending')
        self.run_request('open the pdf viewer')
        self.assertEqual(len(self.mutations()),1)

    def test_pdf_path_is_one_literal_argument_and_install_is_disabled(self):
        path=self.root/'please and then open.pdf';path.write_bytes(b'%PDF-1.4\n')
        result=self.run_request('open '+json.dumps(str(path)))
        self.assertEqual(result['items'][0]['outcome'],'pending')
        argv=self.mutations()[0]['params']['argv']
        self.assertEqual(argv[-2:],['--',str(path)])
        self.assertIn('KILIX_APP_AUTO_INSTALL=0',argv)

    def test_relative_launch_directory_is_a_path_and_never_an_alias(self):
        target=self.root/'docs'
        target.mkdir()
        request='launch codex in ./docs in a new pane to the left of this one using gpt-6'
        ak.resolve_dir.return_value=target
        step=self.run_request(request,dry_run=True)['items'][0]['step']
        ak.resolve_dir.assert_called_once_with(str(target),cwd=str(self.root))
        self.assertEqual(step['params']['cwd'],str(target))
        self.assertEqual(step['params']['direction'],'left')
        self.assertEqual(step['params']['model'],'gpt-6')
        self.assertFalse(step['params']['trust_folder'])
        with self.assertRaisesRegex(runner.WorkflowError,'directory'):
            self.run_request('start codex in ./absent')
        self.assertEqual(self.mutations(),[])

    def test_relative_pdf_uses_the_callers_directory_in_both_plan_and_launch(self):
        path=self.root/'Maps'/'May 1.pdf'
        path.parent.mkdir()
        path.write_bytes(b'%PDF-1.4\n')
        request='open "./Maps/May 1.pdf" in kilix-pdf'
        plan=self.run_request(request,dry_run=True)
        step=plan['items'][0]['step']
        self.assertEqual(step['args']['file_path'],str(path))   # readiness evidence
        self.assertEqual(step['params']['argv'][-2:],['--',str(path)])
        self.assertEqual(self.mutations(),[])
        self.run_request(request,expected_plan=plan['plan_id'])
        self.assertEqual(self.mutations()[0]['params'],step['params'])

    def test_missing_relative_pdf_or_unknown_cwd_cannot_launch(self):
        request='open missing.pdf in kilix-pdf'
        with self.assertRaisesRegex(runner.WorkflowError,'readable file'):
            self.run_request(request)
        for cwd in (None,'relative'):
            action=compact.admit(request,compact.exact_calls(request)).actions[0]
            with self.assertRaisesRegex(runner.WorkflowError,'directory'):
                self.host.prepare(action,cwd,SOURCE,'test-op')
        self.assertEqual(self.mutations(),[])

    def test_pending_first_action_pauses_later_batch(self):
        self.provider=None
        result=self.run_request('start claude here and open the calculator')
        self.assertEqual(len(result['items']),1)
        self.assertEqual(len(self.mutations()),1)

    def test_plan_never_records_an_execution(self):
        result=self.run_request(dry_run=True)
        self.assertEqual(result['items'][0]['outcome'],'would')
        self.assertEqual(self.mutations(),[])
        self.assertEqual(list((self.root/'journal').glob('*.json')),[])

    def test_journal_does_not_follow_record_symlinks(self):
        location=self.root/'journal';location.mkdir(mode=0o700)
        external=self.root/'external';external.write_text('untouched')
        (location/'test-op.json').symlink_to(external)
        with self.assertRaises(OSError):self.run_request()
        self.assertEqual(external.read_text(),'untouched')
        self.assertEqual(self.mutations(),[])


if __name__=='__main__':unittest.main()


class PaneTargetRunner(unittest.TestCase):
    """A session named by its pane is verified by the runner before a
    keystroke: never the request's words alone. Fakes only; no real pane."""
    BROKER = 'b' * 16

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.host = runner.Host()
        self.journal = runner.Journal(self.root / 'journal')
        self.sent = []
        self.later = []
        self.panes = {90: self.agent_pane(90, 'claude'), 91: self.agent_pane(91, 'codex', broker='c' * 16)}
        for name, kwargs in (('caller_info', {'return_value': (1, SOURCE['broker'], str(self.root))}),
                             ('_listing', {'side_effect': self.listing}), ('_run', {'side_effect': self.send})):
            p = patch.object(ak, name, **kwargs); p.start(); self.addCleanup(p.stop)
        p = patch.object(self.host, 'dispatch', side_effect=AssertionError('no launch here')); p.start(); self.addCleanup(p.stop)

    def agent_pane(self, number, provider, *, broker=BROKER, activity='idle', state='live'):
        return {'pane_id': number, 'broker': {'session_id': broker}, 'cwd': str(self.root), 'activity': activity,
                'process': {'name': provider, 'foreground': [{'argv': [provider]}]},
                'coding_session': {'provider': provider, 'cwd': str(self.root), 'state': state}}

    def program_pane(self, number, program, *, activity='shell'):
        return {'pane_id': number, 'broker': {'session_id': self.BROKER}, 'cwd': str(self.root), 'activity': activity,
                'process': {'name': program, 'foreground': [{'argv': ['/usr/bin/' + program]}]}, 'coding_session': None}

    def listing(self, argv):
        self.assertEqual(argv, ['panes', 'list', '--json'])
        panes = list(self.panes.values())
        if self.later:      # the panes change after this snapshot
            self.later.pop(0)()
        return {'panes': panes}

    def send(self, argv, timeout=30):
        self.assertEqual(argv[:2], ['agent-control', 'send'])
        self.sent.append(argv)
        return '{}'

    def run_request(self, request, operation_id=None, **kwargs):
        calls = compact.exact_calls(request)
        self.assertTrue(calls, request)
        self.runs = getattr(self, 'runs', 0) + 1
        return runner.run(request, calls, host=self.host, journal=self.journal,
                          operation_id=operation_id or f'pane-op-{self.runs}', cwd=str(self.root), **kwargs)

    def refused(self, request, reason):
        with self.assertRaisesRegex((ak.AgentsError, runner.WorkflowError), reason):
            self.run_request(request)
        self.assertEqual(self.sent, [])

    def test_a_verified_agent_pane_receives_the_message_bound_to_its_broker(self):
        result = self.run_request('Tell pane 90: rerun step 4 and report')
        self.assertEqual(result['items'][0]['outcome'], 'submitted')
        self.assertEqual(self.sent, [['agent-control', 'send', '90', '--expect-broker', self.BROKER,
                                      '--text', 'rerun step 4 and report', '--submit']])

    def test_a_named_agent_and_broker_must_match(self):
        self.run_request('tell the codex session in pane 91 on broker ' + 'c' * 16 + ': go on')
        self.assertEqual(self.sent[0][2:5], ['91', '--expect-broker', 'c' * 16])
        self.sent.clear()
        self.refused('tell claude in pane 91: go on', 'holds a codex session, not claude')
        self.refused('tell pane 90 on broker ' + 'd' * 16 + ': go on', 'has broker b+, not d+')

    def test_a_shell_an_editor_or_a_tmux_client_is_refused(self):
        for program in ('bash', 'vim', 'tmux'):
            with self.subTest(program=program):
                self.panes[92] = self.program_pane(92, program)
                self.refused('Tell pane 92: rm -rf build', 'holds no live coding-agent session')
        self.panes[92] = self.program_pane(92, 'tmux')
        self.refused('Tell pane 92: hi', 'inside tmux cannot be read')

    def test_a_pane_that_is_gone_or_the_callers_own_is_refused(self):
        self.refused('Tell pane 93: hi', 'pane 93 is gone')
        self.panes[1] = self.agent_pane(1, 'claude', broker=SOURCE['broker'])
        self.refused('Tell pane 1: hi', 'the pane this request comes from')

    def test_an_unreadable_waiting_ended_or_busy_session_is_refused(self):
        self.panes[90] = self.agent_pane(90, 'claude', activity='agent')
        self.refused('Tell pane 90: hi', 'cannot read the state')
        self.panes[90] = self.agent_pane(90, 'claude', activity='waiting')
        self.refused('Tell pane 90: hi', 'unreadable or waiting for input')
        self.panes[90] = self.agent_pane(90, 'claude', state='ended')
        self.refused('Tell pane 90: hi', 'no live coding-agent session')
        self.panes[91] = self.agent_pane(91, 'codex', activity='working')
        self.refused('Tell pane 91: hi', 'only while idle')
        self.panes[90] = self.agent_pane(90, 'kimi')
        self.panes[90]['coding_session']['provider'] = 'mystery'
        self.refused('Tell pane 90: hi', 'does not message')

    def test_a_pane_replaced_or_changed_after_the_plan_receives_nothing(self):
        request = 'Tell pane 90: rerun step 4'
        for replacement in (self.agent_pane(90, 'claude', broker='e' * 16),     # another session took the number
                            self.agent_pane(90, 'codex')):                       # another agent runs there now
            with self.subTest(replacement=replacement['coding_session']['provider']):
                self.panes[90] = self.agent_pane(90, 'claude')
                plan = self.run_request(request, operation_id='plan-then-run', dry_run=True)
                self.assertEqual(plan['items'][0]['step']['target'], {'pane_id': 90, 'broker': self.BROKER})
                self.panes[90] = replacement
                result = self.run_request(request, operation_id='plan-then-run', expected_plan=plan['plan_id'])
                self.assertEqual(result['status'], 1)
                self.assertIn('confirm again', result['note'])
                self.assertEqual(self.sent, [])

    def test_a_pane_that_changes_between_the_check_and_the_send_receives_nothing(self):
        for changed in (lambda: self.panes.update({90: self.agent_pane(90, 'codex')}),
                        lambda: self.panes.update({90: self.agent_pane(90, 'claude', broker='e' * 16)}),
                        lambda: self.panes.pop(90),
                        lambda: self.panes.update({90: self.agent_pane(90, 'claude', activity='waiting')})):
            with self.subTest():
                self.panes[90] = self.agent_pane(90, 'claude')
                self.later = [changed]
                result = self.run_request('Tell pane 90: rerun step 4')
                self.assertNotEqual(result['items'][0]['outcome'], 'submitted')
                self.assertEqual(self.sent, [])

    def test_a_pane_wait_observes_without_typing(self):
        self.panes[90]['activity'] = 'working'
        self.assertEqual(self.run_request('wait for pane 90 to finish')['items'][0]['outcome'], 'pending')
        self.panes[90]['activity'] = 'idle'
        self.assertEqual(self.run_request('wait for pane 90 to finish')['status'], 0)
        self.assertEqual(self.sent, [])

    def test_the_named_session_is_bound_to_the_plan_and_checked_again(self):
        request = 'tell pane 91 (checks): go'
        self.refused(request, 'cannot verify label')
        self.panes[91]['coding_session'].update(title='other')
        self.refused(request, 'does not match')
        self.panes[91]['coding_session'].update(title='checks', session_id='first')
        plan = self.run_request(request, dry_run=True, operation_id='check-id')
        self.panes[91]['coding_session'].update(session_id='second')
        self.assertEqual(self.run_request(request, operation_id='check-id',
                                          expected_plan=plan['plan_id'])['status'], 1)
        def replace():
            changed = self.agent_pane(91, 'codex', broker='c' * 16)
            changed['coding_session'].update(title='other', session_id='second')
            self.panes[91] = changed
        self.later = [replace]
        self.assertIn('does not match', self.run_request(request)['items'][0]['reason'])
        self.assertEqual(self.sent, [])
        self.assertEqual(self.run_request('wait for pane 91 (other)')['status'], 0)
        self.assertEqual(self.run_request('tell pane 91 (other): go')['status'], 0)
        self.assertEqual(len(self.sent), 1)
