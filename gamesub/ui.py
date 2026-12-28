from __future__ import annotations

import ctypes
import logging
import os
import re
import threading
import time
from ctypes import wintypes
from dataclasses import replace

from PySide6.QtCore import QRect, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QFont, QIcon, QPainter, QPixmap
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QDialog,
    QFormLayout,
    QFrame,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QInputDialog,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QSlider,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from . import version, windows
from .config import AppConfig
from .global_cache import GlobalCache, language_scope
from .overlay import SubtitleOverlayManager
from .pipeline import PipelineWorker
from .profiles import (
    DEFAULT_PROFILE,
    create_profile,
    delete_profile,
    ensure_profile_store,
    list_profiles,
    profile_path,
    rename_profile,
    sanitize_profile_name,
)
from .providers import (
    API_PROVIDER_ORDER,
    API_PROVIDER_PRESETS,
    PROVIDER_ORDER,
    PROVIDER_PRESETS,
    api_provider_preset,
    missing_api_credentials_hint,
    missing_key_hint,
    provider_preset,
    resolve_api_credentials,
    resolve_api_key,
)
from .theme import STYLESHEET
from .subtitle import normalize_text
from .translator import (
    LANGUAGE_CHOICES,
    TermCache,
    TranslationCache,
    TranslationService,
    is_legacy_term_prefix,
    term_cache_prefix,
)

_logger = logging.getLogger("gamesub.ui")
WM_HOTKEY = 0x0312
SAMPLE_TEXT = "Hold the line! Reinforcements are on their way!"


def _make_icon() -> QIcon:
    pixmap = QPixmap(64, 64)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(QColor("#2f6fd0"))
    painter.drawRoundedRect(2, 2, 60, 60, 14, 14)
    painter.setPen(QColor("#ffffff"))
    font = QFont("Microsoft YaHei UI")
    font.setBold(True)
    font.setPixelSize(34)
    painter.setFont(font)
    painter.drawText(QRect(0, 0, 64, 64), Qt.AlignmentFlag.AlignCenter, "译")
    painter.end()
    return QIcon(pixmap)


def _format_cache_scope(prefix: str, current_prefix: str = "") -> str:
    """把缓存前缀格式化成便于阅读的“语言对 · 通道/模型”，并标出是否当前生效范围。"""
    raw = str(prefix or "")
    parts = raw.split("|")
    if len(parts) >= 7:
        src, tgt, channel, engine, _base, model, provider = parts[:7]
        lang = f"{src}→{tgt}"
        if channel == "ai":
            text = f"{lang} · AI · {engine} · {model}"
        elif channel == "api":
            text = f"{lang} · 翻译API · {provider}"
        else:
            text = f"{lang} · 混合 · {engine}/{model} · {provider}"
    elif len(parts) == 2:
        text = f"{parts[0]}→{parts[1]}"
    else:
        text = raw or "（未知范围）"
    if is_legacy_term_prefix(raw):
        return f"{text} · 旧格式全局（不生效）"
    if current_prefix and raw != current_prefix:
        return f"{text} · 非当前模型（不生效）"
    if current_prefix:
        return f"{text} · 当前"
    return text


class GlobalCacheDialog(QDialog):
    """用户手工维护的全局词条缓存（所有游戏档案共用，程序只读）。"""

    def __init__(
        self,
        global_cache: GlobalCache,
        scope: str,
        on_changed=None,
        parent=None,
    ) -> None:
        super().__init__(parent)
        self.global_cache = global_cache
        self.scope = scope
        self._on_changed = on_changed
        self.setWindowTitle("全局词条缓存")
        self.resize(760, 520)
        self.setModal(True)
        self._build_ui()
        self._reload()

    def _build_ui(self) -> None:
        layout = QVBoxLayout(self)
        layout.setSpacing(8)

        hint = QLabel(
            f"当前语言对：{_format_language_scope(self.scope)}（文件：{self.global_cache.path.name}）。\n"
            "全局词条由你手动维护，所有游戏档案共用；程序与 AI 不会自动新增、修改或删除这里的内容。"
            "查询顺序：内存整句缓存 → 全局词条 → 当前档案缓存 → AI/翻译 API；全局与当前档案冲突时以全局为准，"
            "全局命中不会写回当前档案；「清空缓存」只清当前档案，不会动全局词条。"
        )
        hint.setObjectName("subtitleLabel")
        hint.setWordWrap(True)
        layout.addWidget(hint)

        self.table = QTableWidget(0, 2)
        self.table.setHorizontalHeaderLabels(["原文", "译文（双击修改）"])
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setEditTriggers(
            QAbstractItemView.EditTrigger.DoubleClicked
            | QAbstractItemView.EditTrigger.EditKeyPressed
            | QAbstractItemView.EditTrigger.AnyKeyPressed
        )
        self.table.verticalHeader().setVisible(False)
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        layout.addWidget(self.table, 1)

        buttons = QHBoxLayout()
        self.add_btn = QPushButton("新增词条")
        self.add_btn.clicked.connect(self._add_row)
        self.delete_btn = QPushButton("删除选中")
        self.delete_btn.setToolTip("删除选中的全局词条并立即写入 global_cache.json。")
        self.delete_btn.clicked.connect(self._delete_selected)
        self.refresh_btn = QPushButton("刷新")
        self.refresh_btn.clicked.connect(self._reload)
        self.save_btn = QPushButton("保存修改")
        self.save_btn.setDefault(True)
        self.save_btn.clicked.connect(self._save)
        close_btn = QPushButton("关闭")
        close_btn.clicked.connect(self.accept)
        buttons.addWidget(self.add_btn)
        buttons.addWidget(self.delete_btn)
        buttons.addWidget(self.refresh_btn)
        buttons.addStretch(1)
        buttons.addWidget(self.save_btn)
        buttons.addWidget(close_btn)
        layout.addLayout(buttons)

    def _reload(self) -> None:
        reloaded = self.global_cache.reload_if_changed()
        entries = sorted(
            self.global_cache.entries(self.scope),
            key=lambda item: str(item["source"]).casefold(),
        )
        self.table.setRowCount(0)
        for row, entry in enumerate(entries):
            self.table.insertRow(row)
            source_item = QTableWidgetItem(str(entry["source"]))
            source_item.setFlags(source_item.flags() & ~Qt.ItemFlag.ItemIsEditable)
            trans_item = QTableWidgetItem(str(entry["translation"]))
            self.table.setItem(row, 0, source_item)
            self.table.setItem(row, 1, trans_item)
        self.table.resizeRowsToContents()
        if reloaded and callable(self._on_changed):
            self._on_changed()

    def _add_row(self) -> None:
        row = self.table.rowCount()
        self.table.insertRow(row)
        source_item = QTableWidgetItem("")
        trans_item = QTableWidgetItem("")
        self.table.setItem(row, 0, source_item)
        self.table.setItem(row, 1, trans_item)
        self.table.setCurrentCell(row, 0)
        self.table.editItem(source_item)

    def _current_pairs(self, *, skip_rows: set[int] | None = None) -> list[tuple[str, str]] | None:
        skip = skip_rows or set()
        pairs: list[tuple[str, str]] = []
        for row in range(self.table.rowCount()):
            if row in skip:
                continue
            source_item = self.table.item(row, 0)
            trans_item = self.table.item(row, 1)
            source = source_item.text().strip() if source_item is not None else ""
            translation = trans_item.text().strip() if trans_item is not None else ""
            if not source and not translation:
                continue
            if not source or not translation:
                QMessageBox.warning(
                    self, "保存失败", f"第 {row + 1} 行的原文或译文为空，请补全后再保存。"
                )
                self.table.setCurrentCell(row, 0 if not source else 1)
                return None
            pairs.append((source, translation))
        return pairs

    def _delete_selected(self) -> None:
        rows = sorted({index.row() for index in self.table.selectedIndexes()})
        if not rows:
            QMessageBox.information(self, "删除全局词条", "请先选中要删除的行。")
            return
        if QMessageBox.question(
            self,
            "删除全局词条",
            f"确定删除选中的 {len(rows)} 条全局词条吗？删除后这些文本会回到当前档案缓存 / AI / 翻译 API 查询。",
        ) != QMessageBox.StandardButton.Yes:
            return
        pairs = self._current_pairs(skip_rows=set(rows))
        if pairs is None:
            return
        self.global_cache.reload_if_changed()
        self.global_cache.save_scope(self.scope, pairs)
        if callable(self._on_changed):
            self._on_changed()
        self._reload()

    def _save(self) -> None:
        pairs = self._current_pairs()
        if pairs is None:
            return
        existing = sorted(
            (str(item["source"]), str(item["translation"]))
            for item in self.global_cache.entries(self.scope)
        )
        if sorted(pairs) == existing:
            QMessageBox.information(self, "保存修改", "没有需要保存的修改。")
            return
        # 保存前先同步其他语言对/外部修改，再用当前表格内容替换本语言对
        self.global_cache.reload_if_changed()
        count = self.global_cache.save_scope(self.scope, pairs)
        if callable(self._on_changed):
            self._on_changed()
        self._reload()
        QMessageBox.information(
            self,
            "保存修改",
            f"已保存全局词条：当前语言对共 {count} 条（写入 {self.global_cache.path.name}）。",
        )


def _format_language_scope(scope: str) -> str:
    parts = str(scope or "").split("|")
    if len(parts) == 2 and all(parts):
        return f"{parts[0]} → {parts[1]}"
    return str(scope or "（未知语言对）")


