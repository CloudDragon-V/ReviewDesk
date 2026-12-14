"""Exercise cloud picker lifetimes, offline recovery and user choices with isolated settings."""

import os
import tempfile
import unittest
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtCore import QSettings
from PySide6.QtWidgets import QApplication, QDoubleSpinBox, QMainWindow
from reviewdesk.api import ApiError
from reviewdesk.openai_api import estimate_cost_usd, response_payload
from reviewdesk.providers import provider_for_model, review_output_tokens
from reviewdesk_desktop.model_picker import DEFAULT_MODEL, CloudCombo
from reviewdesk_desktop.preferences import Preferences, load_settings


class Host(QMainWindow):
    def __init__(self, directory):
        super().__init__()
        self.directory = directory
        self.keys = {}
        self.queue = []
        load_settings(self)

    @property
    def work(self):
        return self

    def key(self, provider):
        return self.keys.get(provider, "")

    def set_key(self, key, remember, provider):
        self.keys[provider] = key

    def async_call(self, fn, success, failure):
        self.queue.append((fn, success, failure))

    def resolve(self):
        fn, done, _ = self.queue.pop(0)
        done(fn())


class CatalogTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.host = Host(self.root)
        self.addCleanup(self.host.close)
        forbidden = self.enterContext(patch("urllib.request.OpenerDirector.open", side_effect=AssertionError))
        self.addCleanup(forbidden.assert_not_called)
        self.fetch = self.enterContext(patch("reviewdesk_desktop.model_picker.fetch_models"))
        self.future = "gpt-7.3-sample"
        self.fetch.return_value = (self.future, DEFAULT_MODEL)
        self.ini = self.root / "desktop.ini"

    def test_default_and_existing_preference(self):
        self.assertEqual(self.host.model, "gpt-6.3-astra")
        self.assertEqual(provider_for_model(DEFAULT_MODEL), "openai")
        self.assertEqual(review_output_tokens(DEFAULT_MODEL), 8192)
        payload = response_payload("json", "x", DEFAULT_MODEL, 8192, json_output=True)
        self.assertEqual(payload["model"], DEFAULT_MODEL)
        self.assertEqual(payload["reasoning"]["effort"], "medium")
        self.assertFalse(payload["store"])
        self.assertEqual(estimate_cost_usd(DEFAULT_MODEL, 1000, 500, 200, cache_write=100),
                         Decimal("0.02668"))
        self.host.settings.setValue("model", "deepseek-v4-pro")
        self.host.settings.setValue("limit", "0.001")
        self.host.settings.sync()
        other = Host(self.root)
        dialog = Preferences(other)
        self.assertEqual(dialog.models.currentData(), "deepseek-v4-pro")
        self.assertEqual(dialog.provider, "deepseek")
        self.assertIsNone(dialog.findChild(QDoubleSpinBox))
        self.assertFalse(dialog.refresh.isEnabled())
        dialog.save()
        self.assertFalse(other.settings.contains("limit"))
        self.assertFalse(other.queue)
        other.close()

    def test_open_uses_saved_key_only_and_manual_refresh_preserves_choice(self):
        self.host.keys["openai"] = "fake-private-key"
        self.assertFalse(self.host.queue)
        dialog = Preferences(self.host)
        self.assertEqual(len(self.host.queue), 1)
        self.assertFalse(dialog.refresh.isEnabled())
        dialog.secret.setText("unsaved-value")
        self.host.catalog.refresh("openai", force=True)
        self.assertEqual(len(self.host.queue), 1)
        self.host.resolve()
        self.fetch.assert_called_once_with("openai", "fake-private-key")
        self.assertEqual(dialog.models.currentData(), DEFAULT_MODEL)
        dialog.models.setCurrentIndex(dialog.models.findData(self.future))
        self.assertEqual(dialog.secret.text(), "unsaved-value")
        self.host.catalog.refresh("openai")
        self.assertFalse(self.host.queue)
        self.fetch.return_value = (DEFAULT_MODEL,)
        dialog.refresh.click()
        self.host.resolve()
        self.assertEqual(dialog.models.currentData(), self.future)
        self.assertIn("未列出", dialog.models.currentText())
        self.assertNotIn(b"fake-private-key", self.ini.read_bytes())
        self.assertNotIn(b"unsaved-value", self.ini.read_bytes())
        dialog.services.setCurrentIndex(dialog.services.findData("deepseek"))
        self.assertEqual(dialog.secret.text(), "")
        self.assertFalse(self.host.queue)

    def test_save_then_reload_offline_and_keep_choice(self):
        first = Preferences(self.host)
        first.secret.setText("first-key-fake")
        self.assertFalse(self.host.queue)
        first.save()
        self.host.resolve()
        second = Preferences(self.host)
        second.models.setCurrentIndex(second.models.findData(self.future))
        second.save()
        other = Host(self.root)
        self.addCleanup(other.close)
        other.keys.update(self.host.keys)
        self.fetch.side_effect = ApiError("authentication", "do not expose")
        dialog = Preferences(other)
        self.assertEqual(dialog.models.currentData(), self.future)
        other.resolve()
        self.assertIn("权限", dialog.notice.text())
        self.assertIn("上次同步", dialog.notice.text())
        self.assertNotIn("do not expose", dialog.notice.text())
        self.assertEqual(dialog.models.currentData(), self.future)
        other.catalog.refresh("openai")
        self.assertFalse(other.queue)
        dialog.refresh.click()
        _, _, fail = other.queue.pop()
        fail("internal credentials")
        self.assertNotIn("credentials", dialog.notice.text())
        self.assertEqual(dialog.models.currentData(), self.future)

    def test_late_reply_never_overwrites_replacement_key(self):
        catalog = self.host.catalog
        self.host.keys["openai"] = "former-fake"
        catalog.refresh("openai")
        _, old, _ = self.host.queue.pop()
        self.host.keys["openai"] = "new-fake"
        catalog.reset("openai")
        catalog.refresh("openai")
        self.host.resolve()
        old((("gpt-7.9-obsolete",), ""))
        self.assertEqual(catalog.ids["openai"], (self.future, DEFAULT_MODEL))
        self.assertNotIn(b"obsolete", self.ini.read_bytes())
        catalog.reset("openai")
        self.assertNotIn("openai", catalog.ids)
        self.assertFalse(self.host.settings.contains("catalog/openai"))

    def test_dropdown_autosync_without_replacing_local_or_pending_selection(self):
        self.host.keys.update(openai="fake-key", deepseek="separate-key")
        picker = CloudCombo(self.host, "mixed")
        picker.populate("deepseek-v4-pro")
        self.addCleanup(picker.close)
        changed = []
        picker.currentIndexChanged.connect(changed.append)
        local = CloudCombo(self.host, "local")
        local.addItem("local", "ollama-local")
        self.addCleanup(local.close)
        local.showPopup()
        local.hidePopup()
        self.assertFalse(self.host.queue)
        picker.showPopup()
        self.assertEqual(len(self.host.queue), 2)
        self.host.resolve()
        self.fetch.return_value = ("deepseek-sample",)
        self.host.resolve()
        self.assertGreaterEqual(picker.findData(self.future), 0)
        picker.hidePopup()
        self.assertEqual(picker.currentData(), "deepseek-v4-pro")
        self.assertEqual(changed, [])
        self.assertEqual(local.currentData(), "ollama-local")
        self.assertGreaterEqual(picker.findData("deepseek-sample"), 0)
        self.assertEqual(self.fetch.call_args.args, ("deepseek", "separate-key"))
        picker.showPopup()
        picker.hidePopup()
        self.assertFalse(self.host.queue)
        self.host.catalog.defaultChanged.emit(self.future)
        self.assertEqual(picker.currentData(), self.future)
        self.assertEqual(len(changed), 1)

    def test_cache_rejects_malformed_or_cross_provider_ids(self):
        settings = QSettings(str(self.ini), QSettings.Format.IniFormat)
        settings.setValue("catalog/openai", '{"updated":"2026-12-11","ids":["deepseek-flash"]}')
        settings.setValue("catalog/deepseek", "broken")
        settings.setValue("model", "x/../unlisted")
        settings.sync()
        other = Host(self.root)
        self.assertEqual(other.model, DEFAULT_MODEL)
        self.assertEqual(other.catalog.ids, {})
        other.close()
