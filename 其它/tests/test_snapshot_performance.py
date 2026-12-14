"""Offline regression tests for bounded reuse within a single operation or revision."""

import ast
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from reviewdesk import (
    analysis,
    execution_workflow,
    generation_metrics,
    generation_workflow,
    knowledge,
)
from reviewdesk import intent_precompile as intent
from reviewdesk.editor_workflow import _editor_program
from reviewdesk.models import SourceFile
from reviewdesk.workbench import Workbench


class AnalysisReuseTests(unittest.TestCase):
    def test_marker_hints_reuse_only_unchanged_paths_and_preserve_global_limits(self):
        original = {'a.py': '## first ##\n' * 16, 'b.py': '## second ##\n' * 16}
        with patch.object(intent.tokenize, 'generate_tokens', wraps=intent.tokenize.generate_tokens) as tokens:
            blocks = intent.scan_requirements(original)
            self.assertEqual(2, tokens.call_count)
            current = {'b.py': original['b.py'], 'a.py': '## replacement ##\n'}
            entries = intent.scan_requirements(current, previous=(original, blocks))
            self.assertEqual(3, tokens.call_count)
        self.assertEqual(intent.scan_requirements(current), entries)
        self.assertIsNot(entries[0], blocks[16])
        with self.assertRaisesRegex(ValueError, '32'):
            intent.scan_requirements({'new.py': '## extra ##\n', **original}, previous=(original, blocks))
        with self.assertRaisesRegex(ValueError, '闭合'):
            intent.scan_requirements({'a.py': '##\n'}, previous=(original, blocks))

    def test_comparison_splits_only_twice_per_file(self):
        before = {'methods.py': ''.join(f'def value_{i}():\n    return {i}\n' for i in range(150))}
        after = {'methods.py': before['methods.py'].replace('return 50\n', 'return 0\n')}
        with patch.object(intent, '_lines', wraps=intent._lines) as lines:
            changes = intent.compare_programs(before, after)['symbol_changes']
        self.assertEqual(2, lines.call_count)
        self.assertEqual(['methods.value_50'], [change['name'] for change in changes])

    def test_valid_trees_are_shared_and_syntax_failures_still_reported(self):
        files = [SourceFile('sample.py', 'def bad(items=[]):\n    return items\nbad()\n')]
        with patch.object(ast, 'parse', wraps=ast.parse) as parse, patch.object(analysis, '_build_graph') as graph:
            program = _editor_program(files, 'python', [])
            self.assertEqual(1, parse.call_count)
            graph.assert_not_called()
        self.assertTrue(program['calls'])
        self.assertTrue(program['findings'])
        self.assertTrue(analysis.analyze_sources(files).edges)
        broken = _editor_program([SourceFile('broken.py', 'return 1\n')], 'python', [])
        self.assertEqual('PY001', broken['findings'][0]['rule_id'])
        self.assertIn('parse_error', broken['files'][0])


class SnapshotReuseTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.work = Workbench(self.root / 'data')
        self.addCleanup(self.work.close)
        self.enterContext(patch('reviewdesk.storage.CredentialStore.get_key', return_value=''))

    def finish(self, job):
        state = self.work.wait_for_job(job)
        self.assertEqual('succeeded', state['status'], state.get('error'))
        return state['result']

    def test_f5_reads_each_file_once_per_pass_and_rechecks_before_launch(self):
        folder = self.root / 'project'
        folder.mkdir()
        entry = folder / 'main.py'
        entry.write_bytes(b'print(1)\n')
        revision = self.finish(self.work.import_folder('sample', str(folder)))['revision_id']
        runner = self.work.execution()
        store = self.work.knowledge
        with (patch.object(analysis, 'open_source_fd', wraps=analysis.open_source_fd) as reads,
              patch('reviewdesk.editor_workflow._read_local', side_effect=AssertionError('duplicate read')),
              patch.object(store, 'get_revision', wraps=store.get_revision) as revisions,
              patch.object(execution_workflow, '_check_compile', wraps=execution_workflow._check_compile) as checks,
              patch.object(execution_workflow, 'spawn_owned', side_effect=OSError('test stop')) as spawn):
            self.assertTrue(runner.compile(revision)['ok'])
            with self.assertRaisesRegex(ValueError, '无法启动'):
                runner.start(revision, 'main.py', desktop=True)
            self.assertEqual(3, reads.call_count)
            self.assertEqual(1, checks.call_count)
            self.assertTrue(all(call.kwargs['include_program'] is False for call in revisions.call_args_list))
            self.assertTrue(runner.compile(revision)['ok'])

            def change_after_freeze(_):
                entry.write_bytes(b'\xef\xbb\xbfprint(1)\n')
                return 'python', False

            with patch.object(runner, '_interpreter', side_effect=change_after_freeze), self.assertRaisesRegex(
                ValueError, '已变化'
            ):
                runner.start(revision, 'main.py', desktop=True)
            spawn.assert_called_once()

    def test_consecutive_saves_reuse_only_the_matching_committed_index(self):
        files = [{'path': 'a.py', 'content': 'one = 1\n'}, {'path': 'b.py', 'content': 'two = 2\n'}]
        first = self.finish(self.work.import_files('sample', files, new_project=True))
        original = first['revision_id']
        store = self.work.knowledge
        self.assertEqual(first['project_id'], store.revision_identity(original)['project_id'])
        self.assertNotIn('program', store.get_revision(original, include_program=False))
        opened = self.work.open_editor(original, 'a.py')
        with patch.object(knowledge, 'term_counts', wraps=knowledge.term_counts) as tokens:
            latest = self.finish(self.work.save_editor({**opened, 'content': 'three = 3\n'}))['revision_id']
            self.assertEqual(1, tokens.call_count)
            self.finish(self.work.import_files('other', files, new_project=True))
            self.assertEqual(3, tokens.call_count)
        self.assertEqual(2, len(store.list_revisions(first['project_id'])))
        self.assertEqual('a.py', store.search(latest, 'three')[0]['path'])
        self.assertEqual('b.py', store.search(latest, 'two')[0]['path'])
        self.assertFalse(store.search(original, 'three'))

    def test_compact_generation_retains_checks_history_and_the_same_notebook(self):
        files = [{'path': path, 'content': code} for path, code in intent.DEMO_FILES.items()]
        original = self.finish(self.work.import_files('sample', files, new_project=True))['revision_id']
        for include in (True, False):
            preview = generation_workflow.preview_generation(self.work, revision_id=original, mode='demo')
            with patch('reviewdesk.generation_checks._diagnose', return_value=([], [])):
                proposal = self.finish(generation_workflow.start_generation(
                    self.work, preview['preview_id'], include_programs=include))
            self.assertEqual(include, 'program_before' in proposal)
            self.assertEqual(include, 'program_after' in proposal)
            self.assertIn('checks', proposal)
            self.assertTrue(proposal['symbol_changes'])
        with patch.object(intent, 'build_notebook', side_effect=AssertionError('duplicate notebook')):
            applied = self.finish(generation_workflow.apply_generation(self.work, proposal['proposal_id'], original))
        saved = self.work.get_revision(applied['revision_id'])
        self.assertEqual(intent.build_notebook({s['path']: s['content'] for s in saved['sources']}), applied['memory'])
        self.assertEqual(2, len(generation_metrics.evaluation(self.work, applied['revision_id'])['attempts']))