class TermCacheDialog(QDialog):
    """查看/编辑持久化常用句缓存：可直接修改译文、删除条目或新增当前模型条目。"""

    def __init__(
        self,
        term_cache: TermCache,
        current_prefix: str,
        on_changed=None,
        parent=None,
        *,
        global_cache: GlobalCache | None = None,
        global_scope: str = "",
        on_global_changed=None,
    ) -> None:
        super().__init__(parent)
        self.term_cache = term_cache
        self._current_prefix = current_prefix
        self._on_changed = on_changed
        self.global_cache = global_cache
        self._global_scope = global_scope
        self._on_global_changed = on_global_changed
        self._all_entries: list[dict[str, object]] = []
        self.setWindowTitle("常用句/术语缓存")
        self.resize(820, 560)
        self.setModal(True)
        self._build_ui()
        self._reload()

    def _build_ui(self) -> None:
        layout = QVBoxLayout(self)
        layout.setSpacing(8)

        top = QHBoxLayout()
        self.search_edit = QLineEdit()
        self.search_edit.setPlaceholderText("搜索原文或译文…")
        self.search_edit.textChanged.connect(self._apply_filter)
        top.addWidget(self.search_edit, 1)
        self.scope_combo = QComboBox()
        self.scope_combo.addItem("仅当前模型/通道（生效范围，推荐）", "current")
        self.scope_combo.addItem("全部范围（含旧格式/其他模型，不生效）", "all")
        self.scope_combo.currentIndexChanged.connect(self._apply_filter)
        top.addWidget(self.scope_combo)
        layout.addLayout(top)

        scope_text = _format_cache_scope(self._current_prefix, self._current_prefix)
        hint = QLabel(
            f"当前缓存档案：{self.term_cache.path.name}。当前生效范围：{scope_text}。默认只显示当前生效的缓存条目——"
            "改译文请务必改在这里显示的条目；旧格式（全局）和其他模型/通道的条目当前配置不会读取。\n"
            "双击「译文」单元格即可修改，改完点「保存修改」立即生效；勾选「锁定」的条目不会被 LRU 自动淘汰，"
            "也不会被「清空缓存」清掉。精确相同的文本会直接使用你改后的译文（AI / 翻译 API 通道都生效）；"
            "AI 翻译的句子中出现已缓存的单词/人名术语时会作为译名参考（不限句长）。\n"
            "若「全局词条」里也有相同原文，以全局词条为准（可在主界面点「全局词条」查看/修改）；"
            "选中条目后点「升级选中为全局」可复制到全局词条，所有游戏档案共用。"
        )
        hint.setObjectName("subtitleLabel")
        hint.setWordWrap(True)
        layout.addWidget(hint)

        self.table = QTableWidget(0, 4)
        self.table.setHorizontalHeaderLabels(["锁定", "范围（模型/通道）", "原文", "译文（双击修改）"])
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setEditTriggers(
            QAbstractItemView.EditTrigger.DoubleClicked
            | QAbstractItemView.EditTrigger.EditKeyPressed
            | QAbstractItemView.EditTrigger.AnyKeyPressed
        )
        self.table.verticalHeader().setVisible(False)
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
        layout.addWidget(self.table, 1)

        buttons = QHBoxLayout()
        self.add_btn = QPushButton("新增当前模型条目")
        self.add_btn.clicked.connect(self._add_row)
        self.delete_btn = QPushButton("删除选中")
        self.delete_btn.clicked.connect(self._delete_selected)
        self.prune_legacy_btn = QPushButton("清理旧格式缓存")
        self.prune_legacy_btn.setToolTip(
            "删除旧版全局前缀（如 en|zh-CN）下的缓存条目：当前模型/通道不会读取它们，"
            "只会占用缓存上限。默认保留已锁定的旧格式条目。"
        )
        self.prune_legacy_btn.clicked.connect(self._prune_legacy)
        self.upgrade_btn = QPushButton("升级选中为全局")
        self.upgrade_btn.setToolTip(
            "把当前表格中选中的条目复制/更新到全局词条（所有游戏档案共用，全局优先于当前档案）。"
            "不会删除当前档案中的条目；保存/修改译文后请先点「保存修改」，或直接使用表格当前显示的内容升级。"
        )
        self.upgrade_btn.setEnabled(self.global_cache is not None)
        self.upgrade_btn.clicked.connect(self._upgrade_selected)
        self.refresh_btn = QPushButton("刷新")
        self.refresh_btn.clicked.connect(self._reload)
        self.save_btn = QPushButton("保存修改")
        self.save_btn.setDefault(True)
        self.save_btn.clicked.connect(self._save)
        close_btn = QPushButton("关闭")
        close_btn.clicked.connect(self.accept)
        buttons.addWidget(self.add_btn)
        buttons.addWidget(self.delete_btn)
        buttons.addWidget(self.upgrade_btn)
        buttons.addWidget(self.prune_legacy_btn)
        buttons.addWidget(self.refresh_btn)
        buttons.addStretch(1)
        buttons.addWidget(self.save_btn)
        buttons.addWidget(close_btn)
        layout.addLayout(buttons)

    def _reload(self) -> None:
        self.term_cache.flush(2.0)
        entries = self.term_cache.entries()
        entries.sort(key=lambda item: (item["prefix"], item["source"].casefold()))
        self._all_entries = entries
        self.prune_legacy_btn.setEnabled(self.term_cache.legacy_count() > 0)
        self._apply_filter()

    def _apply_filter(self, *_args) -> None:
        query = self.search_edit.text().strip().casefold()
        only_current = self.scope_combo.currentData() == "current"
        rows = []
        for entry in self._all_entries:
            if only_current and entry["prefix"] != self._current_prefix:
                continue
            if query and query not in str(entry["source"]).casefold() and query not in str(entry["translation"]).casefold():
                continue
            rows.append(entry)

        self.table.setRowCount(0)
        for row, entry in enumerate(rows):
            self.table.insertRow(row)
            pin_item = QTableWidgetItem("")
            pin_item.setFlags(
                (pin_item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
                & ~Qt.ItemFlag.ItemIsEditable
            )
            pinned = bool(entry.get("pinned"))
            pin_item.setCheckState(
                Qt.CheckState.Checked if pinned else Qt.CheckState.Unchecked
            )
            pin_item.setData(Qt.ItemDataRole.UserRole, pinned)
            pin_item.setToolTip("勾选后该条目不会被 LRU 自动淘汰，也不会被「清空缓存」清掉。")
            scope_item = QTableWidgetItem(
                _format_cache_scope(str(entry["prefix"]), self._current_prefix)
            )
            scope_item.setToolTip(str(entry["prefix"]))
            scope_item.setFlags(scope_item.flags() & ~Qt.ItemFlag.ItemIsEditable)
            source_item = QTableWidgetItem(str(entry["source"]))
            source_item.setFlags(source_item.flags() & ~Qt.ItemFlag.ItemIsEditable)
            source_item.setData(Qt.ItemDataRole.UserRole, entry["prefix"])
            source_item.setData(Qt.ItemDataRole.UserRole + 1, entry["source"])
            trans_item = QTableWidgetItem(str(entry["translation"]))
            trans_item.setData(Qt.ItemDataRole.UserRole, entry["translation"])
            self.table.setItem(row, 0, pin_item)
            self.table.setItem(row, 1, scope_item)
            self.table.setItem(row, 2, source_item)
            self.table.setItem(row, 3, trans_item)
        self.table.resizeRowsToContents()

    def _add_row(self) -> None:
        row = self.table.rowCount()
        self.table.insertRow(row)
        pin_item = QTableWidgetItem("")
        pin_item.setFlags(
            (pin_item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            & ~Qt.ItemFlag.ItemIsEditable
        )
        pin_item.setCheckState(Qt.CheckState.Unchecked)
        pin_item.setData(Qt.ItemDataRole.UserRole, False)
        scope_item = QTableWidgetItem(
            _format_cache_scope(self._current_prefix, self._current_prefix)
        )
        scope_item.setToolTip(self._current_prefix)
        scope_item.setFlags(scope_item.flags() & ~Qt.ItemFlag.ItemIsEditable)
        source_item = QTableWidgetItem("")
        source_item.setData(Qt.ItemDataRole.UserRole, self._current_prefix)
        source_item.setData(Qt.ItemDataRole.UserRole + 1, "")
        trans_item = QTableWidgetItem("")
        self.table.setItem(row, 0, pin_item)
        self.table.setItem(row, 1, scope_item)
        self.table.setItem(row, 2, source_item)
        self.table.setItem(row, 3, trans_item)
        self.table.setCurrentCell(row, 2)
        self.table.editItem(source_item)

    def _delete_selected(self) -> None:
        rows = sorted({index.row() for index in self.table.selectedIndexes()})
        if not rows:
            QMessageBox.information(self, "删除缓存", "请先选中要删除的行。")
            return
        if QMessageBox.question(
            self,
            "删除缓存",
            f"确定删除选中的 {len(rows)} 条缓存吗？删除后这些文本会重新请求翻译（锁定条目也会被删除）。",
        ) != QMessageBox.StandardButton.Yes:
            return
        removed = 0
        self.term_cache.flush(2.0)
        for row in rows:
            source_item = self.table.item(row, 2)
            if source_item is None:
                continue
            prefix = source_item.data(Qt.ItemDataRole.UserRole) or self._current_prefix
            source = source_item.text().strip()
            if source and self.term_cache.remove(prefix, source):
                removed += 1
        if removed and callable(self._on_changed):
            self._on_changed()
        self._reload()

    def _prune_legacy(self) -> None:
        legacy = self.term_cache.legacy_count()
        if legacy <= 0:
            QMessageBox.information(self, "清理旧格式缓存", "没有旧格式（全局前缀）缓存需要清理。")
            return
        if QMessageBox.question(
            self,
            "清理旧格式缓存",
            f"发现 {legacy} 条旧格式（全局前缀，例如 en|zh-CN）缓存。\n\n"
            "这些条目当前模型/通道不会读取，只会占用缓存上限；已锁定的旧格式条目会保留。\n"
            "确定清理吗？",
        ) != QMessageBox.StandardButton.Yes:
            return
        removed = self.term_cache.prune_legacy()
        if removed and callable(self._on_changed):
            self._on_changed()
        self._reload()
        QMessageBox.information(self, "清理旧格式缓存", f"已清理 {removed} 条旧格式缓存。")

    def _upgrade_selected(self) -> None:
        if self.global_cache is None:
            QMessageBox.information(self, "升级为全局", "当前没有可用的全局缓存。")
            return
        rows = sorted({index.row() for index in self.table.selectedIndexes()})
        if not rows:
            QMessageBox.information(self, "升级为全局", "请先在表格中选中要升级为全局词条的条目。")
            return
        selected_pairs: list[tuple[str, str]] = []
        for row in rows:
            source_item = self.table.item(row, 2)
            trans_item = self.table.item(row, 3)
            source = source_item.text().strip() if source_item is not None else ""
            translation = trans_item.text().strip() if trans_item is not None else ""
            if not source or not translation:
                QMessageBox.warning(
                    self, "升级为全局", f"第 {row + 1} 行的原文或译文为空，请补全后再升级。"
                )
                return
            selected_pairs.append((source, translation))
        if not selected_pairs:
            return
        scope_text = _format_language_scope(self._global_scope)
        if QMessageBox.question(
            self,
            "升级为全局",
            f"把选中的 {len(selected_pairs)} 条复制/更新到全局词条（{scope_text}）吗？\n\n"
            "全局词条所有游戏档案共用，且优先级高于当前档案；全局命中不会写回当前档案。\n"
            "不会删除当前档案中的条目，也不会删除未选中的其他全局词条。",
        ) != QMessageBox.StandardButton.Yes:
            return
        # 先同步外部修改，再合并（同名全局词条用此次选中的译文覆盖）
        self.global_cache.reload_if_changed()
        merged: dict[str, tuple[str, str]] = {}
        for source, translation in self.global_cache.scope_entries(self._global_scope):
            merged[normalize_text(source)] = (source, translation)
        for source, translation in selected_pairs:
            merged[normalize_text(source)] = (source, translation)
        count = self.global_cache.save_scope(self._global_scope, list(merged.values()))
        if callable(self._on_global_changed):
            self._on_global_changed()
        QMessageBox.information(
            self,
            "升级为全局",
            f"已把 {len(selected_pairs)} 条写入全局词条（{scope_text}，当前共 {count} 条）。",
        )

    def _save(self) -> None:
        translation_updates: list[tuple[str, str, str]] = []
        pin_updates: list[tuple[str, str, bool]] = []
        changed_rows: set[int] = set()
        for row in range(self.table.rowCount()):
            pin_item = self.table.item(row, 0)
            source_item = self.table.item(row, 2)
            trans_item = self.table.item(row, 3)
            if pin_item is None or source_item is None or trans_item is None:
                continue
            prefix = source_item.data(Qt.ItemDataRole.UserRole) or self._current_prefix
            source = source_item.text().strip()
            translation = trans_item.text().strip()
            if not source and not translation:
                continue
            if not source or not translation:
                QMessageBox.warning(
                    self, "保存失败", f"第 {row + 1} 行的原文或译文为空，请补全后再保存。"
                )
                self.table.setCurrentCell(row, 2 if not source else 3)
                return
            original = trans_item.data(Qt.ItemDataRole.UserRole)
            if original is None or translation != original:
                translation_updates.append((prefix, source, translation))
                changed_rows.add(row)
            original_pinned = bool(pin_item.data(Qt.ItemDataRole.UserRole))
            new_pinned = pin_item.checkState() == Qt.CheckState.Checked
            if new_pinned != original_pinned:
                pin_updates.append((prefix, source, new_pinned))
                changed_rows.add(row)
        if not translation_updates and not pin_updates:
            QMessageBox.information(self, "保存修改", "没有需要保存的修改。")
            return
        # 编辑了非当前生效范围（旧格式全局 / 其他模型）的条目时提醒用户：当前配置不会读取
        non_current_edits = sum(
            1 for prefix, _source, _value in [*translation_updates, *pin_updates]
            if prefix != self._current_prefix
        )
        # 先等待后台异步队列落盘，避免旧的异步写入覆盖刚编辑的译文
        self.term_cache.flush(2.0)
        for prefix, source, translation in translation_updates:
            self.term_cache.put(prefix, source, translation)
        for prefix, source, pinned in pin_updates:
            self.term_cache.set_pinned(prefix, source, pinned)
        if callable(self._on_changed):
            self._on_changed()
        self._reload()
        message = f"已保存 {len(changed_rows)} 条修改。"
        if non_current_edits:
            message += (
                f"\n\n注意：其中 {non_current_edits} 条属于旧格式（全局）或其他模型/通道范围，"
                "当前配置不会读取，翻译不会按这些修改生效。\n"
                "请把范围切到「仅当前模型/通道」，在带有「· 当前」标记的条目上修改；"
                "或点「清理旧格式缓存」清掉旧条目后重新添加。"
            )
        QMessageBox.information(self, "保存修改", message)


class MainWindow(QMainWindow):
    test_finished = Signal(str)
    models_fetched = Signal(list)
    windows_refreshed = Signal(list)

    def __init__(self) -> None:
        super().__init__()
        self.setWindowTitle(version.APP_TITLE)
        self.setWindowIcon(_make_icon())
        self.resize(580, 820)
        self.setMinimumWidth(540)

        self.config = AppConfig.load()
        self.cache = TranslationCache()
        ensure_profile_store()
        self._cache_profile = self._normalize_profile(self.config.cache_profile)
        if not profile_path(self._cache_profile).exists():
            self._cache_profile = DEFAULT_PROFILE
        if not profile_path(self._cache_profile).exists():
            list_profiles()  # 确保默认档案存在
        self.config.cache_profile = self._cache_profile
        self.term_cache = TermCache(
            path=profile_path(self._cache_profile),
            max_size=self.config.term_cache_max_entries,
        )
        # 全局词条：用户手工维护、所有档案共用、程序只读
        self.global_cache = GlobalCache()
        self.overlay = SubtitleOverlayManager()
        # 排查用：GAMESUB_NO_OVERLAY=1 时不显示任何覆盖层窗口（仍跑抓帧/OCR/翻译）
        self._overlay_enabled = os.environ.get("GAMESUB_NO_OVERLAY", "").strip().lower() not in {"1", "true", "yes"}
        self.worker: PipelineWorker | None = None
        self._running = False
        self._active_config: AppConfig | None = None
        self._last_translation = ""
        self._last_payload: dict | None = None
        self._last_scene_payload: dict | None = None
        self._last_scene_rect: QRect | None = None
        self._hotkey_id = 0x4753  # "GS"
        self._hotkey_registered = False
        self._loading = False
        self._last_term_reload_check = 0.0

        self._build_ui()
        self._register_signals()
        self._load_config_to_ui()
        self._install_hotkey()

        self._timer = QTimer(self)
        self._timer.timeout.connect(self._tick)
        self._timer.start(120)

    # ------------------------------------------------------------------ 界面搭建
    def _build_ui(self) -> None:
        central = QWidget()
        central.setObjectName("central")
        self.setCentralWidget(central)
        outer = QVBoxLayout(central)
        outer.setContentsMargins(0, 0, 0, 0)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        outer.addWidget(scroll)
        content = QWidget()
        content.setObjectName("scrollContent")
        scroll.setWidget(content)
        root = QVBoxLayout(content)
        root.setContentsMargins(18, 14, 18, 14)
        root.setSpacing(10)

        title = QLabel("GameSub 游戏实时字幕")
        title.setObjectName("titleLabel")
        root.addWidget(title)
        subtitle = QLabel("本地 OCR + AI 模型 / 腾讯云·百度翻译 API，扫描整个画面文本并在旁边显示中文 · F8 开关")
        subtitle.setObjectName("subtitleLabel")
        root.addWidget(subtitle)

        # ---- 目标窗口与翻译通道
        target_group = QGroupBox("目标窗口与翻译通道")
        target_form = QFormLayout(target_group)
        target_form.setLabelAlignment(Qt.AlignmentFlag.AlignRight)
        target_form.setHorizontalSpacing(10)
        target_form.setVerticalSpacing(8)

        window_row = QWidget()
        window_layout = QHBoxLayout(window_row)
        window_layout.setContentsMargins(0, 0, 0, 0)
        window_layout.setSpacing(6)
        self.window_combo = QComboBox()
        self.window_combo.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.refresh_windows_btn = QPushButton("刷新")
        self.refresh_windows_btn.setFixedWidth(56)
        window_layout.addWidget(self.window_combo, 1)
        window_layout.addWidget(self.refresh_windows_btn)
        target_form.addRow("目标窗口", window_row)

        self.channel_combo = QComboBox()
        self.channel_combo.addItem("AI 模型：本地小模型 / 云端 LLM", "ai")
        self.channel_combo.addItem("机器翻译 API：腾讯云 / 百度（快、省显存）", "api")
        self.channel_combo.addItem("混合：按句长自动选择 AI / 翻译 API", "hybrid")
        self.channel_combo.setToolTip(
            "AI：只调用 AI 模型（Ollama / DeepSeek / Qwen / OpenAI / Claude）。\n"
            "机器翻译 API：只调用腾讯云 TMT 或百度翻译，延迟低、不占显存、按字符计费。\n"
            "混合：按句长在 AI 与翻译 API 之间自动选择，主通道失败时自动回退到另一通道。"
        )
        target_form.addRow("翻译通道", self.channel_combo)
        root.addWidget(target_group)

        # ---- AI 模型设置（AI / 混合通道使用）
        ai_group = QGroupBox("AI 模型设置")
        self.ai_group = ai_group
        target_form = QFormLayout(ai_group)
        target_form.setLabelAlignment(Qt.AlignmentFlag.AlignRight)
        target_form.setHorizontalSpacing(10)
        target_form.setVerticalSpacing(8)

        self.engine_combo = QComboBox()
        for engine in PROVIDER_ORDER:
            preset = PROVIDER_PRESETS[engine]
            label = f"{preset.label}（免费本地）" if engine == "ollama" else preset.label
            self.engine_combo.addItem(label, engine)
        target_form.addRow("翻译引擎", self.engine_combo)

        self.url_label = QLabel("Ollama 地址")
        self.url_edit = QLineEdit()
        target_form.addRow(self.url_label, self.url_edit)

        self.key_label = QLabel("API Key")
        self.key_edit = QLineEdit()
        self.key_edit.setEchoMode(QLineEdit.EchoMode.Password)
        self.key_edit.setPlaceholderText("填写 API Key，或留空读取环境变量")
        target_form.addRow(self.key_label, self.key_edit)

        model_row = QWidget()
        model_layout = QHBoxLayout(model_row)
        model_layout.setContentsMargins(0, 0, 0, 0)
        model_layout.setSpacing(6)
        self.model_combo = QComboBox()
        self.model_combo.setEditable(True)
        self.model_combo.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
        self.models_btn = QPushButton("获取模型")
        self.models_btn.setFixedWidth(76)
        model_layout.addWidget(self.model_combo, 1)
        model_layout.addWidget(self.models_btn)
        target_form.addRow("模型", model_row)

        self.thinking_combo = QComboBox()
        self.thinking_combo.addItem("关闭：最快，适合实时字幕（推荐）", "off")
        self.thinking_combo.addItem("自动：默认关闭，语言校验失败时再开思考", "auto")
        self.thinking_combo.addItem("开启：更准确但更慢，适合质量优先", "on")
        self.thinking_combo.setToolTip(
            "控制支持深度思考的模型：DeepSeek / Qwen / OpenAI 推理模型默认关闭思考以降低延迟；"
            "Claude 默认不开启扩展思考。选择「自动」时仅在译文语言校验失败后才尝试开启。"
        )
        target_form.addRow("深度思考", self.thinking_combo)
        root.addWidget(ai_group)

        # ---- 机器翻译 API 设置（API / 混合通道使用）
        api_group = QGroupBox("机器翻译 API 设置")
        self.api_group = api_group
        self._api_form = QFormLayout(api_group)
        self._api_form.setLabelAlignment(Qt.AlignmentFlag.AlignRight)
        self._api_form.setHorizontalSpacing(10)
        self._api_form.setVerticalSpacing(8)

        self.api_provider_combo = QComboBox()
        for provider in API_PROVIDER_ORDER:
            self.api_provider_combo.addItem(API_PROVIDER_PRESETS[provider].label, provider)
        self._api_form.addRow("服务商", self.api_provider_combo)

        self.api_id_label = QLabel("SecretId")
        self.api_id_edit = QLineEdit()
        self._api_form.addRow(self.api_id_label, self.api_id_edit)

        self.api_key_label = QLabel("SecretKey")
        self.api_key_edit = QLineEdit()
        self.api_key_edit.setEchoMode(QLineEdit.EchoMode.Password)
        self._api_form.addRow(self.api_key_label, self.api_key_edit)

        self.region_label = QLabel("Region")
        self.region_edit = QLineEdit()
        self.region_edit.setPlaceholderText("ap-guangzhou")
        self._api_form.addRow(self.region_label, self.region_edit)

        self.api_qps_slider, self.api_qps_label = self._slider_row(
            self._api_form, "API QPS", 1, 20, 5, " 次/秒"
        )
        self.api_hint_label = QLabel("")
        self.api_hint_label.setObjectName("subtitleLabel")
        self.api_hint_label.setWordWrap(True)
        self._api_form.addRow("", self.api_hint_label)
        root.addWidget(api_group)

        # ---- 混合路由（仅混合通道使用）
        hybrid_group = QGroupBox("混合路由")
        self.hybrid_group = hybrid_group
        hybrid_form = QFormLayout(hybrid_group)
        hybrid_form.setLabelAlignment(Qt.AlignmentFlag.AlignRight)
        hybrid_form.setHorizontalSpacing(10)
        hybrid_form.setVerticalSpacing(8)

        self.hybrid_route_combo = QComboBox()
        self.hybrid_route_combo.addItem("短句走翻译 API，长句走 AI（推荐：短句稳、长句懂上下文）", "api")
        self.hybrid_route_combo.addItem("短句走 AI，长句走翻译 API（长句更快）", "ai")
        hybrid_form.addRow("路由方向", self.hybrid_route_combo)
        self.hybrid_threshold_slider, self.hybrid_threshold_label = self._slider_row(
            hybrid_form, "长度阈值", 4, 200, 24, " 字符", step=2
        )
        hybrid_hint = QLabel("不超过阈值的文本走「短句通道」，超过阈值的走另一通道；任一通道失败会自动回退到另一通道。")
        hybrid_hint.setObjectName("subtitleLabel")
        hybrid_hint.setWordWrap(True)
        hybrid_form.addRow("", hybrid_hint)
        root.addWidget(hybrid_group)

        # ---- 缓存与上下文
        cache_group = QGroupBox("缓存与上下文")
        self._cache_form = QFormLayout(cache_group)
        self._cache_form.setLabelAlignment(Qt.AlignmentFlag.AlignRight)
        self._cache_form.setHorizontalSpacing(10)
        self._cache_form.setVerticalSpacing(8)

        self.term_cache_check = QCheckBox("启用常用短句/术语小缓存（后台异步写入，同模型重启后复用）")
        self.term_cache_check.setToolTip(
            "人名、菜单项、问候语、日常短语等短文本（≤4 词且 ≤32 字符）译一次后由后台线程保存到当前缓存档案"
            "（profiles/<档案名>.json）；较长句子需要同一运行内重复出现至少 2 次才写入，避免只出现一次的台词被缓存；"
            "再次出现时直接命中缓存，不再请求翻译 API / LLM；缓存按通道/模型隔离，避免弱模型错译污染强模型；"
            "句子中出现已缓存术语时会作为术语参考交给 AI 保持译名一致。发现错译可点下方「查看/编辑」修改或清空缓存。"
        )
        self._cache_form.addRow("常用句缓存", self.term_cache_check)

        profile_row = QWidget()
        profile_layout = QHBoxLayout(profile_row)
        profile_layout.setContentsMargins(0, 0, 0, 0)
        profile_layout.setSpacing(6)
        self.profile_combo = QComboBox()
        self.profile_combo.setToolTip(
            "每款游戏一个独立缓存档案（profiles/<档案名>.json）：术语/人名/常用句互不干扰，可单独备份或删除。"
            "启动字幕前在这里选择对应游戏的档案；新建后会自动切换到新档案。"
        )
        self.new_profile_btn = QPushButton("新建")
        self.new_profile_btn.setFixedWidth(56)
        self.new_profile_btn.setToolTip("为一款新游戏新建空缓存档案并切换过去。")
        self.rename_profile_btn = QPushButton("重命名")
        self.rename_profile_btn.setFixedWidth(68)
        self.rename_profile_btn.setToolTip("重命名当前缓存档案（默认档案不能重命名）。")
        self.delete_profile_btn = QPushButton("删除")
        self.delete_profile_btn.setFixedWidth(56)
        self.delete_profile_btn.setToolTip("删除当前缓存档案（默认档案不能删除）。")
        profile_layout.addWidget(self.profile_combo, 1)
        profile_layout.addWidget(self.new_profile_btn)
        profile_layout.addWidget(self.rename_profile_btn)
        profile_layout.addWidget(self.delete_profile_btn)
        self._cache_form.addRow("缓存档案", profile_row)

        cache_status_row = QWidget()
        cache_status_layout = QHBoxLayout(cache_status_row)
        cache_status_layout.setContentsMargins(0, 0, 0, 0)
        cache_status_layout.setSpacing(6)
        self.term_cache_label = QLabel("已缓存 0 条")
        self.term_cache_label.setObjectName("subtitleLabel")
        self.global_cache_btn = QPushButton("全局词条")
        self.global_cache_btn.setFixedWidth(104)
        self.global_cache_btn.setToolTip(
            "查看/手动添加/修改/删除全局词条（global_cache.json，按语言对保存，所有游戏档案共用）。"
            "程序与 AI 不会自动修改全局词条；查询时全局优先于当前档案缓存，"
            "冲突以全局为准，全局命中不会写回当前档案。"
        )
        self.view_term_cache_btn = QPushButton("查看/编辑")
        self.view_term_cache_btn.setFixedWidth(84)
        self.view_term_cache_btn.setToolTip("查看缓存内容，修改译文，勾选锁定条目或新增自定义条目。")
        self.clear_term_cache_btn = QPushButton("清空缓存")
        self.clear_term_cache_btn.setFixedWidth(76)
        self.clear_term_cache_btn.setToolTip("清空未锁定的缓存条目；已勾选「锁定」的条目和全局词条都会保留。")
        cache_status_layout.addWidget(self.term_cache_label, 1)
        cache_status_layout.addWidget(self.global_cache_btn)
        cache_status_layout.addWidget(self.view_term_cache_btn)
        cache_status_layout.addWidget(self.clear_term_cache_btn)
        self._cache_form.addRow("", cache_status_row)

        self.term_cache_max_slider, self.term_cache_max_label = self._slider_row(
            self._cache_form, "缓存上限", 20, 2000, 300, " 条", step=20
        )
        self.term_cache_max_slider.setToolTip(
            "只限制未锁定条目的数量，超出后按 LRU 淘汰最久未使用的未锁定条目；"
            "锁定条目不计入上限，也不会被自动清理。默认 300 条足够日常使用，不会拖慢程序。"
        )

        self.context_check = QCheckBox("启用上下文翻译（仅 AI 通道：结合最近几句对话按语境翻译）")
        self.context_check.setToolTip(
            "开启后会把最近几轮原文和译文一起交给 AI 模型，帮助理解代词、语气和剧情上下文；"
            "关闭则每次只发送当前这一句，速度最快、token 最省。机器翻译 API 不支持上下文。"
        )
        self._cache_form.addRow("上下文", self.context_check)
        self.context_turns_slider, self.context_turns_label = self._slider_row(
            self._cache_form, "上下文轮数", 1, 8, 3, " 轮"
        )
        self._context_turns_row = self.context_turns_slider.parentWidget()
        cache_hint = QLabel(
            "每个游戏一个缓存档案（profiles/<档案名>.json），切换后立即加载对应档案；"
            "短词/人名/问候语/日常短语首次出现即缓存，较长句子需在同一运行内重复出现 2 次才写入，避免一次性台词被缓存。"
            "缓存由后台线程异步写入，按通道/模型隔离；超出上限按 LRU 淘汰未锁定条目，"
            "在「查看/编辑」里勾选「锁定」的条目不会被自动清理；「清空缓存」只清未锁定条目。"
            "全局词条（global_cache.json）由你手动维护、所有档案共用，程序/LLM 不会自动修改；"
            "查询顺序：内存整句缓存 → 全局词条 → 当前档案缓存 → AI/翻译API，冲突以全局为准。"
            "上下文仅对 AI 通道生效（混合通道中走 AI 的句子生效），关闭后每次只翻译当前句。"
        )
        cache_hint.setObjectName("subtitleLabel")
        cache_hint.setWordWrap(True)
        self._cache_form.addRow("", cache_hint)
        root.addWidget(cache_group)

        # ---- 字幕与性能
        perf_group = QGroupBox("字幕识别与性能")
        perf_form = QFormLayout(perf_group)
        perf_form.setLabelAlignment(Qt.AlignmentFlag.AlignRight)
        perf_form.setHorizontalSpacing(10)
        perf_form.setVerticalSpacing(8)

        lang_row = QWidget()
        lang_layout = QHBoxLayout(lang_row)
        lang_layout.setContentsMargins(0, 0, 0, 0)
        lang_layout.setSpacing(6)
        self.source_combo = QComboBox()
        self.target_combo = QComboBox()
        for code, name in LANGUAGE_CHOICES:
            self.source_combo.addItem(f"{name}（{code}）", code)
            self.target_combo.addItem(f"{name}（{code}）", code)
        lang_layout.addWidget(QLabel("源"))
        lang_layout.addWidget(self.source_combo, 1)
        lang_layout.addWidget(QLabel("→"))
        lang_layout.addWidget(self.target_combo, 1)
        perf_form.addRow("语言", lang_row)

        self.scan_combo = QComboBox()
        self.scan_combo.addItem("全屏：扫描画面所有文本（推荐）", "full")
        self.scan_combo.addItem("仅底部字幕区（省 CPU，可选）", "bottom")
        perf_form.addRow("扫描范围", self.scan_combo)
        self.band_slider, self.band_label = self._slider_row(perf_form, "底部占比", 8, 60, 32, "%")
        self._band_row = self.band_slider.parentWidget()
        self._band_form_label = perf_form.labelForField(self._band_row)
        self.interval_slider, self.interval_label = self._slider_row(perf_form, "扫描间隔", 120, 1000, 280, " ms", step=20)

        self.gpu_combo = QComboBox()
        self.gpu_combo.addItem("自动（占用约 1~2GB 显存）", -1)
        self.gpu_combo.addItem("仅 CPU（不占显存，速度慢一些）", 0)
        perf_form.addRow("推理设备", self.gpu_combo)

        self.ctx_combo = QComboBox()
        for value in (512, 1024, 2048):
            self.ctx_combo.addItem(f"{value} tokens", value)
        perf_form.addRow("模型上下文长度", self.ctx_combo)
        root.addWidget(perf_group)

        # ---- 字幕样式
        style_group = QGroupBox("字幕样式")
        style_form = QFormLayout(style_group)
        style_form.setLabelAlignment(Qt.AlignmentFlag.AlignRight)
        style_form.setHorizontalSpacing(10)
        style_form.setVerticalSpacing(8)
        self.mode_combo = QComboBox()
        self.mode_combo.addItem("双语：保留英文原文，中文显示在旁边", "bilingual")
        self.mode_combo.addItem("覆盖：仅中文盖住原字幕", "replace")
        style_form.addRow("字幕模式", self.mode_combo)
        self.font_slider, self.font_label = self._slider_row(style_form, "字号", 0, 48, 0, "（0=自动）")
        self.opacity_slider, self.opacity_label = self._slider_row(style_form, "背景不透明度", 0, 100, 78, "%")
        self.margin_slider, self.margin_label = self._slider_row(style_form, "底部边距", 0, 25, 6, "%")
        root.addWidget(style_group)

        # ---- 操作按钮
        button_row = QHBoxLayout()
        self.start_btn = QPushButton("开始字幕 (F8)")
        self.start_btn.setObjectName("startButton")
        self.start_btn.setMinimumHeight(38)
        self.test_btn = QPushButton("测试翻译")
        self.test_btn.setMinimumHeight(38)
        self.minimize_check = QCheckBox("启动后最小化到任务栏")
        self.minimize_check.setChecked(True)
        button_row.addWidget(self.start_btn, 1)
        button_row.addWidget(self.test_btn)
        root.addLayout(button_row)
        root.addWidget(self.minimize_check)

        # ---- 状态
        self.status_label = QLabel("未开始")
        self.status_label.setObjectName("statusLabel")
        root.addWidget(self.status_label)
        self.detail_label = QLabel("选择游戏窗口后点「开始字幕」，切到游戏按 F8 可随时开关。")
        self.detail_label.setObjectName("detailLabel")
        self.detail_label.setWordWrap(True)
        root.addWidget(self.detail_label)
        self.preview_label = QLabel("")
        self.preview_label.setObjectName("previewLabel")
        self.preview_label.setWordWrap(True)
        self.preview_label.setMinimumHeight(54)
        root.addWidget(self.preview_label)
        root.addStretch(1)

    def _slider_row(self, form: QFormLayout, label: str, minimum: int, maximum: int, value: int, suffix: str, step: int = 1):
        row = QWidget()
        layout = QHBoxLayout(row)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(8)
        slider = QSlider(Qt.Orientation.Horizontal)
        slider.setRange(minimum, maximum)
        slider.setSingleStep(step)
        slider.setPageStep(step * 5)
        slider.setValue(value)
        value_label = QLabel("")
        value_label.setMinimumWidth(74)
        value_label.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        layout.addWidget(slider, 1)
        layout.addWidget(value_label)

        def update_label(v: int) -> None:
            if label == "字号":
                value_label.setText("自动" if v <= 0 else f"{v} px")
            elif label == "扫描间隔":
                value_label.setText(f"{v} ms")
            else:
                value_label.setText(f"{v}{suffix}")

        slider.valueChanged.connect(update_label)
        update_label(value)
        form.addRow(label, row)
        return slider, value_label

    # ------------------------------------------------------------------ 信号与配置
    def _register_signals(self) -> None:
        self.start_btn.clicked.connect(self._toggle)
        self.test_btn.clicked.connect(self._test_translate)
        self.refresh_windows_btn.clicked.connect(self.refresh_windows)
        self.models_btn.clicked.connect(self._refresh_models)
        self.engine_combo.currentIndexChanged.connect(self._on_engine_changed)
        self.channel_combo.currentIndexChanged.connect(self._on_channel_changed)
        self.api_provider_combo.currentIndexChanged.connect(self._on_api_provider_changed)
        self.hybrid_route_combo.currentIndexChanged.connect(self._on_style_changed)
        self.term_cache_check.toggled.connect(self._on_term_cache_toggled)
        self.context_check.toggled.connect(self._on_context_toggled)
        self.clear_term_cache_btn.clicked.connect(self._clear_term_cache)
        self.global_cache_btn.clicked.connect(self._open_global_cache_dialog)
        self.view_term_cache_btn.clicked.connect(self._open_term_cache_dialog)
        self.profile_combo.currentIndexChanged.connect(self._on_profile_changed)
        self.new_profile_btn.clicked.connect(self._new_profile)
        self.rename_profile_btn.clicked.connect(self._rename_profile)
        self.delete_profile_btn.clicked.connect(self._delete_profile)
        self.term_cache_max_slider.valueChanged.connect(self._on_term_cache_limit_changed)
        self.mode_combo.currentIndexChanged.connect(self._on_style_changed)
        self.scan_combo.currentIndexChanged.connect(self._on_style_changed)
        self.thinking_combo.currentIndexChanged.connect(self._on_style_changed)
        self.test_finished.connect(self._on_test_finished)
        self.models_fetched.connect(self._on_models_fetched)
        self.windows_refreshed.connect(self._on_windows_refreshed)
        for slider in (
            self.band_slider,
            self.interval_slider,
            self.font_slider,
            self.opacity_slider,
            self.margin_slider,
            self.api_qps_slider,
            self.hybrid_threshold_slider,
            self.context_turns_slider,
        ):
            slider.valueChanged.connect(self._on_style_changed)
        self.gpu_combo.currentIndexChanged.connect(self._on_style_changed)
        self.ctx_combo.currentIndexChanged.connect(self._on_style_changed)
        self.source_combo.currentIndexChanged.connect(self._on_style_changed)
        self.target_combo.currentIndexChanged.connect(self._on_style_changed)
        self.model_combo.currentTextChanged.connect(self._on_style_changed)
        self.url_edit.editingFinished.connect(self._on_style_changed)
        self.key_edit.editingFinished.connect(self._on_style_changed)
        self.api_id_edit.editingFinished.connect(self._on_style_changed)
        self.api_key_edit.editingFinished.connect(self._on_style_changed)
        self.region_edit.editingFinished.connect(self._on_style_changed)
        self.window_combo.currentIndexChanged.connect(self._on_style_changed)

    def _load_config_to_ui(self) -> None:
        self._loading = True
        try:
            self._load_config_to_ui_inner()
        finally:
            self._loading = False

    def _load_config_to_ui_inner(self) -> None:
        cfg = self.config
        self._set_combo_data(self.channel_combo, cfg.channel_mode)
        self._set_combo_data(self.api_provider_combo, cfg.api_provider)
        self._set_combo_data(self.hybrid_route_combo, cfg.hybrid_short_route)
        self._set_combo_data(self.engine_combo, cfg.engine)
        self._set_combo_data(self.thinking_combo, cfg.thinking_mode)
        self._set_combo_data(self.mode_combo, cfg.subtitle_mode)
        self._set_combo_data(self.scan_combo, cfg.scan_mode)
        self._set_combo_data(self.source_combo, cfg.source_language)
        self._set_combo_data(self.target_combo, cfg.target_language)
        self._set_combo_data(self.gpu_combo, cfg.num_gpu if cfg.num_gpu in (-1, 0) else -1)
        if self.ctx_combo.findData(cfg.num_ctx) < 0:
            self.ctx_combo.addItem(f"{cfg.num_ctx} tokens", cfg.num_ctx)
        self._set_combo_data(self.ctx_combo, cfg.num_ctx)
        self.band_slider.setValue(int(round(cfg.band_ratio * 100)))
        self.interval_slider.setValue(int(cfg.interval_ms))
        self.font_slider.setValue(int(cfg.font_size))
        self.opacity_slider.setValue(int(cfg.bg_opacity))
        self.margin_slider.setValue(int(round(cfg.bottom_margin * 100)))
        self.api_qps_slider.setValue(int(round(cfg.api_qps)))
        self.hybrid_threshold_slider.setValue(int(cfg.hybrid_threshold))
        self.term_cache_check.setChecked(bool(cfg.term_cache_enabled))
        self.term_cache_max_slider.setValue(int(cfg.term_cache_max_entries))
        self._refresh_profile_combo(select=cfg.cache_profile)
        self.context_check.setChecked(bool(cfg.context_enabled))
        self.context_turns_slider.setValue(int(cfg.context_turns))
        if str(cfg.api_provider or "tencent") == "baidu":
            self.api_id_edit.setText(str(cfg.baidu_app_id or ""))
            self.api_key_edit.setText(str(cfg.baidu_api_key or ""))
        else:
            self.api_id_edit.setText(str(cfg.tencent_secret_id or ""))
            self.api_key_edit.setText(str(cfg.tencent_secret_key or ""))
        self.region_edit.setText(str(cfg.tencent_region or "ap-guangzhou"))
        engine = str(cfg.engine or "ollama")
        preset = provider_preset(engine)
        if engine == "ollama":
            self.url_edit.setText(cfg.ollama_url or preset.default_base_url)
        else:
            self.url_edit.setText(cfg.openai_base_url or preset.default_base_url)
        configured_key = str(cfg.openai_api_key or "").strip()
        if configured_key.casefold() in {"ollama", "local"}:
            configured_key = ""
        self.key_edit.setText(configured_key)
        self._populate_model_choices(engine, cfg.model or preset.default_model)
        self._sync_engine_fields()
        self._sync_api_fields()
        self._sync_channel_fields()
        self._sync_scan_fields()
        self._sync_term_cache_fields()
        self.overlay.apply_style(
            mode=cfg.subtitle_mode,
            font_size=cfg.font_size,
            bg_opacity=cfg.bg_opacity,
            bottom_margin=cfg.bottom_margin,
            max_width_ratio=cfg.max_width_ratio,
        )
        self.refresh_windows()
        self._update_detail("选择游戏窗口后点「开始字幕」，切到游戏按 F8 可随时开关。")

    @staticmethod
    def _set_combo_data(combo: QComboBox, value) -> None:
        index = combo.findData(value)
        if index >= 0:
            combo.setCurrentIndex(index)

    def _populate_model_choices(self, engine: str, current_model: str = "") -> None:
        """按当前引擎填充推荐模型，并保留用户已填写的自定义模型名。"""
        preset = provider_preset(engine)
        current = str(current_model or "").strip()
        models = list(preset.suggested_models)
        if current and current not in models:
            models.insert(0, current)
        self.model_combo.blockSignals(True)
        self.model_combo.clear()
        self.model_combo.addItems(models)
        if current:
            self.model_combo.setCurrentText(current)
        elif models:
            self.model_combo.setCurrentText(models[0])
        self.model_combo.blockSignals(False)

    def _sync_scan_fields(self) -> None:
        """全屏模式隐藏“底部占比”，避免误以为只扫描底部。"""
        full = str(self.scan_combo.currentData() or "full") == "full"
        if getattr(self, "_band_row", None) is not None:
            self._band_row.setVisible(not full)
        if getattr(self, "_band_form_label", None) is not None:
            self._band_form_label.setVisible(not full)

    def _sync_engine_fields(self) -> None:
        engine = str(self.engine_combo.currentData() or "ollama")
        preset = provider_preset(engine)
        if engine == "ollama":
            self.url_label.setText("Ollama 地址")
            self.key_label.setVisible(False)
            self.key_edit.setVisible(False)
            self.thinking_combo.setEnabled(True)
        else:
            self.url_label.setText("Base URL")
            self.key_label.setVisible(True)
            self.key_edit.setVisible(True)
            env_hint = " / ".join(preset.env_vars)
            self.key_edit.setPlaceholderText(
                f"填写 API Key，或留空读取环境变量 {env_hint}" if env_hint else "填写 API Key"
            )
            self.thinking_combo.setEnabled(True)

    def _on_engine_changed(self, *_args) -> None:
        engine = str(self.engine_combo.currentData() or "ollama")
        preset = provider_preset(engine)
        if not getattr(self, "_loading", False):
            self.url_edit.setText(preset.default_base_url)
            key_text = self.key_edit.text().strip()
            if key_text.casefold() in {"ollama", "local"}:
                self.key_edit.setText("")
            self._populate_model_choices(engine, preset.default_model)
        self._sync_engine_fields()
        self._save_from_ui()

    def _sync_api_fields(self) -> None:
        """按当前机器翻译服务商切换凭证字段文案、环境变量提示与 Region 行。"""
        provider = str(self.api_provider_combo.currentData() or "tencent")
        preset = api_provider_preset(provider)
        self.api_id_label.setText(preset.id_label)
        self.api_key_label.setText(preset.key_label)
        self.api_id_edit.setPlaceholderText(
            f"填写 {preset.id_label}，或留空读取环境变量 {' / '.join(preset.env_vars_id)}"
        )
        self.api_key_edit.setPlaceholderText(
            f"填写 {preset.key_label}，或留空读取环境变量 {' / '.join(preset.env_vars_key)}"
        )
        self.api_hint_label.setText(preset.free_hint)
        self._api_form.setRowVisible(self.region_edit, provider == "tencent")

    def _sync_channel_fields(self) -> None:
        """按当前翻译通道显示/隐藏 AI、机器翻译 API 与混合路由设置。"""
        channel = str(self.channel_combo.currentData() or "ai")
        use_ai = channel in {"ai", "hybrid"}
        use_api = channel in {"api", "hybrid"}
        self.ai_group.setVisible(use_ai)
        self.api_group.setVisible(use_api)
        self.hybrid_group.setVisible(channel == "hybrid")
        self.models_btn.setVisible(use_ai)
        self._sync_context_fields()

    def _sync_context_fields(self) -> None:
        """上下文翻译只对 AI 通道生效；关闭上下文时隐藏轮数设置。"""
        channel = str(self.channel_combo.currentData() or "ai")
        use_ai = channel in {"ai", "hybrid"}
        self.context_check.setEnabled(use_ai)
        self._cache_form.setRowVisible(
            self._context_turns_row, use_ai and self.context_check.isChecked()
        )

    def _sync_term_cache_fields(self) -> None:
        count = len(self.term_cache)
        pinned = self.term_cache.pinned_count()
        legacy = self.term_cache.legacy_count()
        if pinned:
            self.term_cache_label.setText(f"已缓存 {count} 条（锁定 {pinned}）")
        else:
            self.term_cache_label.setText(f"已缓存 {count} 条常用句/术语")
        if legacy:
            self.term_cache_label.setText(
                f"{self.term_cache_label.text()} · 旧格式 {legacy} 条（不生效）"
            )
        self.clear_term_cache_btn.setEnabled(
            not self._running and count - pinned > 0 and self.term_cache_check.isChecked()
        )
        self.view_term_cache_btn.setEnabled(True)
        editable = not self._running and self._cache_profile != DEFAULT_PROFILE
        self.rename_profile_btn.setEnabled(editable)
        self.delete_profile_btn.setEnabled(editable)
        self._sync_global_cache_fields()

    def _current_language_scope(self) -> str:
        source = "en"
        target = "zh-CN"
        if hasattr(self, "source_combo") and hasattr(self, "target_combo"):
            source = str(self.source_combo.currentData() or self.config.source_language or "en")
            target = str(self.target_combo.currentData() or self.config.target_language or "zh-CN")
        else:
            source = str(self.config.source_language or "en")
            target = str(self.config.target_language or "zh-CN")
        return language_scope(source, target)

    def _sync_global_cache_fields(self) -> None:
        scope = self._current_language_scope()
        scope_count = self.global_cache.count_scope(scope)
        total = self.global_cache.count()
        self.global_cache_btn.setText(f"全局词条({scope_count})")
        self.global_cache_btn.setToolTip(
            f"当前语言对 {_format_language_scope(scope)} 的全局词条 {scope_count} 条（文件内全部 {total} 条）；"
            f"文件：{self.global_cache.path}。\n"
            "全局词条由你手动添加/修改/删除，所有游戏档案共用；程序与 AI 不会自动修改。"
            "查询顺序：内存整句缓存 → 全局词条 → 当前档案缓存 → AI/翻译API；冲突以全局为准，命中不回写当前档案。"
        )

    def _on_term_cache_toggled(self, *_args) -> None:
        self._sync_term_cache_fields()
        self._on_style_changed()

    def _on_context_toggled(self, *_args) -> None:
        self._sync_context_fields()
        self._on_style_changed()

    def _on_term_cache_limit_changed(self, value: int) -> None:
        if getattr(self, "_loading", False):
            return
        self.term_cache.set_max_size(int(value))
        self._sync_term_cache_fields()
        self._on_style_changed()

    def _clear_term_cache(self) -> None:
        self.term_cache.clear()
        kept = len(self.term_cache)
        self.cache.clear()
        self._sync_term_cache_fields()
        if kept:
            self._update_detail(f"已清空未锁定缓存，保留 {kept} 条锁定条目。")
        else:
            self._update_detail("常用句缓存已清空。")

    def _on_term_cache_edited(self) -> None:
        # 修改/删除缓存后清空内存中的整句 LRU，避免继续返回旧译文
        self.cache.clear()
        self._sync_term_cache_fields()
        self._update_detail("常用句缓存已更新，后续翻译会使用修改后的译文。")

    def _on_global_cache_edited(self) -> None:
        # 全局词条改动后清空内存整句 LRU，让新词条立即生效（不触碰当前档案文件）
        self.cache.clear()
        self._sync_term_cache_fields()
        self._update_detail("全局词条已更新并立即生效（全局优先于当前档案缓存）。")

    def _open_global_cache_dialog(self) -> None:
        if self.global_cache.reload_if_changed():
            self.cache.clear()
            self._sync_term_cache_fields()
        dialog = GlobalCacheDialog(
            self.global_cache,
            self._current_language_scope(),
            on_changed=self._on_global_cache_edited,
            parent=self,
        )
        dialog.exec()
        self._sync_term_cache_fields()

    def _open_term_cache_dialog(self) -> None:
        # 打开前先同步磁盘上的外部修改（例如手动编辑 term_cache.json）
        if self.term_cache.reload_if_changed():
            self.cache.clear()
            self._sync_term_cache_fields()
        try:
            current_prefix = term_cache_prefix(self._collect_config())
        except Exception:  # noqa: BLE001
            current_prefix = term_cache_prefix(self.config)
        dialog = TermCacheDialog(
            self.term_cache,
            current_prefix,
            on_changed=self._on_term_cache_edited,
            parent=self,
            global_cache=self.global_cache,
            global_scope=self._current_language_scope(),
            on_global_changed=self._on_global_cache_edited,
        )
        dialog.exec()
        self._sync_term_cache_fields()

    # ------------------------------------------------------------------ 缓存档案（每款游戏一个）
    @staticmethod
    def _normalize_profile(name: str) -> str:
        return sanitize_profile_name(name) or DEFAULT_PROFILE

    def _refresh_profile_combo(self, select: str | None = None) -> None:
        names = list_profiles()
        target = self._normalize_profile(
            select if select is not None else self.config.cache_profile
        )
        if target not in names:
            target = DEFAULT_PROFILE
        self.profile_combo.blockSignals(True)
        self.profile_combo.clear()
        for name in names:
            label = "默认档案（default）" if name == DEFAULT_PROFILE else name
            self.profile_combo.addItem(label, name)
        index = self.profile_combo.findData(target)
        self.profile_combo.setCurrentIndex(index if index >= 0 else 0)
        self.profile_combo.blockSignals(False)
        self._cache_profile = target
        self.profile_combo.setToolTip(
            f"当前档案文件：{profile_path(target)}。\n"
            "每款游戏一个独立缓存档案（profiles/<档案名>.json），术语/人名/常用句互不干扰；"
            "启动字幕前选择对应游戏的档案，新建后会自动切换到新档案。"
        )
        self.rename_profile_btn.setEnabled(target != DEFAULT_PROFILE)
        self.delete_profile_btn.setEnabled(target != DEFAULT_PROFILE)

    def _switch_profile(self, name: str, *, save: bool = True) -> None:
        safe = self._normalize_profile(name)
        target = profile_path(safe)
        if not target.exists():
            safe = DEFAULT_PROFILE
            target = profile_path(safe)
        if self.term_cache.path != target:
            self.term_cache.switch_path(target)
            self.cache.clear()
        if self.config.cache_profile != safe:
            self.config.cache_profile = safe
            if save:
                self.config.save()
        self._cache_profile = safe
        self.profile_combo.setToolTip(
            f"当前档案文件：{target}。\n"
            "每款游戏一个独立缓存档案（profiles/<档案名>.json），术语/人名/常用句互不干扰；"
            "新建后会自动切换到新档案。"
        )
        self.rename_profile_btn.setEnabled(safe != DEFAULT_PROFILE)
        self.delete_profile_btn.setEnabled(safe != DEFAULT_PROFILE)
        self._sync_term_cache_fields()

    def _on_profile_changed(self, *_args) -> None:
        if getattr(self, "_loading", False):
            return
        name = str(self.profile_combo.currentData() or DEFAULT_PROFILE)
        self._switch_profile(name)
        self._update_detail(f"已切换到缓存档案「{self._cache_profile}」，整句缓存已清空，修改立即生效。")

    def _suggest_profile_name(self) -> str:
        title = str(self.window_combo.currentText() or "").strip() if hasattr(self, "window_combo") else ""
        if not title or title.startswith("请选择"):
            return ""
        title = re.sub(r"\s*\[\d+×\d+\]\s*$", "", title)
        if " - " in title:
            head = title.split(" - ", 1)[0].strip()
            if head:
                title = head
        return sanitize_profile_name(title)[:24].strip()

    def _new_profile(self) -> None:
        suggestion = self._suggest_profile_name()
        name, ok = QInputDialog.getText(
            self,
            "新建缓存档案",
            "为这款游戏起一个档案名（独立保存常用句/术语缓存）：",
            text=suggestion,
        )
        if not ok:
            return
        try:
            created = create_profile(name)
        except (ValueError, FileExistsError, OSError) as exc:
            QMessageBox.warning(self, "新建缓存档案", str(exc))
            return
        self._refresh_profile_combo(select=created)
        self._switch_profile(created)
        self._update_detail(f"已新建并切换到缓存档案「{created}」（profiles/{created}.json）。")

    def _rename_profile(self) -> None:
        current = self._cache_profile
        if current == DEFAULT_PROFILE:
            QMessageBox.information(
                self, "重命名缓存档案", "默认档案不能重命名；可以点「新建」为这款游戏建一个独立档案。"
            )
            return
        name, ok = QInputDialog.getText(self, "重命名缓存档案", "新的档案名：", text=current)
        if not ok:
            return
        try:
            renamed = rename_profile(current, name)
        except (ValueError, FileExistsError, FileNotFoundError, OSError) as exc:
            QMessageBox.warning(self, "重命名缓存档案", str(exc))
            return
        self._refresh_profile_combo(select=renamed)
        self._switch_profile(renamed)
        self._update_detail(f"已将缓存档案重命名为「{renamed}」。")

    def _delete_profile(self) -> None:
        current = self._cache_profile
        if current == DEFAULT_PROFILE:
            QMessageBox.information(self, "删除缓存档案", "默认档案不能删除。")
            return
        if QMessageBox.question(
            self,
            "删除缓存档案",
            f"确定删除缓存档案「{current}」吗？\n该档案里的常用句/术语缓存会一并删除，且无法恢复。",
        ) != QMessageBox.StandardButton.Yes:
            return
        try:
            delete_profile(current)
        except (ValueError, OSError) as exc:
            QMessageBox.warning(self, "删除缓存档案", str(exc))
            return
        self._refresh_profile_combo(select=DEFAULT_PROFILE)
        self._switch_profile(DEFAULT_PROFILE)
        self._update_detail(f"已删除缓存档案「{current}」，当前使用默认档案。")

    def _on_channel_changed(self, *_args) -> None:
        self._sync_channel_fields()
        self._on_style_changed()

    def _on_api_provider_changed(self, *_args) -> None:
        provider = str(self.api_provider_combo.currentData() or "tencent")
        if not getattr(self, "_loading", False):
            if provider == "baidu":
                self.api_id_edit.setText(str(self.config.baidu_app_id or ""))
                self.api_key_edit.setText(str(self.config.baidu_api_key or ""))
                self.api_qps_slider.setValue(1)
            else:
                self.api_id_edit.setText(str(self.config.tencent_secret_id or ""))
                self.api_key_edit.setText(str(self.config.tencent_secret_key or ""))
                self.api_qps_slider.setValue(5)
        self._sync_api_fields()
        self._save_from_ui()

    def _collect_config(self) -> AppConfig:
        cfg = replace(self.config)
        cfg.window_hwnd = int(self.window_combo.currentData() or 0)
        cfg.window_title = self.window_combo.currentText().strip() if cfg.window_hwnd else ""
        cfg.channel_mode = str(self.channel_combo.currentData() or "ai")
        provider = str(self.api_provider_combo.currentData() or "tencent")
        cfg.api_provider = provider
        cfg.tencent_region = self.region_edit.text().strip() or "ap-guangzhou"
        if provider == "baidu":
            cfg.baidu_app_id = self.api_id_edit.text().strip()
            cfg.baidu_api_key = self.api_key_edit.text().strip()
        else:
            cfg.tencent_secret_id = self.api_id_edit.text().strip()
            cfg.tencent_secret_key = self.api_key_edit.text().strip()
        cfg.api_qps = float(self.api_qps_slider.value())
        cfg.hybrid_threshold = int(self.hybrid_threshold_slider.value())
        cfg.hybrid_short_route = str(self.hybrid_route_combo.currentData() or "api")
        cfg.term_cache_enabled = bool(self.term_cache_check.isChecked())
        cfg.term_cache_max_entries = int(self.term_cache_max_slider.value())
        cfg.cache_profile = str(
            self.profile_combo.currentData() or getattr(self, "_cache_profile", DEFAULT_PROFILE) or DEFAULT_PROFILE
        )
        cfg.context_enabled = bool(self.context_check.isChecked())
        cfg.context_turns = int(self.context_turns_slider.value())
        engine = str(self.engine_combo.currentData() or "ollama")
        cfg.engine = engine
        cfg.subtitle_mode = str(self.mode_combo.currentData() or "bilingual")
        cfg.scan_mode = str(self.scan_combo.currentData() or "full")
        cfg.thinking_mode = str(self.thinking_combo.currentData() or "off")
        url = self.url_edit.text().strip()
        if engine == "ollama":
            cfg.ollama_url = url or cfg.ollama_url
        else:
            cfg.openai_base_url = url or provider_preset(engine).default_base_url
        cfg.openai_api_key = self.key_edit.text().strip()
        cfg.model = self.model_combo.currentText().strip()
        cfg.source_language = str(self.source_combo.currentData() or "en")
        cfg.target_language = str(self.target_combo.currentData() or "zh-CN")
        cfg.band_ratio = self.band_slider.value() / 100.0
        cfg.interval_ms = int(self.interval_slider.value())
        cfg.num_gpu = int(self.gpu_combo.currentData())
        cfg.num_ctx = int(self.ctx_combo.currentData())
        cfg.font_size = int(self.font_slider.value())
        cfg.bg_opacity = int(self.opacity_slider.value())
        cfg.bottom_margin = self.margin_slider.value() / 100.0
        cfg.clamp()
        return cfg

    def _save_from_ui(self) -> None:
        if getattr(self, "_loading", False):
            return
        self.config = self._collect_config()
        self.config.save()

    def _on_style_changed(self, *_args) -> None:
        if getattr(self, "_loading", False):
            return
        cfg = self._collect_config()
        self._sync_scan_fields()
        self.overlay.apply_style(
            mode=cfg.subtitle_mode,
            font_size=cfg.font_size,
            bg_opacity=cfg.bg_opacity,
            bottom_margin=cfg.bottom_margin,
            max_width_ratio=cfg.max_width_ratio,
        )
        self.config = cfg
        self.config.save()
        self._sync_global_cache_fields()

    # ------------------------------------------------------------------ 窗口列表 / 模型列表
    def refresh_windows(self) -> None:
        own = {int(self.winId())} if self.winId() else set()
        items = windows.list_windows(exclude_hwnds=own, exclude_pid=os.getpid())
        self.windows_refreshed.emit(items)

    def _on_windows_refreshed(self, items: list) -> None:
        current = self.window_combo.currentData()
        self.window_combo.blockSignals(True)
        self.window_combo.clear()
        self.window_combo.addItem("请选择目标窗口…", 0)
        for info in items:
            self.window_combo.addItem(f"{info.title}  [{info.width}×{info.height}]", info.hwnd)
        target = current or self.config.window_hwnd
        index = self.window_combo.findData(target)
        if index >= 0:
            self.window_combo.setCurrentIndex(index)
        self.window_combo.blockSignals(False)

    def _refresh_models(self) -> None:
        cfg = self._collect_config()
        self.models_btn.setEnabled(False)
        self.models_btn.setText("获取中…")

        def run() -> None:
            try:
                service = TranslationService(cfg)
                models = service.list_models()
            except Exception:  # noqa: BLE001
                models = []
            self.models_fetched.emit(models)

        threading.Thread(target=run, daemon=True, name="gamesub-models").start()

    def _on_models_fetched(self, models: list) -> None:
        self.models_btn.setEnabled(True)
        self.models_btn.setText("获取模型")
        if not models:
            self._update_detail("获取模型失败：请确认 Ollama 已启动（ollama serve）且地址正确。")
            return
        current = self.model_combo.currentText().strip()
        self.model_combo.blockSignals(True)
        self.model_combo.clear()
        self.model_combo.addItems(models)
        if current and current in models:
            self.model_combo.setCurrentText(current)
        elif current:
            self.model_combo.setCurrentText(current)
        else:
            self.model_combo.setCurrentText(models[0])
        self.model_combo.blockSignals(False)
        self._update_detail(f"发现 {len(models)} 个本地模型：{'、'.join(models[:6])}{' 等' if len(models) > 6 else ''}")

    # ------------------------------------------------------------------ 热键
    def _install_hotkey(self) -> None:
        parsed = windows.parse_hotkey(self.config.hotkey)
        if not parsed:
            return
        modifiers, vk = parsed
        self._hotkey_registered = windows.register_hotkey(int(self.winId()), self._hotkey_id, modifiers, vk)
        if not self._hotkey_registered:
            _logger.warning("全局热键注册失败：%s", self.config.hotkey)

    def nativeEvent(self, event_type, message):  # noqa: N802
        if event_type in (b"windows_generic_MSG", b"windows_dispatcher_MSG"):
            try:
                msg = ctypes.wintypes.MSG.from_address(int(message))
                if msg.message == WM_HOTKEY and int(msg.wParam) == self._hotkey_id:
                    self._toggle()
                    return True, 0
            except Exception:  # noqa: BLE001
                pass
        return super().nativeEvent(event_type, message)

    # ------------------------------------------------------------------ 启动 / 停止
    def _toggle(self) -> None:
        if self._running:
            self._stop()
        else:
            self._start()

    def _set_controls_enabled(self, enabled: bool) -> None:
        for widget in (
            self.window_combo,
            self.refresh_windows_btn,
            self.channel_combo,
            self.api_provider_combo,
            self.api_id_edit,
            self.api_key_edit,
            self.region_edit,
            self.api_qps_slider,
            self.hybrid_route_combo,
            self.hybrid_threshold_slider,
            self.term_cache_check,
            self.term_cache_max_slider,
            self.clear_term_cache_btn,
            self.profile_combo,
            self.new_profile_btn,
            self.rename_profile_btn,
            self.delete_profile_btn,
            self.context_check,
            self.context_turns_slider,
            self.engine_combo,
            self.mode_combo,
            self.url_edit,
            self.key_edit,
            self.model_combo,
            self.models_btn,
            self.source_combo,
            self.target_combo,
            self.scan_combo,
            self.thinking_combo,
            self.gpu_combo,
            self.ctx_combo,
            self.test_btn,
        ):
            widget.setEnabled(enabled)

    @staticmethod
    def _channel_summary(cfg: AppConfig) -> str:
        provider_label = api_provider_preset(cfg.api_provider).label
        if cfg.channel_mode == "api":
            return f"通道 翻译 API（{provider_label}）"
        if cfg.channel_mode == "hybrid":
            route = "短句 API / 长句 AI" if cfg.hybrid_short_route == "api" else "短句 AI / 长句 API"
            return (
                f"通道 混合（{route}，阈值 {cfg.hybrid_threshold} 字符；"
                f"AI {cfg.model}；API {provider_label}）"
            )
        return f"通道 AI 模型 · 模型 {cfg.model}"

    @staticmethod
    def _validate_run_config(cfg: AppConfig) -> str | None:
        """按当前通道检查所需配置，返回错误提示；全部通过返回 None。"""
        channel = str(cfg.channel_mode or "ai")
        if channel in {"ai", "hybrid"}:
            if not cfg.model:
                return "请填写或选择 AI 模型名称。"
            if cfg.engine != "ollama" and provider_preset(cfg.engine).requires_key:
                if not resolve_api_key(cfg.engine, cfg.openai_api_key, cfg.openai_base_url):
                    return missing_key_hint(cfg.engine)
        if channel in {"api", "hybrid"}:
            provider = str(cfg.api_provider or "tencent")
            app_id, secret = resolve_api_credentials(
                provider,
                cfg.baidu_app_id if provider == "baidu" else cfg.tencent_secret_id,
                cfg.baidu_api_key if provider == "baidu" else cfg.tencent_secret_key,
            )
            if not app_id or not secret:
                return missing_api_credentials_hint(provider)
        return None

    def _start(self) -> None:
        cfg = self._collect_config()
        if not cfg.window_hwnd or not windows.is_window(cfg.window_hwnd):
            QMessageBox.warning(self, "GameSub", "请先选择目标游戏窗口（游戏需使用无边框窗口 / 窗口化模式）。")
            return
        problem = self._validate_run_config(cfg)
        if problem:
            QMessageBox.warning(self, "GameSub", problem)
            return
        self.config = cfg
        self.config.save()
        self._active_config = cfg
        self._last_translation = ""
        self._last_payload = None
        self._last_scene_payload = None
        self._last_scene_rect = None
        self.overlay.clear()
        self.overlay.apply_style(
            mode=cfg.subtitle_mode,
            font_size=cfg.font_size,
            bg_opacity=cfg.bg_opacity,
            bottom_margin=cfg.bottom_margin,
            max_width_ratio=cfg.max_width_ratio,
        )
        # 启动时先把覆盖层窗口全部映射为透明小窗：播放中只更新文字与位置，
        # 不再显示/隐藏窗口，避免无边框全屏游戏因窗口合成切换整屏闪白。
        if self._overlay_enabled:
            self.overlay.prepare()

        worker = PipelineWorker(
            cfg,
            cache=self.cache,
            term_cache=self.term_cache,
            global_cache=self.global_cache,
        )
        worker.subtitle_ready.connect(self._on_subtitle_ready)
        worker.subtitle_cleared.connect(self._on_subtitle_cleared)
        worker.status_changed.connect(self._on_status_changed)
        worker.error_occurred.connect(self._on_error)
        worker.finished.connect(self._on_worker_finished)
        self.worker = worker
        self._running = True
        self.start_btn.setText("停止字幕 (F8)")
        self.start_btn.setProperty("running", True)
        self.start_btn.style().unpolish(self.start_btn)
        self.start_btn.style().polish(self.start_btn)
        self._set_controls_enabled(False)
        self.preview_label.setText("")
        self._update_detail("正在启动…")
        worker.start()
        if self.minimize_check.isChecked():
            QTimer.singleShot(300, self.showMinimized)

    def _stop(self) -> None:
        worker = self.worker
        if worker is not None:
            worker.stop()
            if not worker.wait(4000):
                _logger.warning("后台线程未在 4 秒内退出")
        self._cleanup_worker_state()

    def _cleanup_worker_state(self) -> None:
        self.worker = None
        self._running = False
        self._last_scene_payload = None
        self._last_scene_rect = None
        self.overlay.clear()
        self.overlay.set_target_rect(None)
        self.start_btn.setText("开始字幕 (F8)")
        self.start_btn.setProperty("running", False)
        self.start_btn.style().unpolish(self.start_btn)
        self.start_btn.style().polish(self.start_btn)
        self._set_controls_enabled(True)
        self._sync_channel_fields()
        self._sync_term_cache_fields()
        self._set_status("已停止")
        if self.isMinimized():
            self.showNormal()
            self.raise_()
            self.activateWindow()

    def _on_worker_finished(self) -> None:
        if self.worker is not None:
            self._cleanup_worker_state()

    # ------------------------------------------------------------------ 流水线回调
    def _on_status_changed(self, text: str) -> None:
        self._set_status(text)

    def _on_subtitle_ready(self, payload) -> None:
        if not isinstance(payload, dict):
            return
        items = payload.get("items") or []
        if not items:
            return
        self._last_payload = payload
        self._last_translation = "\n".join(str(item.get("translated") or "") for item in items)
        preview_lines = [
            f"{item.get('original', '')} → {item.get('translated', '')}" for item in items[:3]
        ]
        if len(items) > 3:
            preview_lines.append(f"…另有 {len(items) - 3} 条")
        self.preview_label.setText("\n".join(preview_lines))
        self._set_status(f"运行中 · {len(items)} 条文本")
        channel_text = self._channel_summary(self._active_config) if self._active_config else ""
        if self._active_config and self._active_config.context_enabled and self._active_config.channel_mode != "api":
            channel_text += " · 上下文开启"
        self._update_detail(
            f"OCR {float(payload.get('ocr_ms') or 0):.0f} ms · 翻译 {float(payload.get('trans_ms') or 0):.0f} ms"
            f"{'（缓存命中）' if payload.get('cached') else ''} · {channel_text}"
        )
        self._sync_term_cache_fields()

    def _on_subtitle_cleared(self) -> None:
        self._last_translation = ""
        self._last_payload = None
        self._last_scene_payload = None
        self._last_scene_rect = None
        self.overlay.clear()

    def _on_error(self, message: str) -> None:
        _logger.warning("流水线错误：%s", message)
        self._set_status("出错")
        self._update_detail(message)

    # ------------------------------------------------------------------ 定时刷新覆盖层
    def _check_term_cache_external_change(self) -> None:
        """每秒最多检查一次缓存文件是否被外部修改；有变化则重载并清空内存 LRU。"""
        now = time.monotonic()
        if now - self._last_term_reload_check < 1.0:
            return
        self._last_term_reload_check = now
        changed_names: list[str] = []
        try:
            if self.term_cache.reload_if_changed():
                changed_names.append(self.term_cache.path.name)
        except Exception:  # noqa: BLE001
            _logger.warning("检测档案缓存外部修改失败", exc_info=True)
        try:
            if self.global_cache.reload_if_changed():
                changed_names.append(self.global_cache.path.name)
        except Exception:  # noqa: BLE001
            _logger.warning("检测全局缓存外部修改失败", exc_info=True)
        if changed_names:
            self.cache.clear()
            self._sync_term_cache_fields()
            names = "、".join(changed_names)
            self._update_detail(f"检测到 {names} 被外部修改，已重新加载并清空内存旧译文。")

    def _tick(self) -> None:
        self._check_term_cache_external_change()
        if not self._running or self._active_config is None:
            return
        if not self._overlay_enabled:
            return
        cfg = self._active_config
        if not windows.is_window(cfg.window_hwnd):
            return
        foreground = windows.is_foreground(cfg.window_hwnd) and not windows.is_minimized(cfg.window_hwnd)
        rect = windows.get_client_rect(cfg.window_hwnd)
        payload = self._last_payload
        if foreground and rect and payload and payload.get("items"):
            target = QRect(*rect)
            # 只有 payload 或窗口位置变化时才重排覆盖层；否则每 120ms 重排/置顶会拖慢游戏
            if payload is not self._last_scene_payload or target != self._last_scene_rect:
                self.overlay.set_scene(
                    target,
                    payload.get("items") or [],
                    payload.get("obstacles") or [],
                )
                self._last_scene_payload = payload
                self._last_scene_rect = target
        elif self._last_scene_payload is not None or self._last_scene_rect is not None:
            self.overlay.set_target_rect(None)
            self._last_scene_payload = None
            self._last_scene_rect = None

    # ------------------------------------------------------------------ 测试翻译
    def _test_translate(self) -> None:
        cfg = self._collect_config()
        problem = self._validate_run_config(cfg)
        if problem:
            QMessageBox.warning(self, "GameSub", problem)
            return
        self.test_btn.setEnabled(False)
        self.test_btn.setText("测试中…")
        self._update_detail("正在测试翻译（首次加载本地模型可能需要几秒）…")

        def run() -> None:
            try:
                service = TranslationService(
                    cfg, term_cache=self.term_cache, global_cache=self.global_cache
                )
                started = time.perf_counter()
                service.warmup()
                warm_s = time.perf_counter() - started
                started = time.perf_counter()
                output = service.translator.translate(SAMPLE_TEXT)
                elapsed_ms = (time.perf_counter() - started) * 1000.0
                extra = " · 上下文开启" if cfg.context_enabled and cfg.channel_mode != "api" else ""
                message = (
                    f"测试成功：{SAMPLE_TEXT} → {output}\n"
                    f"{self._channel_summary(cfg)}{extra} · 预热 {warm_s:.1f}s · 单句翻译 {elapsed_ms:.0f} ms"
                )
            except Exception as exc:  # noqa: BLE001
                message = f"测试失败：{exc}"
            self.test_finished.emit(message)

        threading.Thread(target=run, daemon=True, name="gamesub-test").start()

    def _on_test_finished(self, message: str) -> None:
        self.test_btn.setEnabled(True)
        self.test_btn.setText("测试翻译")
        self._update_detail(message)

    # ------------------------------------------------------------------ 状态显示
    def _set_status(self, text: str) -> None:
        self.status_label.setText(text)

    def _update_detail(self, text: str) -> None:
        self.detail_label.setText(text)

    # ------------------------------------------------------------------ 退出清理
    def closeEvent(self, event) -> None:  # noqa: N802
        if self.worker is not None:
            self.worker.stop()
            self.worker.wait(3000)
        if self._hotkey_registered:
            windows.unregister_hotkey(self._hotkey_id)
        self._save_from_ui()
        self.term_cache.close()
        self.overlay.close()
        super().closeEvent(event)
