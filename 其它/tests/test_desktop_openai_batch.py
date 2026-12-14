"""Offline OpenAI Batch HTTP protocol tests. No configured accounts or network access."""

import io
import json
import unittest
import urllib.error
import urllib.request
from decimal import Decimal
from email.message import Message
from unittest.mock import patch

from reviewdesk import openai_batch as batch
from reviewdesk.api import ApiError, _NoRedirect

KEY = 'synthetic-batch-credential'
MODEL = 'gpt-6.3-astra'


def _info(state='completed', total=3, **extra):
    return {'id': 'batch_123', 'object': 'batch', 'status': state, 'endpoint': '/v1/responses',
            'metadata': {'model': MODEL, 'count': str(total)}, 'input_file_id': 'file-input', **extra}


def _result(index, value, **overrides):
    body = {'status': 'completed', 'usage': {'input_tokens': 100, 'output_tokens': 50, 'total_tokens': 150},
            'output': [{'type': 'message', 'content': [{'type': 'output_text', 'text': value}]}], **overrides}
    return {'custom_id': f'request-{index}', 'response': {'status_code': 200, 'body': body}, 'error': None}


def _lines(*items):
    return b''.join(json.dumps(row, ensure_ascii=False).encode() + b'\n' for row in items)


class BatchTests(unittest.TestCase):
    def setUp(self):
        self.requests = []
        self.replies = []
        self.enterContext(patch.object(urllib.request.OpenerDirector, 'open', autospec=True, side_effect=self.respond))

    def respond(self, opener, request, *, timeout):
        self.assertTrue(any(isinstance(h, _NoRedirect) for h in opener.handlers))
        self.assertTrue(request.full_url.startswith('https://api.openai.com/v1/'))
        self.assertEqual('Bearer ' + KEY, request.get_header('Authorization'))
        self.assertNotIn('Authorization', request.headers)
        self.assertTrue(0 < timeout <= 120)
        self.assertNotIn(KEY, request.full_url)
        self.assertNotIn(KEY.encode(), request.data or b'')
        self.requests.append(request)
        response = self.replies.pop(0)
        if isinstance(response, Exception):
            raise response
        return io.BytesIO(response if isinstance(response, bytes) else json.dumps(response).encode())

    def test_local_estimate_and_exact_multipart_upload(self):
        prompts = ['单条\n有换行', '第二条']
        estimate = batch.preview(MODEL, prompts, 123)
        self.assertFalse(self.requests)
        self.assertEqual(len(''.join(prompts).encode()), estimate['estimated_input_tokens'])
        expected = (estimate['estimated_input_tokens'] * 10 + 2 * 123 * 40) / Decimal(2_000_000)
        self.assertEqual(expected, Decimal(estimate['estimated_cost_usd']))
        self.replies = [{'id': 'file-input'}, _info('validating', total=2, request_counts={'total': 0})]
        info = batch.submit(KEY, MODEL, prompts, 123)
        self.assertEqual(2, info['total'])
        upload, create = self.requests
        self.assertEqual('POST', upload.get_method())
        self.assertTrue(upload.full_url.endswith('/files'))
        boundary = upload.get_header('Content-type').split('boundary=')[1].encode()
        self.assertTrue(upload.data.endswith(b'--' + boundary + b'--\r\n'))
        self.assertIn(b'name="purpose"\r\n\r\nbatch', upload.data)
        self.assertIn(b'name="expires_after[seconds]"\r\n\r\n604800', upload.data)
        content = upload.data.split(b'Content-Type: application/jsonl\r\n\r\n')[1].split(b'\r\n--')[0]
        self.assertEqual(len(content), estimate['input_bytes'])
        rows = [json.loads(s) for s in content.splitlines()]
        self.assertEqual(prompts, [row['body']['input'] for row in rows])
        for number, row in enumerate(rows, 1):
            self.assertEqual(('POST', '/v1/responses', f'request-{number}'),
                             (row['method'], row['url'], row['custom_id']))
            self.assertEqual(MODEL, row['body']['model'])
            self.assertEqual('low', row['body']['reasoning']['effort'])
            self.assertFalse(row['body']['store'] or row['body']['stream'])
            self.assertEqual(123, row['body']['max_output_tokens'])
        self.assertTrue(create.full_url.endswith('/batches'))
        creation = json.loads(create.data)
        self.assertEqual('24h', creation['completion_window'])
        self.assertEqual('/v1/responses', creation['endpoint'])
        self.assertEqual('file-input', creation['input_file_id'])
        self.assertEqual(MODEL, creation['metadata']['model'])
        self.assertEqual('2', creation['metadata']['count'])
        self.assertEqual({'anchor': 'created_at', 'seconds': 604800}, creation['output_expires_after'])

    def test_unsafe_inputs_are_rejected_before_transport(self):
        cases: list[tuple[str, list[str], int]] = [
            ('deepseek-flash', ['x'], 1024), (MODEL, [' '], 1024),
            (MODEL, ['x'], True), (MODEL, ['x'], 8193), (MODEL, [], 2048),
            (MODEL, [KEY], 2048), (MODEL, ['api_key="test"'], 1024),
            (MODEL, ['a'] * 501, 1024), (MODEL, ['x' * 16001], 1024),
        ]
        for model, prompts, budget in cases:
            with self.subTest(model=model, budget=budget), self.assertRaises((ValueError, ApiError)):
                batch.submit(KEY, model, prompts, budget)
        for identifier in ('batch_123/../files', 'https://example.org', 'file-123', 'batch_123?a=1'):
            with self.assertRaises(ApiError):
                batch.cancel(KEY, identifier)
        self.assertFalse(self.requests)

    def test_out_of_order_success_error_expiration_and_discounted_usage(self):
        self.replies = [_info('expired', total=4, output_file_id='file-output', error_file_id='file-errors',
                              request_counts={'completed': 1, 'failed': 2, 'total': 4}),
                        _lines(_result(3, 'result ' + KEY), _result(1, 'partial', status='incomplete')),
                        _lines({'custom_id': 'request-2', 'response': None,
                                'error': {'code': 'batch_expired', 'message': KEY}})]
        rows = batch.results(KEY, 'batch_123')
        self.assertEqual([f'request-{i}' for i in range(1, 5)], [row['custom_id'] for row in rows])
        self.assertEqual([False, False, True, False], [r['ok'] for r in rows])
        self.assertEqual([True, False, True, False], [r['usage']['actual'] for r in rows])
        self.assertEqual(Decimal('0.0014'), Decimal(rows[0]['usage']['estimated_cost_usd']))
        self.assertEqual(Decimal('0.01008'), Decimal(rows[2]['usage']['estimated_cost_cny']))
        self.assertIsNone(rows[1]['usage']['estimated_cost_cny'])
        self.assertNotIn(KEY, str(rows))
        self.assertNotIn('partial', str(rows))
        self.assertTrue(self.requests[0].full_url.endswith('/batches/batch_123'))
        self.assertTrue(self.requests[1].full_url.endswith('/files/file-output/content'))
        self.assertTrue(self.requests[2].full_url.endswith('/files/file-errors/content'))

    def test_cancel_requested_then_partial_results_and_no_fabricated_usage(self):
        self.replies = [_info('cancelling'), _info('in_progress'),
                        _info('cancelled', output_file_id='file-output'), _lines(_result(2, 'ok', usage=None))]
        self.assertEqual('cancelling', batch.cancel(KEY, 'batch_123')['status'])
        self.assertEqual('POST', self.requests[0].get_method())
        self.assertTrue(self.requests[0].full_url.endswith('/batches/batch_123/cancel'))
        with self.assertRaisesRegex(ValueError, '尚未'):
            batch.results(KEY, 'batch_123')
        rows = batch.results(KEY, 'batch_123')
        self.assertEqual([False, True, False], [r['ok'] for r in rows])
        self.assertEqual('ok', rows[1]['text'])
        self.assertFalse(any(r['usage']['actual'] for r in rows))

    def test_refusal_failed_http_and_invalid_output_do_not_look_successful(self):
        refused = [{'type': 'message', 'content': [{'type': 'refusal', 'refusal': KEY}]}]
        self.replies = [_info(output_file_id='file-output'),
                        _lines(_result(1, '', output=refused), _result(2, '', output=[]),
                               {'custom_id': 'request-3', 'response': {'status_code': 429, 'body': {'error': KEY}}})]
        rows = batch.results(KEY, 'batch_123')
        self.assertTrue(all(row['error'] and not row['ok'] and not row['text'] for row in rows))
        self.assertNotIn(KEY, str(rows))

    def test_malformed_untrusted_ids_duplicate_rows_and_oversized_results(self):
        for info in (_info(id='batch_other'), _info(status='unknown'), _info(output_file_id='file_a/1'),
                     _info(request_counts={'completed': 100, 'total': 2})):
            self.replies = [info]
            with self.assertRaises(ApiError):
                batch.status(KEY, 'batch_123')
        for raw in (b'bad', b'[]', _lines(_result(4, 'extra')), _lines(_result(1, 'a'), _result(1, 'a'))):
            self.replies = [_info(output_file_id='file-output'), raw]
            with self.assertRaises(ApiError):
                batch.results(KEY, 'batch_123')
        self.replies = [_info(output_file_id='file-output'), b'a' * 101]
        with patch.object(batch, 'MAX_RESULT_BYTES', 100), self.assertRaises(ApiError):
            batch.results(KEY, 'batch_123')

    def test_clear_rejection_cleans_only_new_upload_without_echoing_provider_text(self):
        error = urllib.error.HTTPError('mock', 400, KEY, Message(), io.BytesIO(_lines({'error': {'message': KEY}})))
        self.replies = [{'id': 'file-new'}, error, {'id': 'file-new', 'deleted': True}]
        with self.assertRaisesRegex(ApiError, '已删除') as failure:
            batch.submit(KEY, MODEL, ['review'])
        self.assertNotIn(KEY, str(failure.exception))
        self.assertEqual('DELETE', self.requests[-1].get_method())
        self.assertTrue(self.requests[-1].full_url.endswith('/files/file-new'))

    def test_ambiguous_paid_submission_is_never_retried_or_deleted(self):
        self.replies = [{'id': 'file-new'}, TimeoutError(KEY)]
        with self.assertRaisesRegex(ApiError, '不确定') as failure:
            batch.submit(KEY, MODEL, ['review'])
        self.assertNotIn(KEY, str(failure.exception))
        self.assertEqual(['POST', 'POST'], [r.get_method() for r in self.requests])
