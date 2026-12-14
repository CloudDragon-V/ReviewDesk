"""Run exactly GEN001–GEN100 and export reproducible per-case evidence."""
from __future__ import annotations

import argparse
import contextlib
from datetime import datetime
import hashlib
import inspect
import json
from pathlib import Path
import platform
import re
import sys
import time
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
TESTS = ROOT / '其它' / 'tests'
sys.path.insert(0, str(ROOT / '后端功能'))


def cases_in(suite):
    for item in suite:
        if isinstance(item, unittest.TestSuite):
            yield from cases_in(item)
        else:
            yield item


class EvidenceResult(unittest.TextTestResult):
    """Retain successes as well as failures, without converting failures to skips."""
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.records = []

    def startTest(self, test):
        method = getattr(test, test._testMethodName)
        source = Path(inspect.getsourcefile(method)).resolve()
        self.current = {
            'id': re.search(r'GEN\d{3}', test._testMethodName).group(),
            'test': test.id(), 'description': inspect.getdoc(method) or '',
            'source': source.relative_to(ROOT).as_posix(),
            'line': inspect.getsourcelines(method)[1], 'status': 'running',
            'started': time.perf_counter(),
        }
        super().startTest(test)

    def addSuccess(self, test):
        self.current['status'] = 'passed'
        super().addSuccess(test)

    def addFailure(self, test, err):
        self.current.update(status='failed', detail=self._exc_info_to_string(err, test))
        super().addFailure(test, err)

    def addError(self, test, err):
        self.current.update(status='error', detail=self._exc_info_to_string(err, test))
        super().addError(test, err)

    def addSkip(self, test, reason):
        self.current.update(status='skipped', detail=reason)
        super().addSkip(test, reason)

    def addExpectedFailure(self, test, err):
        self.current.update(status='expected_failure', detail=self._exc_info_to_string(err, test))
        super().addExpectedFailure(test, err)

    def addUnexpectedSuccess(self, test):
        self.current['status'] = 'unexpected_success'
        super().addUnexpectedSuccess(test)

    def stopTest(self, test):
        self.current['seconds'] = round(time.perf_counter() - self.current.pop('started'), 6)
        guard = getattr(test, 'network', None)
        self.current['inner_transport_guard_attempts'] = guard.call_count if guard is not None else 0
        self.records.append(self.current)
        super().stopTest(test)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, help='New evidence directory; existing results are not overwritten')
    args = parser.parse_args()
    now = datetime.now().astimezone()
    output = args.output or ROOT / '其它' / '测试报告' / '生成边界100例' / now.strftime('%Y%m%d_%H%M%S')
    output = output.resolve()
    output.mkdir(parents=True, exist_ok=False)
    loader = unittest.TestLoader()
    suite = loader.discover(str(TESTS), pattern='test_generation_boundary_*.py')
    discovered = list(cases_in(suite))
    identifiers = [re.search(r'GEN\d{3}', case.id()).group() if re.search(r'GEN\d{3}', case.id()) else case.id() for case in discovered]
    expected = [f'GEN{i:03}' for i in range(1, 101)]
    if loader.errors or sorted(identifiers) != expected:
        (output / 'discovery-errors.txt').write_text('\n'.join(loader.errors) + '\n' + repr(identifiers), encoding='utf-8')
        raise SystemExit('Discovery must contain exactly GEN001–GEN100, each once. See discovery-errors.txt')
    sources = sorted(TESTS.glob('test_generation_boundary_*.py'))
    product_sources = [ROOT / '后端功能' / 'reviewdesk' / name for name in (
        'intent_precompile.py', 'generation_workflow.py', 'web_api.py', 'workbench.py',
        'editor_workflow.py', 'analysis.py', 'providers.py', 'storage.py')]
    fingerprints = {path.relative_to(ROOT).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
                    for path in [*sources, *product_sources, Path(__file__)] if path.exists()}
    started = time.perf_counter()
    with (output / '运行日志.txt').open('w', encoding='utf-8') as log:
        # Network completion is only injected by dedicated tests. Actual internet
        # requests and OS credential reads are forbidden for the whole suite.
        with contextlib.redirect_stdout(log), contextlib.redirect_stderr(log), \
             patch('reviewdesk.storage.CredentialStore.get_key', return_value=''), \
             patch('urllib.request.OpenerDirector.open', side_effect=AssertionError('Offline boundary suite: network forbidden')) as network:
            result = unittest.TextTestRunner(stream=log, verbosity=2, resultclass=EvidenceResult).run(suite)
        outer_network_calls = network.call_count
    records = sorted(result.records, key=lambda r: r['id'])
    inner_network_calls = sum(r['inner_transport_guard_attempts'] for r in records)
    network_calls = outer_network_calls + inner_network_calls
    counts = {status: sum(r['status'] == status for r in records) for status in (
        'passed', 'failed', 'error', 'skipped', 'expected_failure', 'unexpected_success')}
    summary = {
        'created_at': now.isoformat(), 'python': sys.version, 'platform': platform.platform(),
        'suite_count': len(discovered), 'executed': result.testsRun, **counts,
        'seconds': round(time.perf_counter() - started, 3), 'external_network_attempts': network_calls,
        'transport_guard_counts': {'outer': outer_network_calls, 'per_test': inner_network_calls},
        'real_model_api_calls': 0, 'source_sha256': fingerprints, 'cases': records,
        'scope': 'Offline production-code tests with synthetic model replies and temporary stores; not live-model quality or packaged GUI acceptance.',
    }
    (output / 'results.json').write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding='utf-8')
    status_zh = {'passed': '通过', 'failed': '失败', 'error': '错误', 'skipped': '跳过', 'expected_failure': '预期失败', 'unexpected_success': '意外成功'}
    lines = ['生成边界100例：用例清单与实际结果', f'执行时间：{now.isoformat()}',
             f'执行 {result.testsRun} 项；通过 {counts["passed"]}；失败 {counts["failed"]}；错误 {counts["error"]}；跳过 {counts["skipped"]}。',
             '场景与操作由每项描述列出，精确输入和断言见对应测试方法。',
             '分组：GEN001–025需求与上下文；026–060模型方案校验；061–085生成/应用工作流；086–100 HTTP边界。',
             '所有项目均为临时测试数据；模型回复为合成输入，无真实模型请求。', '']
    for record in records:
        lines += [f'{record["id"]} [{status_zh.get(record["status"], record["status"])}] {record["description"]}',
                  f'  位置：{record["source"]}:{record["line"]}；耗时 {record["seconds"]:.3f} 秒']
        if 'detail' in record:
            lines.append(record['detail'])
    (output / '用例清单与结果.txt').write_text('\n'.join(lines), encoding='utf-8')
    print(json.dumps({key: summary[key] for key in ('executed', *counts, 'seconds', 'external_network_attempts')}, ensure_ascii=False))
    print(f'报告目录：{output}')
    return 0 if result.wasSuccessful() and counts['passed'] == 100 and not network_calls else 1


if __name__ == '__main__':
    if hasattr(sys.stdout, 'reconfigure'):
        sys.stdout.reconfigure(encoding='utf-8')
        sys.stderr.reconfigure(encoding='utf-8')
    raise SystemExit(main())
