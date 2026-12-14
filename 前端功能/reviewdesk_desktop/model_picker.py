"""Shared asynchronous cloud catalogue and non-blocking desktop selectors."""

import json
from datetime import datetime
from time import monotonic

from PySide6.QtCore import QObject, QSignalBlocker, Qt, Signal
from PySide6.QtWidgets import QComboBox
from reviewdesk.api import ApiError
from reviewdesk.model_catalog import PROVIDERS, fetch_models, is_candidate, recognise
from reviewdesk.providers import provider_for_model, review_model_options

DEFAULT_MODEL = "gpt-6.3-astra"
REFRESH_SECONDS = 3600
RETRY_SECONDS = 60
_NAMES = {item["id"]: item["name"] for item in review_model_options()}


def _builtin(provider):
    return tuple(m for m in dict.fromkeys((DEFAULT_MODEL, *_NAMES)) if provider_for_model(m) == provider)


def _request(provider, key):
    try:
        return fetch_models(provider, key), ""
    except ApiError as exc:
        if exc.kind == "authentication":
            return (), "请检查密钥或访问权限"
    except ValueError:
        return (), "未取得可用的文本模型"
    return (), "暂时无法更新"


class ModelCatalog(QObject):
    """Only selectors initiate requests. Late replies must never replace a new key's cache."""

    changed = Signal(str)
    defaultChanged = Signal(str)

    def __init__(self, host):
        super().__init__(host)
        self.host = host
        self.ids = {}
        self.updated = {}
        self.status = {}
        self.pending = {}
        self.next_try = {}
        for provider in PROVIDERS:
            raw = host.settings.value(f"catalog/{provider}", "")
            if not isinstance(raw, str) or len(raw) > 120000:
                continue
            try:
                payload = json.loads(raw)
                ids = payload["ids"]
                stamp = datetime.fromisoformat(payload["updated"])
                if isinstance(ids, list) and 0 < len(ids) <= 1024 and all(is_candidate(provider, m) for m in ids):
                    self._set(provider, tuple(dict.fromkeys(ids)), stamp)
            except (ValueError, TypeError, KeyError, RecursionError):
                continue

    def _set(self, provider, ids, stamp):
        recognise(provider, ids)
        self.ids[provider] = ids
        self.updated[provider] = stamp.strftime("%m-%d %H:%M")

    def reset(self, provider):
        self.pending.pop(provider, None)
        self.next_try.pop(provider, None)
        self.ids.pop(provider, None)
        self.updated.pop(provider, None)
        self.status.pop(provider, None)
        self.host.settings.remove(f"catalog/{provider}")
        self.host.settings.sync()
        self.changed.emit(provider)

    def message(self, provider):
        if provider in self.pending:
            return "正在同步模型…"
        stamp = self.updated.get(provider)
        local = f"上次同步 {stamp}" if stamp else "使用内置列表"
        reason = self.status.get(provider)
        if reason:
            return f"{reason}  ·  {local}"
        return f"{len(self.ids[provider])} 个文本模型  ·  {local}" if stamp else local

    def refresh(self, provider, *, force=False):
        if provider in self.pending or (not force and monotonic() < self.next_try.get(provider, 0)):
            return
        key = self.host.work.key(provider)
        if not key:
            self.status[provider] = "请先保存密钥"
            self.changed.emit(provider)
            return
        ticket = self.pending[provider] = object()
        self.changed.emit(provider)

        def finished(result):
            if self.pending.get(provider) is not ticket:
                return
            self.pending.pop(provider)
            if self.host.work.key(provider) != key:
                self.reset(provider)
                return
            ids, reason = result
            self.next_try[provider] = monotonic() + (RETRY_SECONDS if reason else REFRESH_SECONDS)
            self.status[provider] = reason
            if ids:
                now = datetime.now()
                self._set(provider, ids, now)
                self.host.settings.setValue(f"catalog/{provider}", json.dumps({
                    "ids": ids, "updated": now.isoformat(timespec="seconds")}))
                self.host.settings.sync()
            self.changed.emit(provider)

        self.host.async_call(lambda: _request(provider, key), finished,
                             lambda _: finished(((), "暂时无法更新")))


class CloudCombo(QComboBox):
    """Retain selection by ID and never change a row under the pointer during refresh."""

    def __init__(self, host, name):
        super().__init__()
        self.setObjectName(name)
        self.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.setMinimumContentsLength(15)
        self.setMaxVisibleItems(14)
        self.catalog = getattr(host, "catalog", None)
        self.cloud = False
        self.provider = None
        self._deferred = False
        if self.catalog:
            self.catalog.changed.connect(self._changed)
            self.catalog.defaultChanged.connect(self._default_changed)

    def _default_changed(self, model):
        if self.cloud and not self.provider and model != self.currentData():
            self.populate(model)
            self.currentIndexChanged.emit(self.currentIndex())

    def populate(self, preferred, provider=None):
        self.cloud = True
        self.provider = provider
        with QSignalBlocker(self):
            self.clear()
            for service in ([self.provider] if self.provider else PROVIDERS):
                live = self.catalog.ids.get(service) if self.catalog else None
                fallback = _builtin(service)
                ids = list(live or fallback)
                if DEFAULT_MODEL in ids:
                    ids.insert(0, ids.pop(ids.index(DEFAULT_MODEL)))
                if preferred and preferred not in ids and provider_for_model(preferred) == service:
                    ids.append(preferred)
                for model in ids:
                    title = _NAMES.get(model, model)
                    if live and model not in live:
                        title += "  ·  未列出"
                    self.addItem(title, model)
                    self.setItemData(self.count() - 1, model, Qt.ItemDataRole.ToolTipRole)
            self.setCurrentIndex(max(0, self.findData(preferred)))
        if self.catalog:
            self.setToolTip("\n".join(f"{PROVIDERS[p]} · {self.catalog.message(p)}"
                                       for p in PROVIDERS if not provider or provider == p))

    def _changed(self, provider):
        if not self.cloud or not self.catalog or (self.provider and self.provider != provider):
            return
        if self.view().isVisible():
            # Append newly arrived choices immediately without shifting old rows.
            self._deferred = True
            for model in self.catalog.ids.get(provider, ()):
                if self.findData(model) < 0:
                    self.addItem(_NAMES.get(model, model), model)
        else:
            self.populate(self.currentData(), self.provider)

    def showPopup(self):
        if self.cloud and self.catalog:
            for service in ([self.provider] if self.provider else PROVIDERS):
                self.catalog.refresh(service)
        super().showPopup()

    def hidePopup(self):
        super().hidePopup()
        if self._deferred:
            self._deferred = False
            if self.cloud:
                self.populate(self.currentData(), self.provider)
