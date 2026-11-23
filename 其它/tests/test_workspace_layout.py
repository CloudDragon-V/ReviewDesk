"""HTTP layout persistence across workspace restarts and model preference updates."""

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

from reviewdesk.web_api import create_app
from reviewdesk.workbench_store import WorkbenchStore


class WorkspaceLayoutTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.front = self.root / 'front'
        self.front.mkdir()
        (self.front / 'index.html').write_text('<html>ReviewDesk</html>', encoding='utf-8')
        self.credentials = patch('reviewdesk.storage.CredentialStore.get_key', return_value='')
        self.credentials.start()
        self.open_client(8120)

    def open_client(self, port):
        self.app = create_app(self.root / 'data', self.front)
        self.client = TestClient(self.app, base_url=f'http://127.0.0.1:{port}')
        self.client.__enter__()
        self.headers = {'X-ReviewDesk-Token': self.client.get('/api/bootstrap').json()['token']}

    def tearDown(self):
        self.client.__exit__(None, None, None)
        self.credentials.stop()
        self.temp.cleanup()

    def get(self, path):
        response = self.client.get(path, headers=self.headers)
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def post(self, path, payload):
        return self.client.post(path, json=payload, headers=self.headers)

    def saved(self, path, payload):
        response = self.post(path, payload)
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def preferences(self):
        return {'model': 'deepseek-flash', 'max_cost_cny': '0.35', 'budget': 8000,
                'manual_budget': 20000, 'manual_detail': 'detailed',
                'review_model': 'deepseek-flash', 'openai_max_cost_cny': '5.00'}

    def layout(self):
        return {'explorer': False, 'details': True, 'bottom': True,
                'navigationExpanded': True, 'projectExpanded': True,
                'explorerWidth': 275, 'detailsWidth': 420}

    def test_layout_defaults_do_not_change_legacy_preferences(self):
        self.assertEqual(self.get('/api/settings/layout'), {
            'explorer': True, 'details': True, 'bottom': False,
            'navigationExpanded': False, 'projectExpanded': False,
            'explorerWidth': 228, 'detailsWidth': 360,
        })
        self.assertEqual(WorkbenchStore(self.root / 'data').get_preferences(), {})
        preferences = self.preferences()
        self.assertEqual(self.saved('/api/settings/preferences', preferences), preferences)
        self.assertEqual(self.get('/api/settings/preferences'), preferences)
        self.assertNotIn('workspace_layout', WorkbenchStore(self.root / 'data').get_preferences())

    def test_layout_roundtrip_survives_new_store_and_server_port(self):
        layout = self.layout()
        self.assertEqual(self.saved('/api/settings/layout', layout), layout)
        self.assertEqual(self.get('/api/settings/layout'), layout)
        self.assertEqual(WorkbenchStore(self.root / 'data').get_preferences()['workspace_layout'], layout)
        self.client.__exit__(None, None, None)
        self.open_client(8231)
        self.assertEqual(self.get('/api/settings/layout'), layout)

    def test_legacy_layout_gains_fold_defaults_and_new_states_survive_restart(self):
        preferences = self.preferences()
        legacy = {key: value for key, value in self.layout().items()
                  if key not in {'navigationExpanded', 'projectExpanded'}}
        store = WorkbenchStore(self.root / 'data')
        store.save_preferences(preferences | {'workspace_layout': legacy})
        migrated = legacy | {'navigationExpanded': False, 'projectExpanded': False}
        self.assertEqual(self.get('/api/settings/layout'), migrated)
        self.assertEqual(store.get_preferences(), preferences | {'workspace_layout': legacy})

        expanded = migrated | {'navigationExpanded': True, 'projectExpanded': True}
        self.assertEqual(self.saved('/api/settings/layout', expanded), expanded)
        self.client.__exit__(None, None, None)
        self.open_client(8232)
        self.assertEqual(self.get('/api/settings/layout'), expanded)
        self.assertEqual(self.get('/api/settings/preferences'), preferences | {'workspace_layout': expanded})

    def test_saving_model_preferences_keeps_layout_and_saving_layout_keeps_model(self):
        layout, preferences = self.layout(), self.preferences()
        self.saved('/api/settings/layout', layout)
        self.saved('/api/settings/preferences', preferences)
        self.assertEqual(self.get('/api/settings/layout'), layout)
        self.assertEqual(self.get('/api/settings/preferences'), preferences | {'workspace_layout': layout})
        updated = layout | {'details': False, 'detailsWidth': 540}
        self.assertEqual(self.saved('/api/settings/layout', updated), updated)
        self.assertEqual(WorkbenchStore(self.root / 'data').get_preferences(),
                         preferences | {'workspace_layout': updated})
        self.assertEqual(self.get('/api/settings/preferences'), preferences | {'workspace_layout': updated})

    def test_layout_width_validation_keeps_last_saved_layout(self):
        layout = self.layout()
        self.saved('/api/settings/layout', layout)
        for field, value in [('explorerWidth', 179), ('explorerWidth', 361),
                             ('detailsWidth', 299), ('detailsWidth', 561), ('detailsWidth', 360.5)]:
            with self.subTest(field=field, value=value):
                self.assertEqual(self.post('/api/settings/layout', layout | {field: value}).status_code, 422)
        self.assertEqual(self.get('/api/settings/layout'), layout)
        self.assertEqual(self.saved('/api/settings/layout', {}), {
            'explorer': True, 'details': True, 'bottom': False,
            'navigationExpanded': False, 'projectExpanded': False,
            'explorerWidth': 228, 'detailsWidth': 360,
        })

    def test_independent_preferences_writes_merge_in_one_transaction(self):
        preferences, layout = self.preferences(), self.layout()
        stores = [WorkbenchStore(self.root / 'data'), WorkbenchStore(self.root / 'data')]
        with ThreadPoolExecutor(max_workers=2) as executor:
            writes = [executor.submit(stores[0].save_preferences, preferences),
                      executor.submit(stores[1].save_preferences, {'workspace_layout': layout})]
            for write in writes:
                write.result()
        self.assertEqual(self.get('/api/settings/preferences'), preferences | {'workspace_layout': layout})


if __name__ == '__main__':
    unittest.main()
