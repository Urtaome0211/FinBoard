"""Searchable command palette opened with Ctrl+K."""

from __future__ import annotations

from collections.abc import Callable

from PySide6.QtCore import QEvent, Qt
from PySide6.QtWidgets import QDialog, QListWidgetItem

from ...i18n import t
from ..fluent_controls import LineEdit, ListWidget
from .common import dialog_header, root_layout


class CommandPalette(QDialog):
    """Filter a list of named actions and run the chosen one."""

    def __init__(
        self,
        commands: list[tuple[str, str, Callable[[], None]]],
        parent=None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle(t("命令面板"))
        self.setModal(True)
        self.resize(580, 460)
        self.commands = commands
        self.chosen: Callable[[], None] | None = None

        layout = root_layout(self)
        header, _ = dialog_header(
            t("命令面板"),
            t("搜索页面或操作，↑↓ 选择，Enter 执行，Esc 关闭"),
            "search",
        )
        layout.addLayout(header)
        self.search = LineEdit()
        self.search.setPlaceholderText(t("输入命令或页面名称…"))
        self.search.textChanged.connect(lambda _text: self._filter())
        self.search.installEventFilter(self)
        layout.addWidget(self.search)
        self.list = ListWidget()
        self.list.itemActivated.connect(self._choose)
        self.list.itemClicked.connect(self._choose)
        layout.addWidget(self.list, 1)
        self._filter()
        self.search.setFocus()

    def eventFilter(self, watched, event) -> bool:  # noqa: N802
        if watched is self.search and event.type() == QEvent.Type.KeyPress:
            key = event.key()
            if key == Qt.Key.Key_Down:
                self._move(1)
                return True
            if key == Qt.Key.Key_Up:
                self._move(-1)
                return True
            if key in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
                item = self.list.currentItem()
                if item is not None:
                    self._choose(item)
                return True
        return super().eventFilter(watched, event)

    def _move(self, delta: int) -> None:
        count = self.list.count()
        if not count:
            return
        row = self.list.currentRow()
        row = (row + delta) % count
        self.list.setCurrentRow(row)

    def _filter(self) -> None:
        query = self.search.text().strip().lower()
        self.list.clear()
        for index, (label, hint, _callback) in enumerate(self.commands):
            haystack = f"{label} {hint}".lower()
            if query and query not in haystack:
                continue
            item = QListWidgetItem(label)
            item.setData(Qt.ItemDataRole.UserRole, index)
            if hint:
                item.setToolTip(hint)
            self.list.addItem(item)
        if self.list.count():
            self.list.setCurrentRow(0)

    def _choose(self, item: QListWidgetItem) -> None:
        index = item.data(Qt.ItemDataRole.UserRole)
        if index is None or not 0 <= int(index) < len(self.commands):
            return
        self.chosen = self.commands[int(index)][2]
        self.accept()


__all__ = ["CommandPalette"]
