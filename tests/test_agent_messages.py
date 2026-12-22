"""Agent messages through both MCP entry points. Only a fake broker can run."""
import json
import unittest
from unittest.mock import patch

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
        self.server = mcp_server.Server(lambda *a: self.fail('loaded a model'))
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


if __name__ == '__main__':
    unittest.main()
