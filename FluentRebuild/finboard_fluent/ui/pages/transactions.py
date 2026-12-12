"""Searchable ledger of every income, expense and transfer."""

from __future__ import annotations

import json
from pathlib import Path
from typing import TYPE_CHECKING

from PySide6.QtCore import QTimer, Qt
from PySide6.QtGui import QAction, QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QAbstractItemView,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QMenu,
    QStackedWidget,
    QTableView,
    QVBoxLayout,
    QWidget,
)

from ...core.models import TransactionFilter
from ...i18n import category_display, t
from ..dialogs import BulkEditDialog, MetadataDialog
from ..dialogs.prompt import ask_text
from ..models import KindBadgeDelegate, TransactionTableModel
from ..widgets import (
    Card,
    ComboBox,
    EmptyState,
    MonthCombo,
    Page,
    PageHeader,
    SearchInput,
    SegmentedControl,
    ThemedButton,
    ConfirmDialog,
)

if TYPE_CHECKING:
    from ..main_window import MainWindow


class TransactionsPage(Page):
    def __init__(self, service, window: "MainWindow") -> None:
        super().__init__()
        self.service = service
        self.window = window
        self._loading = False
        self._saved_filters: list[dict] = []

        header = PageHeader("收支明细", "")
        export_button = ThemedButton(t("导出 CSV"), "secondary", "download")
        export_button.clicked.connect(self._export)
        self.undo_button = ThemedButton(t("撤销"), "ghost", "refresh")
        self.undo_button.setToolTip(t("撤销上一步操作（Ctrl+Z）"))
        self.undo_button.setEnabled(False)
        self.undo_button.clicked.connect(self._undo)
        record_button = ThemedButton(t("记一笔"), "primary", "plus")
        record_button.clicked.connect(lambda: self.window.open_transaction())
        header.add_action(self.undo_button)
        header.add_action(export_button)
        header.add_action(record_button)
        self.header = header
        self.body.addWidget(header)

        filter_card = Card(padding=14, spacing=10)
        filters = QHBoxLayout()
        filters.setSpacing(10)
        self.search = SearchInput(t("搜索对方或备注…"))
        self.search.setMinimumWidth(190)
        filters.addWidget(self.search, 1)

        self.month_combo = MonthCombo(include_all=True)
        filters.addWidget(self.month_combo)

        self.kind_control = SegmentedControl(
            [
                (t("全部"), None),
                (t("支出"), "expense"),
                (t("收入"), "income"),
                (t("转账"), "transfer"),
            ],
            None,
        )
        filters.addWidget(self.kind_control)

        self.account_combo = ComboBox()
        self.account_combo.setMinimumWidth(140)
        self.account_combo.setProperty("i18nSkip", True)
        filters.addWidget(self.account_combo)

        self.category_combo = ComboBox()
        self.category_combo.setMinimumWidth(120)
        filters.addWidget(self.category_combo)

        self.reset_button = ThemedButton(t("重置"), "ghost", "refresh")
        self.reset_button.clicked.connect(self._reset_filters)
        filters.addWidget(self.reset_button)
        filter_card.body.addLayout(filters)

        saved_row = QHBoxLayout()
        saved_row.setSpacing(8)
        saved_label = QLabel(t("已保存筛选"))
        saved_label.setProperty("role", "faint")
        saved_row.addWidget(saved_label)
        self.saved_combo = ComboBox()
        self.saved_combo.setMinimumWidth(180)
        self.saved_combo.currentIndexChanged.connect(self._saved_changed)
        saved_row.addWidget(self.saved_combo)
        save_button = ThemedButton(t("保存筛选"), "ghost", "filter")
        save_button.clicked.connect(self._save_filter)
        saved_row.addWidget(save_button)
        self.delete_filter_button = ThemedButton(t("删除"), "ghost", "trash")
        self.delete_filter_button.clicked.connect(self._delete_filter)
        self.delete_filter_button.setEnabled(False)
        saved_row.addWidget(self.delete_filter_button)
        saved_row.addStretch(1)
        filter_card.body.addLayout(saved_row)
        self.body.addWidget(filter_card)

        self.stack = QStackedWidget()
        self.table_card = Card(padding=0, spacing=0)
        self.table = QTableView()
        self.model = TransactionTableModel(service)
        self.table.setModel(self.model)
        self.table.setItemDelegateForColumn(1, KindBadgeDelegate(self.table))
        self.table.verticalHeader().hide()
        self.table.verticalHeader().setDefaultSectionSize(54)
        self.table.setShowGrid(False)
        self.table.setWordWrap(False)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.table.setAlternatingRowColors(False)
        self.table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.table.customContextMenuRequested.connect(self._context_menu)
        self.table.doubleClicked.connect(self._open_index)
        header_view = self.table.horizontalHeader()
        header_view.setHighlightSections(False)
        header_view.setStretchLastSection(False)
        header_view.setSectionResizeMode(0, QHeaderView.ResizeMode.Fixed)
        header_view.setSectionResizeMode(1, QHeaderView.ResizeMode.Fixed)
        header_view.setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        header_view.setSectionResizeMode(3, QHeaderView.ResizeMode.Fixed)
        header_view.setSectionResizeMode(4, QHeaderView.ResizeMode.Fixed)
        header_view.setSectionResizeMode(5, QHeaderView.ResizeMode.Fixed)
        header_view.setSectionResizeMode(6, QHeaderView.ResizeMode.Fixed)
        header_view.setSectionResizeMode(7, QHeaderView.ResizeMode.Fixed)
        self.table.setColumnWidth(0, 104)
        self.table.setColumnWidth(1, 96)
        self.table.setColumnWidth(3, 120)
        self.table.setColumnWidth(4, 210)
        self.table.setColumnWidth(5, 148)
        self.table.setColumnWidth(6, 118)
        self.table.setColumnWidth(7, 70)

        self.empty = EmptyState(
            "list",
            t("没有找到记录"),
            t("换一个筛选条件，或先记一笔。"),
            t("记一笔"),
            lambda: self.window.open_transaction(),
        )
        table_wrap = QWidget()
        table_layout = QVBoxLayout(table_wrap)
        table_layout.setContentsMargins(0, 0, 0, 0)
        table_layout.addWidget(self.table)
        self.table_card.body.addWidget(table_wrap)
        self.stack.addWidget(self.table_card)
        self.stack.addWidget(self.empty)
        self.body.addWidget(self.stack, 1)

        self.batch_bar = QFrame()
        self.batch_bar.setObjectName("SoftCard")
        batch_layout = QHBoxLayout(self.batch_bar)
        batch_layout.setContentsMargins(14, 8, 14, 8)
        batch_layout.setSpacing(10)
        self.batch_label = QLabel()
        self.batch_label.setProperty("role", "muted")
        batch_layout.addWidget(self.batch_label)
        batch_layout.addStretch(1)
        self.batch_edit_button = ThemedButton(t("批量编辑"), "soft", "edit")
        self.batch_edit_button.clicked.connect(self._batch_edit)
        clear_button = ThemedButton(t("取消选择"), "ghost")
        clear_button.clicked.connect(self.table.clearSelection)
        batch_layout.addWidget(self.batch_edit_button)
        batch_layout.addWidget(clear_button)
        self.batch_bar.hide()
        self.body.addWidget(self.batch_bar)

        footer = QWidget()
        footer_layout = QHBoxLayout(footer)
        footer_layout.setContentsMargins(4, 0, 4, 2)
        self.summary = QLabel()
        self.summary.setProperty("role", "muted")
        footer_layout.addWidget(self.summary)
        footer_layout.addStretch(1)
        self.hint = QLabel(t("双击编辑 · 右键删除"))
        self.hint.setProperty("role", "faint")
        footer_layout.addWidget(self.hint)
        self.body.addWidget(footer)

        self.search_timer = QTimer(self)
        self.search_timer.setSingleShot(True)
        self.search_timer.setInterval(260)
        self.search_timer.timeout.connect(self.reload)

        self._load_filter_options()
        self._load_saved_filters()
        self.search.textChanged.connect(lambda _text: self.search_timer.start())
        self.month_combo.currentIndexChanged.connect(lambda _index: self.reload())
        self.kind_control.changed.connect(self._kind_changed)
        self.account_combo.currentIndexChanged.connect(lambda _index: self.reload())
        self.category_combo.currentIndexChanged.connect(lambda _index: self.reload())

        self.delete_shortcut = QShortcut(QKeySequence.StandardKey.Delete, self.table)
        self.delete_shortcut.activated.connect(self._delete_current)
        self.table.selectionModel().selectionChanged.connect(self._selection_changed)

    # ------------------------------------------------------------------
    def _selected_ids(self) -> list[int]:
        rows = {
            index.row()
            for index in self.table.selectionModel().selectedRows()
        }
        ids = []
        for row in sorted(rows):
            transaction = self.model.transaction_at(row)
            if transaction:
                ids.append(transaction.id)
        return ids

    def _selection_changed(self, *_args) -> None:
        ids = self._selected_ids()
        self.batch_bar.setVisible(bool(ids))
        if ids:
            self.batch_label.setText(t("已选择 {count} 笔", count=len(ids)))

    def _batch_edit(self) -> None:
        ids = self._selected_ids()
        if not ids:
            return
        dialog = BulkEditDialog(self.service, ids, self)
        if dialog.exec():
            self.reload()
        self._selection_changed()

    def _undo(self) -> None:
        try:
            message = self.service.undo_last()
        except ValueError as exc:
            ConfirmDialog.alert(self, t("无法撤销"), str(exc))
            return
        self.reload()
        self.window.notify(message)

    def _update_undo(self) -> None:
        self.undo_button.setEnabled(self.service.has_undo())

    # ------------------------------------------------------------------
    def _load_filter_options(self) -> None:
        self._loading = True
        account_id = self.account_combo.currentData()
        category_id = self.category_combo.currentData()
        self.account_combo.clear()
        self.account_combo.addItem(t("全部账户"), None)
        for account in self.service.repo.accounts(include_archived=True):
            suffix = t("（已归档）") if account.archived else ""
            self.account_combo.addItem(account.name + suffix, account.id)
        if account_id is not None:
            index = self.account_combo.findData(account_id)
            if index >= 0:
                self.account_combo.setCurrentIndex(index)
        self._load_categories(category_id)
        self._loading = False

    def _load_categories(self, selected: int | None = None) -> None:
        kind = self.kind_control.value() if hasattr(self, "kind_control") else None
        category_id = selected
        if category_id is None and hasattr(self, "category_combo"):
            category_id = self.category_combo.currentData()
        self.category_combo.clear()
        self.category_combo.addItem(t("全部分类"), None)
        if kind == "transfer":
            self.category_combo.setEnabled(False)
            return
        self.category_combo.setEnabled(True)
        kinds = [kind] if kind in ("expense", "income") else ["expense", "income"]
        for category_kind in kinds:
            for category in self.service.repo.categories(category_kind):
                label = category_display(category.name)
                if len(kinds) > 1:
                    label += f" · {t(category.kind_label)}"
                self.category_combo.addItem(label, category.id)
        if category_id is not None:
            index = self.category_combo.findData(category_id)
            if index >= 0:
                self.category_combo.setCurrentIndex(index)

    def _kind_changed(self, kind: str | None) -> None:
        if self._loading:
            return
        self._load_categories()
        self.reload()

    def _reset_filters(self) -> None:
        self._loading = True
        self.search.clear()
        self.kind_control.set_value(None)
        self.month_combo.setCurrentIndex(0)
        self.account_combo.setCurrentIndex(0)
        self.saved_combo.blockSignals(True)
        self.saved_combo.setCurrentIndex(0)
        self.saved_combo.blockSignals(False)
        self.delete_filter_button.setEnabled(False)
        self._load_categories()
        self._loading = False
        self.reload()

    # ------------------------------------------------------------------ saved filters
    _SAVED_FILTERS_KEY = "transactions:saved_filters"

    def _load_saved_filters(self, select: str = "") -> None:
        raw = self.service.view_state(self._SAVED_FILTERS_KEY)
        saved: list[dict] = []
        if raw:
            try:
                data = json.loads(raw)
            except (TypeError, ValueError):
                data = []
            if isinstance(data, list):
                saved = [
                    item
                    for item in data
                    if isinstance(item, dict) and str(item.get("name", "")).strip()
                ]
        self._saved_filters = saved
        self.saved_combo.blockSignals(True)
        self.saved_combo.clear()
        self.saved_combo.addItem(t("选择已保存的筛选…"), None)
        chosen = 0
        for index, item in enumerate(saved):
            self.saved_combo.addItem(str(item["name"]), index)
            if select and item["name"] == select:
                chosen = index + 1
        self.saved_combo.setCurrentIndex(chosen)
        self.saved_combo.blockSignals(False)
        self.delete_filter_button.setEnabled(chosen > 0)

    def _persist_saved_filters(self) -> None:
        self.service.set_view_state(
            self._SAVED_FILTERS_KEY,
            json.dumps(self._saved_filters, ensure_ascii=False),
        )

    def _saved_changed(self, index: int) -> None:
        self.delete_filter_button.setEnabled(index > 0)
        if self._loading or index <= 0 or index > len(self._saved_filters):
            return
        self._apply_saved_filter(self._saved_filters[index - 1])

    def _apply_saved_filter(self, payload: dict) -> None:
        self._loading = True
        self.search.blockSignals(True)
        self.search.setText(str(payload.get("search", "")))
        self.search.blockSignals(False)
        month = str(payload.get("month") or "")
        if month:
            self.month_combo.set_month(month)
        else:
            self.month_combo.setCurrentIndex(0)
        self.kind_control.set_value(payload.get("kind"))
        self._load_categories()
        account_id = payload.get("account_id")
        if account_id is not None:
            account_index = self.account_combo.findData(account_id)
            if account_index >= 0:
                self.account_combo.setCurrentIndex(account_index)
        else:
            self.account_combo.setCurrentIndex(0)
        category_id = payload.get("category_id")
        if category_id is not None:
            category_index = self.category_combo.findData(category_id)
            if category_index >= 0:
                self.category_combo.setCurrentIndex(category_index)
        else:
            self.category_combo.setCurrentIndex(0)
        self._loading = False
        self.reload()

    def _save_filter(self) -> None:
        current = self.saved_combo.currentData()
        default = ""
        if isinstance(current, int) and 0 <= current < len(self._saved_filters):
            default = str(self._saved_filters[current]["name"])
        name, accepted = ask_text(
            self,
            title=t("保存筛选"),
            label=t("给这组筛选起个名字，之后可一键恢复"),
            default=default,
        )
        if not accepted or not name:
            return
        payload = {
            "name": name,
            "month": self.month_combo.current_month(),
            "kind": self.kind_control.value(),
            "category_id": self.category_combo.currentData(),
            "account_id": self.account_combo.currentData(),
            "search": self.search.text().strip(),
        }
        for index, item in enumerate(self._saved_filters):
            if item["name"] == name:
                self._saved_filters[index] = payload
                break
        else:
            self._saved_filters.append(payload)
        self._persist_saved_filters()
        self._load_saved_filters(name)

    def _delete_filter(self) -> None:
        index = self.saved_combo.currentData()
        if not isinstance(index, int) or not 0 <= index < len(self._saved_filters):
            return
        name = self._saved_filters[index]["name"]
        if not ConfirmDialog.confirm(
            self,
            t("删除筛选"),
            t("确定删除“{name}”这组保存的筛选吗？", name=name),
        ):
            return
        self._saved_filters.pop(index)
        self._persist_saved_filters()
        self._load_saved_filters()

    # ------------------------------------------------------------------
    def filters(self, *, limit: int = 500) -> TransactionFilter:
        return TransactionFilter(
            month=self.month_combo.current_month(),
            kind=self.kind_control.value(),  # type: ignore[arg-type]
            category_id=self.category_combo.currentData(),
            account_id=self.account_combo.currentData(),
            search=self.search.text().strip(),
            limit=limit,
        )

    def reload(self) -> None:
        if self._loading:
            return
        filters = self.filters()
        rows = self.service.repo.transactions(filters)
        balances = self.service.transaction_balances([row.id for row in rows])
        self.model.set_transactions(rows, balances)
        self.batch_bar.hide()
        count = self.service.repo.count_transactions(filters)
        self.header.set_subtitle(t("共 {count} 笔记录", count=count))
        if rows:
            self.stack.setCurrentWidget(self.table_card)
        else:
            self.stack.setCurrentWidget(self.empty)
        try:
            income = sum(
                self.service.to_base(row.amount, row.currency, row.date)
                for row in rows
                if row.kind == "income"
            )
            expense = sum(
                self.service.to_base(row.amount, row.currency, row.date)
                for row in rows
                if row.kind == "expense"
            )
            expense += sum(
                self.service.to_base(row.fee, row.account_currency, row.date)
                for row in rows
                if row.kind == "transfer" and row.fee
            )
        except ValueError:
            self.summary.setText(
                t("当前 {count} 笔 · 汇率不足，无法汇总", count=len(rows))
            )
            return
        text = t(
            "当前 {count} 笔 · 收入 {income} · 支出 {expense}",
            count=len(rows),
            income=self.service.format(income),
            expense=self.service.format(expense),
        )
        if count > len(rows):
            text += t(" · 仅显示最新 {count} 笔", count=len(rows))
        self.summary.setText(text)
        self._update_undo()

    def refresh(self) -> None:
        self._load_filter_options()
        self.reload()

    def set_search(self, text: str) -> None:
        self.search.setText(text)
        self.search_timer.stop()
        self.reload()

    def search_everything(self, text: str) -> None:
        """Clear filters so a global search covers the whole ledger."""
        self._loading = True
        self.month_combo.setCurrentIndex(0)
        self.kind_control.set_value(None)
        self.account_combo.setCurrentIndex(0)
        self._load_categories(None)
        self._loading = False
        self.set_search(text)

    def focus_search(self) -> None:
        self.search.setFocus()

    # ------------------------------------------------------------------
    def _open_index(self, index) -> None:
        if not index.isValid():
            return
        transaction = self.model.transaction_at(index.row())
        if transaction:
            self.window.open_transaction(transaction)

    def _context_menu(self, position) -> None:
        index = self.table.indexAt(position)
        if not index.isValid():
            return
        transaction = self.model.transaction_at(index.row())
        if not transaction:
            return
        menu = QMenu(self)
        edit = QAction(t("编辑记录"), menu)
        edit.triggered.connect(lambda: self.window.open_transaction(transaction))
        metadata = QAction(t("标签、拆分与附件…"), menu)
        metadata.triggered.connect(lambda: self._open_metadata(transaction))
        menu.addAction(edit)
        menu.addAction(metadata)
        if transaction.kind == "expense":
            refund = QAction(t("登记退款…"), menu)
            refund.triggered.connect(
                lambda: self.window.refund_transaction(transaction)
            )
            menu.addAction(refund)
        remove = QAction(t("删除记录"), menu)
        remove.triggered.connect(lambda: self._delete(transaction))
        menu.addSeparator()
        menu.addAction(remove)
        menu.exec(self.table.viewport().mapToGlobal(position))

    def _open_metadata(self, transaction) -> None:
        MetadataDialog(self.service, transaction, self).exec()
        self.reload()

    def _delete_current(self) -> None:
        index = self.table.currentIndex()
        if not index.isValid():
            return
        transaction = self.model.transaction_at(index.row())
        if transaction:
            self._delete(transaction)

    def _delete(self, transaction) -> None:
        if not ConfirmDialog.confirm(
            self,
            t("删除这笔记录？"),
            t(
                "{date} · {title}\n{amount}，删除后账户余额会同步调整。",
                date=transaction.date,
                title=transaction.title,
                amount=self.service.format(transaction.amount),
            ),
            ok_text=t("删除"),
            danger=True,
            icon_name="trash",
        ):
            return
        try:
            self.service.delete_transaction(transaction.id)
        except ValueError as exc:
            ConfirmDialog.alert(self, "删除失败", str(exc), icon_name="alert")

    def _export(self) -> None:
        month = self.month_combo.current_month() or t("全部")
        default = Path.home() / "Desktop" / t("FinBoard-收入支出-{month}.csv", month=month)
        path, _ = QFileDialog.getSaveFileName(
            self, t("导出收支明细"), str(default), t("CSV 文件 (*.csv)")
        )
        if not path:
            return
        try:
            count = self.service.export_csv(path, self.filters(limit=100_000))
        except (OSError, ValueError) as exc:
            ConfirmDialog.alert(self, t("导出失败"), str(exc), icon_name="alert")
            return
        self.window.notify(
            t("已导出 {count} 笔记录到 {name}", count=count, name=Path(path).name)
        )
