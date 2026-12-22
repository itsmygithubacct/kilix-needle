"""Agent messages through both MCP entry points. Only a fake broker can run."""
import json
from pathlib import Path
import unittest
from unittest.mock import Mock, patch

import support  # noqa: F401
import agents
import agents_kilix as host
import commands_contract
import mcp_server


BROKER = 'b' * 16


def pane(number=7, provider='codex', *, activity='idle', broker=BROKER, **coding):
    return {'pane_id': number, 'broker': {'session_id': broker}, 'activity': activity,
            'coding_session': {'provider': provider, 'state': 'live', 'cwd': '/work',
                               'session_id': 'one', **coding}}


class Messages(unittest.TestCase):
    def setUp(self):
        self.caller = {'caller_pane': 1, 'panes': [
            {'pane_id': 1, 'broker': 'a' * 16, 'cwd': '/caller'}]}
        self.snapshot, self.later, self.sent = [pane()], None, []
        loader = Mock(side_effect=AssertionError('loaded a model'))
        self.addCleanup(loader.assert_not_called)
        self.server = mcp_server.Server(loader)
        self.addCleanup(self.server.close)
        self.enterContext(patch.object(host, '_run', side_effect=self.run_fake))

    def run_fake(self, argv, timeout=30):
        if argv == ['agent-control', 'list']:
            return json.dumps(self.caller)
        if argv == ['panes', 'list', '--json']:
            panes = self.snapshot
            if self.later is not None:
                self.snapshot = self.later
            return json.dumps({'panes': panes})
        if argv[:2] == ['agent-control', 'send']:
            self.sent.append(argv)
            return '{}'
        if argv[:2] == ['panes', 'wait'] and self.sent:
            return '{}'
        self.fail(f'unexpected command {argv!r}')

    def call(self, name, request):
        result = self.server.call_tool('kilix_' + name, {'request': request})
        self.assertEqual(json.loads(result['content'][0]['text']), result['structuredContent'])
        self.assertEqual(result['isError'], result['structuredContent']['status'] != 0)
        return result['structuredContent']

    def refused(self, name, request):
        record = self.call(name, request)
        self.assertEqual(record['status'], 1, record)
        self.assertEqual(self.sent, [])
        return (record.get('items') or [{}])[0].get('reason') or record['note']

    def test_each_tool_advertises_a_working_example_and_caller_check(self):
        for tool in mcp_server.TOOL_LIST:
            if tool['name'].startswith(('kilix_agents_', 'kilix_ask_')):
                self.assertIn('verified caller', tool['description'])
                self.assertIn('tell codex in pane 7: check tests', tool['description'])

    def test_plans_and_direct_acts_share_one_literal_reading_and_broker(self):
        body = 'Review the  diff. Do not merge. ' + 'ü' * 300
        for job, prefix in (('agents', ''), ('ask', ''), ('ask', 'agents: ')):
            for header in ('tell codex in pane 7', 'Message the session in Kilix pane 7',
                           'Send this message to the existing Codex session in pane 7',
                           'tell pane 7 with broker ' + BROKER):
                with self.subTest(job=job, prefix=prefix, header=header):
                    self.sent.clear()
                    request = prefix + header + ': ' + body
                    expected = ['agent-control', 'send', '7', '--expect-broker', BROKER,
                                '--text', body, '--submit']
                    plan = self.call(job + '_plan', request)
                    item, = plan['items']
                    self.assertEqual((plan['status'], item['outcome'], item['argv']),
                                     (0, 'would', expected))
                    self.assertIn('pane 7', item['summary'])
                    self.assertEqual(self.sent, [])
                    act = self.call(job + '_act', request)
                    self.assertEqual((act['status'], act['items'][0]['outcome']), (0, 'done'))
                    self.assertEqual(self.sent, [expected])

    def test_direct_act_accepts_a_quoted_message_and_respects_steering(self):
        self.snapshot = [pane(provider='grok', activity='working')]
        result = self.call('ask_act', 'message pane 7 "Check this."')
        self.assertEqual(result['items'][0]['delivery'], 'queued')
        self.assertEqual(self.sent[0][-2], 'Check this.')

    def test_label_is_part_of_the_exact_address_for_both_tools(self):
        for job in ('ask', 'agents'):
            for target in (pane(provider='grok', title='grok-build'),
                           dict(pane(provider='grok'), title='grok-build')):
                self.snapshot, self.sent = [target], []
                request = f'Message Grok in Kilix pane 7 (grok-build) (broker {BROKER}): review (2)'
                plan = self.call(job + '_plan', request)
                self.assertEqual(plan['status'], 0, plan)
                self.assertIn('pane 7 (grok-build) with broker ' + BROKER, plan['items'][0]['summary'])
                self.assertEqual(self.sent, [])
                self.assertEqual(self.call(job + '_act', request)['status'], 0)
                self.assertEqual(self.sent, [['agent-control', 'send', '7', '--expect-broker', BROKER,
                                             '--text', 'review (2)', '--submit']])

    def test_a_label_is_never_guessed_or_ignored(self):
        request = 'Tell pane 7 (build): run'
        for tool in ('ask_plan', 'ask_act', 'agents_plan', 'agents_act'):
            for target in (pane(title='Build'), pane(title='build-1'), pane(title='build '),
                           dict(pane(title='other'), title='build')):
                self.snapshot = [target]
                reason = self.refused(tool, request)
                self.assertIn("label 'build' does not match", reason)
                self.assertIn('pane 7', reason)
                self.assertIn('kilix panes list --json', reason)
            self.snapshot = [pane(cwd='/work/build', session_id='build')]
            self.assertIn('cannot verify label', self.refused(tool, request))
        self.snapshot = [pane(title='build')]
        self.assertIn('holds a codex', self.refused('ask_act', 'tell grok in pane 7 (build): run'))
        self.assertIn('broker', self.refused('agents_act', 'tell pane 7 (build) broker ' + 'c' * 16 + ': run'))
        self.assertIn('missing', self.refused('agents_act', 'tell pane 7 (build)'))
        for later in (pane(), pane(title='new'), pane(title='build', session_id='two')):
            self.snapshot, self.later = [pane(title='build')], [later]
            self.assertTrue(self.refused('agents_act', request))

    def test_label_cannot_be_dropped_rewritten_or_proposed_by_a_model(self):
        for request in ('tell pane 7 (Build.1_test): go', 'message pane 7 (Build.1_test) "go"'):
            calls = commands_contract.exact_calls(request)
            self.assertEqual(agents.pane_message(request).args['label'], 'Build.1_test')
            self.assertFalse(commands_contract.admit(request, calls, published=True).actions)
            for change in ('new', None):
                altered = dict(calls[0]['arguments'])
                if change:
                    altered['label'] = change
                else:
                    del altered['label']
                self.assertFalse(commands_contract.admit(request, [dict(calls[0], arguments=altered)]).actions)
        for bad in ('()', '(broker)', '(broker bad)', '(a) (b)', '(pane 8)', '(from pane 1)',
                    '(two words)', '(a/b)', '(a', '(x:y)', '(' + 'x' * 129 + ')'):
            with self.subTest(bad=bad):
                request = 'tell pane 7 ' + bad + ': go'
                self.assertIsNone(agents.pane_message(request))
                with patch.object(agents, 'grammar_proposal', side_effect=AssertionError('retried by directory')):
                    for job in ('agents_act', 'ask_act'):
                        self.assertTrue(self.refused(job, request))

    def test_bad_target_or_caller_never_gets_a_send(self):
        for targets, request in (
                ([], 'tell pane 7: go'),
                ([pane(), pane()], 'tell pane 7: go'),
                ([pane(1)], 'tell pane 1: go'),
                ([pane()], 'tell grok in pane 7: go'),
                ([pane()], 'tell pane 7 broker ' + 'c' * 16 + ': go'),
                ([pane(broker=None)], 'tell pane 7: go'),
                ([pane(state='ended')], 'tell pane 7: go'),
                ([pane(cwd='relative')], 'tell pane 7: go'),
                ([pane(activity='working')], 'tell pane 7: go'),
                ([pane(activity='waiting')], 'tell pane 7: go'),
                ([pane(activity='agent')], 'tell pane 7: go'),
                ([dict(pane(), coding_session=None)], 'tell pane 7: go')):
            self.snapshot = targets
            for job in ('agents_plan', 'agents_act', 'ask_plan', 'ask_act'):
                with self.subTest(job=job, targets=targets):
                    self.assertTrue(self.refused(job, request))
        self.snapshot = [pane()]
        for self.caller in ({}, {'panes': [{'broker': 'a' * 16}]},
                            {'caller_pane': 1, 'panes': [{'pane_id': 1}]}):
            self.assertTrue(self.refused('ask_act', 'tell pane 7: go'))

    def test_malformed_identities_fail_before_delivery(self):
        valid = self.caller
        owner, = valid['panes']
        for rows in (None, [owner, owner], [dict(owner, pane_id=True)], [dict(owner, pane_id=1.0)],
                     [dict(owner, broker=' ')], [dict(owner, broker={'session_id': 'a b'})]):
            self.caller = dict(valid, panes=rows)
            for job in ('agents_act', 'ask_act'):
                with self.subTest(job=job, rows=rows):
                    self.assertTrue(self.refused(job, 'tell pane 7: go'))
        self.caller = valid
        for target in (pane(7.0), pane(broker=' '), pane(broker='b\nb')):
            self.snapshot = [target]
            self.assertTrue(self.refused('agents_act', 'tell pane 7: go'))

    def test_target_is_checked_again_just_before_sending(self):
        for changed in ([], [pane(), pane()], [pane(broker='c' * 16)], [pane(provider='grok')],
                        [pane(activity='waiting')], [pane(state='ended')], [pane(cwd='/other')],
                        [pane(session_id='two')]):
            for name in ('agents_act', 'ask_act'):
                with self.subTest(name=name, changed=changed):
                    self.snapshot, self.later = [pane()], changed
                    self.assertTrue(self.refused(name, 'tell pane 7: go'))

    def test_only_one_whole_message_uses_the_pane_path(self):
        for request in ('tell pane 7: "  "', 'tell pane 7: /exit', 'tell pane 7: !pwd',
                        'tell pane 7: ' + 'ü' * 513, 'tell pane 7: go\nclose tab 2',
                        'tell pane 7 from pane 1: go', 'tell pane 7 in /work: go',
                        'tell pane 7 broker abc: go', 'tell pane 7 and pane 8: go',
                        'tell pane 7: "go"; then open calculator', 'start codex in /work: check pane 7',
                        'do not tell pane 7: go', 'if idle, tell pane 7: go'):
            with self.subTest(request=request):
                self.assertIsNone(agents.pane_message(request))
        request = 'tell pane 7: go'
        calls = commands_contract.exact_calls(request)
        self.assertFalse(commands_contract.admit(request, calls, published=True).actions)
        self.assertNotIn('pane', agents.ARG_NAMES['tell'])

    def test_multiple_matches_name_the_live_choices_and_give_valid_wording(self):
        self.snapshot = [pane(9), pane(7), pane(3, state='ended'), pane(1), pane(10, 'grok')]
        with patch.object(host, 'resolve_dir', return_value=Path('/work')):
            reason = self.refused('agents_act', 'tell codex in /work: review the tests')
        self.assertIn('2 live codex sessions', reason)
        self.assertIn('pane 7, pane 9', reason)
        self.assertNotIn('pane 3', reason)
        self.assertNotIn('pane 1', reason)
        example = reason.split("'")[1]
        self.assertEqual(self.call('agents_plan', example)['status'], 0)
        self.assertEqual(self.sent, [])

    def test_a_missing_session_says_how_to_find_it(self):
        self.snapshot = [pane(1), pane(9, state='ended'), pane(10, 'grok')]
        with patch.object(host, 'resolve_dir', return_value=Path('/work')):
            reason = self.refused('ask_plan', 'agents: tell codex in /work: check results')
        self.assertIn('no live codex sessions', reason)
        self.assertIn('kilix panes list --json', reason)
        self.assertIn('kilix panes list', self.refused('agents_act', 'tell pane 8: go'))

    def test_a_directory_does_not_bind_to_a_replacement_session(self):
        with patch.object(host, 'resolve_dir', return_value=Path('/work')):
            for replacement in (pane(broker='c' * 16), pane(session_id='two'), pane(cwd='/other')):
                self.snapshot, self.later = [pane()], [replacement]
                self.assertTrue(self.refused('agents_act', 'tell codex in /work: review the tests'))

    def test_wait_and_conditional_message_refuse_an_unreadable_session_even_in_preview(self):
        self.snapshot = [pane(activity='agent')]
        with patch.object(host, 'resolve_dir', return_value=Path('/work')):
            for text in ('wait for codex in /work to finish', 'wait for codex in /work to ask for approval',
                         'when codex in /work is done tell it to review ' + 'a' * 420):
                for job in ('agents_plan', 'agents_act', 'ask_plan', 'ask_act'):
                    with self.subTest(job=job, request=text[:40]):
                        self.assertIn('cannot read the state', self.refused(job, text))

    def test_wait_only_observes_and_a_conditional_message_waits_before_sending(self):
        effects = []
        prompt = 'review ' + 'a' * 420

        def run(argv, timeout=30):
            if argv[:2] == ['panes', 'wait']:
                self.assertEqual(argv[2], '7')
                effects.append(argv[argv.index('--for') + 1])
                return '{}'
            if argv[:2] == ['agent-control', 'send']:
                effects.append('send')
                self.assertEqual(argv[2:], ['7', '--expect-broker', BROKER, '--text', prompt, '--submit'])
            return self.run_fake(argv, timeout)

        with patch.object(host, '_run', side_effect=run), \
                patch.object(host, 'resolve_dir', return_value=Path('/work')):
            for request, expected in (('wait for codex in /work to finish', ['idle']),
                                      ('wait for codex in /work to ask for approval', ['waiting']),
                                      ('when codex in /work is done tell it to ' + prompt,
                                       ['idle', 'send', 'working'])):
                for job in ('agents', 'ask'):
                    with self.subTest(job=job, request=request[:40]):
                        effects.clear()
                        self.assertEqual(self.call(job + '_plan', request)['status'], 0)
                        self.assertEqual(effects, [])
                        self.assertEqual(self.call(job + '_act', request)['status'], 0)
                        self.assertEqual(effects, expected)

    def test_broker_ownership_failure_is_actionable_and_final(self):
        with patch.object(host, '_run', side_effect=host.AgentsError(
                'kilix agent-control: cannot verify caller broker ownership')) as run:
            for tool in ('agents_act', 'ask_plan'):
                reason = self.refused(tool, 'tell pane 7 broker ' + BROKER + ': go')
                self.assertIn('cannot verify caller broker ownership', reason)
                self.assertIn('Kilix pane outside tmux', reason)
                self.assertIn('agent-control list', reason)
            self.assertTrue(all(c.args[0] == ['agent-control', 'list'] for c in run.call_args_list))

    def test_unreadable_target_does_not_blame_the_message_body(self):
        for body in ('Do not merge it. Check status.', 'The boss said yes. It works.',
                     'Check the permissions. No further action.'):
            request = 'tell codex in pane 7 from pane 9: ' + body
            for tool in ('agents_act', 'ask_plan'):
                record = self.call(tool, request)
                self.assertEqual(record['status'], 1)
                self.assertIn('one exact pane target', record['note'])
                self.assertIn('tell codex in pane', record['hint'])
            reason = agents.interpret('tell unknown in /work: ' + body,
                                      [{'name': 'tell', 'arguments': {}}])[0].reason
            self.assertIn('complete target', reason)
            for suffix in (' "' + body + '"', ' to ' + body):
                reason = self.refused('agents_act', 'tell unknown in /work' + suffix)
                self.assertIn('complete target', reason)
        self.assertEqual(self.sent, [])

    def test_ask_diagnoses_a_multiline_agent_brief_before_classifying_its_words(self):
        brief = 'Open a new tab with Codex in /work with the prompt: ' + 'Review this file.\n' * 90
        with patch('router.model', side_effect=AssertionError('ranked the payload')), \
                patch.object(host, 'perform', side_effect=AssertionError('acted on invalid input')):
            for tool in ('ask_act', 'ask_plan', 'agents_act'):
                reason = self.refused(tool, brief)
                self.assertIn('launch prompt', reason)
                self.assertIn('1024 bytes', reason)
        for text in ('open codex in /work: small prompt', 'list files: \nopen codex',
                     'write to /work/note: one\ntwo', 'check the disk: codex\nactive'):
            self.assertFalse(agents.invalid_agent_payload(text))

    def test_missing_text_and_client_commands_explain_the_problem(self):
        for request in ('tell pane 7:', 'tell pane 7: "   "', 'tell pane 7: “ ”', "tell pane 7: ''",
                        'tell pane 7: \u2800',
                        'send a message to the Codex session in Kilix pane 7'):
            self.assertIn('text is missing', self.refused('ask_act', request))
        self.assertIn('client command', self.refused('agents_act', 'tell pane 7: /exit'))

    def test_agent_limits_are_in_bytes_and_do_not_change_the_engine_limit(self):
        from engine import check_prompt
        text = 'é' * 512
        with self.assertRaisesRegex(ValueError, '400'):
            check_prompt(text)
        for target in ('codex in /work', 'codex in pane 7'):
            with patch.object(host, 'resolve_dir', return_value=Path('/work')):
                request = f'tell {target}: ' + text
                self.assertEqual(self.call('agents_plan', request)['status'], 0)
                self.assertIn('1024 bytes', self.refused('agents_act', request + 'x'))
        for body in (text + 'x', 'Check the docs.\n' + 'x' * 1600):
            reason = self.refused('agents_act', 'open codex in /work: ' + body)
            self.assertIn('launch prompt', reason)
            self.assertIn('one line', reason)
            self.assertIn('1024 bytes', reason)
        self.assertIn('control', self.refused('agents_act', 'tell pane 7: go\nplease'))
        self.assertIn('2048', self.refused('agents_act', 'tell pane 7: ' + 'x' * 2048))

    def test_oversize_later_prompt_stops_the_whole_request_before_the_first_launch(self):
        request = 'start codex in /work and grok in /other: ' + 'é' * 513
        calls = agents.grammar_proposal(request)
        self.assertEqual(len(calls), 2)
        with patch.object(host, 'perform', side_effect=AssertionError('started a partial batch')):
            for tool in ('agents_plan', 'agents_act', 'ask_plan', 'ask_act'):
                with self.subTest(tool=tool):
                    reason = self.refused(tool, request)
                    self.assertIn('launch prompt', reason)
                    self.assertIn('1024 bytes', reason)
        self.assertIsNone(agents.exact_calls(request))
        for result in agents.interpret(request, calls):
            self.assertIsInstance(result, agents.Refusal)

    def test_extended_inputs_do_not_add_automatic_batches(self):
        prefix = 'start codex in /work and grok in /other: '
        requests = (prefix + 'a' * (401 - len(prefix)), prefix + 'é' * 200,
                    prefix + r'review a\b', 'tell codex in /work: ' + 'a' * 420 +
                    '; then tell codex in /other: review')
        with patch.object(host, 'perform', side_effect=AssertionError('started a batch')):
            for request in requests:
                self.assertEqual(len(agents.exact_calls(request)), 2)
                for job in ('agents', 'ask'):
                    for mode in ('plan', 'act'):
                        with self.subTest(job=job, mode=mode, size=len(request.encode())):
                            reason = self.refused(job + '_' + mode, request)
                            self.assertIn('separate request', reason)
                    result = self.server.call_tool('kilix_' + job + '_act',
                                                   {'request': request, 'confirm_risky': True})
                    self.assertTrue(result['isError'])

    def test_one_long_launch_preserves_the_exact_prompt_and_caller_broker(self):
        prompt = 'é' * 512
        launches = []

        def run(argv, timeout=30):
            if argv[:2] in (['agent-control', 'new-tab'], ['agent-control', 'split']):
                launches.append(argv)
                return json.dumps({'pane': {'pane_id': 8}})
            return self.run_fake(argv, timeout)

        with patch.object(host, '_run', side_effect=run), \
                patch.object(host, 'resolve_dir', return_value=Path('/work')):
            for header, verb, extra in (('open codex in /work', 'new-tab', []),
                                        ('open codex in /work split right', 'split', ['--direction', 'right']),
                                        ('resume codex session titled build in /work', 'new-tab',
                                         ['--resume', 'build'])):
                for job in ('agents', 'ask'):
                    with self.subTest(header=header, job=job):
                        launches.clear()
                        request = header + ': ' + prompt
                        plan = self.call(job + '_plan', request)
                        self.assertEqual(plan['status'], 0)
                        self.assertEqual(launches, [])
                        argv = plan['items'][0]['argv']
                        self.assertEqual(argv[:5], ['agent-control', verb, '1', '--expect-broker', 'a' * 16])
                        self.assertEqual(argv[-(len(extra) + 1):], extra + ['--prompt=' + prompt])
                        self.assertEqual(self.call(job + '_act', request)['status'], 0)
                        self.assertEqual(launches, [argv])


if __name__ == '__main__':
    unittest.main()
