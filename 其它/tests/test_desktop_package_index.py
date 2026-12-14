"""Synthetic offline tests for the desktop's PyPI metadata browser."""

import gzip
import json
import os
import tempfile
import unittest
from concurrent.futures import Future, ThreadPoolExecutor
from pathlib import Path
from threading import Event
from unittest.mock import patch

from reviewdesk import package_index as index


def _html(*names):
    links = ''.join(f'<a href="/simple/{name}/">{name}</a>\n' for name in names)
    return f'<!DOCTYPE html><html><body>\n{links}</body></html>'.encode()


class _Response:
    def __init__(self, data, *, status=200, encoding='gzip', length=None):
        self.bytes = gzip.compress(data) if encoding == 'gzip' else data
        self.status, self.encoding = status, encoding
        self.length = len(self.bytes) if length is None else length
        self.offset = 0

    def getheader(self, key, default=None):
        return self.encoding if key == 'Content-Encoding' else default

    def read1(self, size):
        start = self.offset
        self.offset += min(size, 13)
        return self.bytes[start:self.offset]

    def __enter__(self):
        return self

    def __exit__(self, *_):
        pass


class PackageIndexTests(unittest.TestCase):
    def setUp(self):
        self.directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.https = self.enterContext(patch.object(index.http.client, 'HTTPSConnection'))
        self.connection = self.https.return_value
        self.cache = self.directory / index._FILE
        index._details.cache_clear()
        self.addCleanup(index._details.cache_clear)
        self.addCleanup(index._read.cache_clear)

    def respond(self, data, **kwargs):
        reply = _Response(data, **kwargs)
        self.connection.getresponse.return_value = reply
        return reply

    def test_local_search_never_fetches_even_on_empty_directory(self):
        self.assertIn('requests', index.search_packages(self.directory, ''))
        self.assertEqual('pandas', index.search_packages(self.directory, 'PanD')[0])
        self.assertIn('scikit-learn', index.search_packages(self.directory, 'kit_l'))
        self.assertEqual([], index.search_packages(self.directory, '--not a name'))
        self.https.assert_not_called()

    def test_persistent_streamed_normalized_search_and_daily_refresh(self):
        names = ['desk-helper-extra', 'other-desk-helper', 'desk-helper', 'desk-helper',
                 '../bad', 'bad option', *[f'item-{i}' for i in range(80)], 'item']
        self.respond(_html(*names))
        self.assertTrue(index.update_index(self.directory))
        index._read.cache_clear()
        self.assertEqual(['desk-helper', 'desk-helper-extra', 'other-desk-helper'],
                         index.search_packages(self.directory, 'Desk.__Helper'))
        self.assertEqual([], index.search_packages(self.directory, 'bad'))
        self.assertEqual(50, len(index.search_packages(self.directory, 'item-')))
        self.assertEqual('item', index.search_packages(self.directory, 'item')[0])
        self.assertFalse(index.update_index(self.directory))
        self.connection.request.assert_called_once()
        self.assertEqual(('GET', '/simple/'), self.connection.request.call_args.args)
        os.utime(self.cache, (1, 1))
        self.respond(_html(*names), encoding='identity')
        self.assertFalse(index.update_index(self.directory))
        self.assertEqual([self.cache], list(self.directory.iterdir()))

    def test_reopened_browser_shares_refresh_and_sees_new_names(self):
        started, joined = Event(), Event()

        class SharedResult(Future):
            def result(self, timeout=None):
                joined.set()
                return super().result(timeout=5)

        def download():
            started.set()
            self.assertTrue(joined.wait(timeout=5))
            return _Response(_html('desk-shared'))

        self.connection.getresponse.side_effect = download
        with patch.object(index, 'Future', SharedResult), ThreadPoolExecutor(1) as pool:
            first = pool.submit(index.update_index, self.directory)
            self.assertTrue(started.wait(timeout=5))
            self.assertEqual([], index.search_packages(self.directory, 'desk-shared'))
            self.assertTrue(index.update_index(self.directory))
            self.assertTrue(first.result(timeout=5))
        self.assertEqual(['desk-shared'], index.search_packages(self.directory, 'desk-shared'))
        self.connection.request.assert_called_once()

    def test_atomic_write_failure_and_download_deadline_keep_existing_index(self):
        self.respond(_html('original'))
        index.update_index(self.directory)
        os.utime(self.cache, (1, 1))
        self.respond(_html('replacement'))
        with (
            patch.object(index.os, 'replace', side_effect=PermissionError),
            self.assertRaisesRegex(ValueError, '权限'),
        ):
            index.update_index(self.directory)
        self.assertEqual([self.cache], list(self.directory.iterdir()))
        self.assertEqual(['original'], index.search_packages(self.directory, 'original'))
        self.respond(_html('replacement'))
        with (
            patch.object(index.time, 'monotonic', side_effect=[0, 0, 9999]),
            self.assertRaisesRegex(ValueError, '超时'),
        ):
            index.update_index(self.directory)
        self.assertEqual(['original'], index.search_packages(self.directory, 'original'))

    def test_offline_timeout_redirect_truncation_and_bad_index_keep_old_data(self):
        self.respond(_html('desktop-fixture'))
        index.update_index(self.directory)
        os.utime(self.cache, (1, 1))
        original = self.cache.read_bytes()
        self.connection.getresponse.side_effect = TimeoutError('offline')
        with self.assertRaises(ValueError):
            index.update_index(self.directory)
        self.connection.getresponse.side_effect = None
        for payload, options in ((b'invalid', {}), (_html('wrong'), {'status': 302}),
                                 (_html('x'), {'length': 2_000_000_000}),
                                 (_html('demo'), {'encoding': 'unknown'})):
            self.respond(payload, **options)
            with self.assertRaises(ValueError):
                index.update_index(self.directory)
        reply = self.respond(_html('replacement'))
        reply.bytes = reply.bytes[:-2]
        reply.length = None
        with self.assertRaises(ValueError):
            index.update_index(self.directory)
        self.assertEqual(original, self.cache.read_bytes())
        self.assertEqual(['desktop-fixture'], index.search_packages(self.directory, 'top-fixt'))
        self.assertTrue(all(c.args[0] == 'pypi.org' for c in self.https.call_args_list))

    def test_only_normalized_official_project_request_and_capped_plain_text(self):
        info = {'name': 'Desk__Helper', 'version': '1.2.3', 'summary': '第一行\n摘要\u202e' + 'x' * 900}
        self.respond(json.dumps({'info': info}).encode())
        result = index.package_details('desk.HELPER')
        self.assertEqual('desk-helper', result['name'])
        self.assertEqual('1.2.3', result['version'])
        self.assertEqual(500, len(result['summary']))
        self.assertTrue(result['summary'].startswith('第一行 摘要x'))
        result['summary'] = 'edited'
        self.assertNotEqual('edited', index.package_details('desk-helper')['summary'])
        self.https.assert_called_once()
        self.assertEqual('pypi.org', self.https.call_args.args[0])
        call = self.connection.request.call_args
        self.assertEqual(('GET', '/pypi/desk-helper/json'), call.args)
        self.assertEqual({'Accept', 'Accept-Encoding', 'User-Agent'}, set(call.kwargs['headers']))

    def test_reject_untrusted_names_metadata_redirects_and_oversized_content(self):
        for name in ('', '../bad', 'x?query', 'requests==2', 'x@https://example.org',
                     'pkg\n', 'a b', 'sk-' + 'x' * 42, 'github.pat_' + 'x' * 40, 'a' * 181):
            with self.assertRaises(ValueError):
                index.package_details(name)
        self.https.assert_not_called()
        for payload, status in ((b'{}', 404), (b'{}', 301), (b'{}', 200),
                                (b'{"info":{"name":"foreign","version":"1"}}', 200),
                                (b'{"info":{"name":"desk","version":"-r command"}}', 200)):
            self.respond(payload, status=status)
            with self.assertRaises(ValueError):
                index.package_details('desk')
        self.respond(b'x' * 2048)
        with self.assertRaises(ValueError):
            list(index._body('/simple/', 'text/html', 4096, 128, 5))
        self.assertTrue(all(c.args[0] == 'pypi.org' for c in self.https.call_args_list))
