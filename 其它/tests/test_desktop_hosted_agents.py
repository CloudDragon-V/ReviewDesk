"""Offline transport tests against recorded shapes from the official Agents beta reference."""

import io
import json
import unittest
import urllib.error
import urllib.request
from email.message import Message
from unittest.mock import patch

from reviewdesk.api import ApiError, _NoRedirect
from reviewdesk.hosted_agents import AGENT_MODELS, DEFAULT_MODEL, HostedAgents

KEY = 'offline-fixture-only'
BASE = 'https://api.openai.com/v1/agents/sessions'
SID = 'sess_fixture'
TURN = {'object': 'agent.session.turn', 'id': 'turn_1', 'session_id': SID,
        'subagent_id': None, 'status': 'completed'}
ANSWER = {'type': 'message', 'role': 'assistant', 'phase': 'final_answer', 'status': 'completed',
          'turn_id': 'turn_1', 'content': [{'type': 'output_text', 'text': '计算结果为 42。'}]}


class Reply(io.BytesIO):
    def __init__(self, body, status=200):
        super().__init__(body if isinstance(body, bytes) else json.dumps(body).encode())
        self.status = status


def session(status='idle', **values):
    return Reply({'object': 'agent.session', 'id': SID, 'status': status,
                  'agent': {'model': DEFAULT_MODEL}, **values})


def page(*rows, after=''):
    return Reply({'data': list(rows), 'object': 'list', 'has_more': bool(after), 'last_id': after or None})


class HostedTests(unittest.TestCase):
    def setUp(self):
        self.client = HostedAgents(KEY, timeout=15)
        self.open = self.enterContext(patch.object(urllib.request.OpenerDirector, 'open',
                                                  side_effect=AssertionError('network disabled')))

    def request(self, index, method, path):
        call = self.open.call_args_list[index]
        req = call.args[0]
        self.assertEqual(BASE + path, req.full_url)
        self.assertEqual(method, req.get_method())
        self.assertEqual('agents=v1', req.get_header('Openai-beta'))
        self.assertEqual('Bearer ' + KEY, req.get_header('Authorization'))
        self.assertEqual(15, call.kwargs['timeout'])
        self.assertNotIn(KEY, str(req.data))
        return json.loads(req.data) if req.data else None

    def test_create_one_async_turn_with_a_small_offline_hosted_sandbox(self):
        self.open.side_effect = [session('in_progress')]
        with patch('urllib.request.build_opener', wraps=urllib.request.build_opener) as opener:
            current = self.client.create(DEFAULT_MODEL, '请计算 6 × 7')
        self.assertIsInstance(opener.call_args.args[0], _NoRedirect)
        self.assertEqual(SID, current['session_id'])
        self.assertFalse(current['terminal'])
        self.assertFalse(current['usage']['actual'])
        self.assertEqual('未知', current['usage']['estimated_cost_cny'])
        self.assertEqual(1, self.open.call_count)
        data = self.request(0, 'POST', '')
        self.assertIs(data['stream'], False)
        self.assertEqual('请计算 6 × 7', data['input'])
        self.assertEqual(DEFAULT_MODEL, data['agent']['model'])
        self.assertEqual({'type': 'openai_hosted', 'network': {'access': 'disabled'}, 'container_size': 'small'},
                         data['environment'])
        self.assertIn('gpt-6.3-astra', AGENT_MODELS)

    def test_recovery_selects_only_completed_root_answer_and_one_cumulative_receipt(self):
        usage = {'input_tokens': 400, 'output_tokens': 27, 'total_tokens': 427,
                 'input_tokens_details': {'cached_tokens': 30}}
        self.open.side_effect = [
            session(usage=usage, created_at=1_735_689_600),
            page({**TURN, 'id': 'turn_sub', 'subagent_id': 'sub_1'}, after='turn_sub'),
            page({**TURN, 'usage': {'input_tokens': 999, 'output_tokens': 222}}),
            page({**ANSWER, 'role': 'user'}, {**ANSWER, 'phase': 'commentary'}, after='msg_1'),
            page({'type': 'reasoning'}, {**ANSWER, 'content': [
                {'type': 'output_text', 'text': '成功。' + KEY[:5]}, {'type': 'output_text', 'text': KEY[5:]}]}),
        ]
        result = self.client.retrieve(SID)
        self.assertTrue(result['terminal'])
        self.assertEqual('completed', result['turn_status'])
        self.assertEqual('成功。[REDACTED]', result['output_text'])
        self.assertNotIn(KEY, str(result))
        self.assertTrue(result['usage']['actual'])
        self.assertEqual(400, result['usage']['prompt_tokens'])
        self.assertEqual(27, result['usage']['completion_tokens'])
        self.assertEqual(30, result['usage']['cache_hit_tokens'])
        self.assertTrue(result['usage']['recorded_at'].startswith('2025-01-01'))
        self.request(0, 'GET', '/' + SID)
        self.request(2, 'GET', f'/{SID}/turns?order=desc&limit=100&after=turn_sub')
        self.request(4, 'GET', f'/{SID}/turns/turn_1/items?order=desc&limit=100&after=msg_1')

    def test_idle_missing_failed_cancelled_and_requires_action_never_imply_success(self):
        self.open.side_effect = [session(), page(), session(), page({**TURN, 'status': 'failed'}),
                                 session(), page({**TURN, 'status': 'cancelled'}),
                                 session('requires_action', required_actions=[{'arguments': 'do not execute'}]),
                                 session('budget_reached'), session('failed')]
        self.assertFalse(self.client.retrieve(SID)['terminal'])
        for state in ('failed', 'cancelled', 'requires_action', 'budget_reached', 'failed'):
            result = self.client.retrieve(SID)
            self.assertTrue(result['terminal'])
            self.assertEqual(state, result['turn_status'] or result['status'])
            self.assertEqual('', result['output_text'])
            self.assertNotIn('do not execute', str(result))
        self.assertTrue(all(c.args[0].get_method() == 'GET' for c in self.open.call_args_list))

    def test_cancel_only_acknowledges_submission_delete_needs_positive_confirmation(self):
        self.open.side_effect = [Reply(b'', 202), Reply({'id': SID, 'object': 'agent.session.deleted', 'deleted': True}),
                                 Reply({'id': SID, 'object': 'agent.session.deleted', 'deleted': False})]
        state = self.client.cancel(SID)
        self.assertFalse(state['terminal'])
        self.assertEqual('cancelling', state['status'])
        self.assertEqual({'events': [{'type': 'agent.session.input.cancel'}]},
                         self.request(0, 'POST', f'/{SID}/events'))
        self.assertEqual('deleted', self.client.delete(SID)['status'])
        self.request(1, 'DELETE', '/' + SID)
        with self.assertRaises(ApiError):
            self.client.delete(SID)

    def test_reject_bad_input_before_network(self):
        for identifier in ('', '../other', 'sess_a?url=evil', 'sess_a/turns', KEY, 'https://example.org/'):
            for method in (self.client.retrieve, self.client.cancel, self.client.delete):
                with self.assertRaises(ValueError):
                    method(identifier)
        for prompt in ('', ' ', 'x' * 32001, 'hello' + KEY, 'password = "sample"'):
            with self.assertRaises(ValueError):
                self.client.create(DEFAULT_MODEL, prompt)
        with self.assertRaises(ValueError):
            self.client.create('not-a-model', 'hello')
        with self.assertRaises(ApiError):
            HostedAgents('bad\nkey')
        with self.assertRaises(ValueError):
            HostedAgents(KEY, timeout=float('nan'))
        self.open.assert_not_called()

    def test_rejects_invalid_or_mismatched_responses_without_leaking_body_or_retrying(self):
        self.open.side_effect = [Reply(b' ' * 2_000_001), Reply(b'not json ' + KEY.encode()),
                                 session(id='sess_other'), session(status='unexpected'),
                                 urllib.error.HTTPError(BASE, 403, 'error', Message(), Reply({'error': {'message': KEY}})),
                                 TimeoutError(KEY)]
        for i in range(6):
            with self.assertRaises(ApiError) as caught:
                self.client.retrieve(SID)
            self.assertNotIn(KEY, str(caught.exception))
            self.assertEqual(i + 1, self.open.call_count)
        self.assertEqual('timeout', caught.exception.kind)

    def test_nonterminal_turn_or_missing_receipt_does_not_publish_zero_charge(self):
        self.open.side_effect = [session(usage={'input_tokens': 8, 'output_tokens': 22, 'total_tokens': 20}),
                                 page({**TURN, 'status': 'queued'})]
        state = self.client.retrieve(SID)
        self.assertFalse(state['terminal'])
        self.assertFalse(state['usage']['actual'])
        self.assertEqual('未知', state['usage']['estimated_cost_cny'])
