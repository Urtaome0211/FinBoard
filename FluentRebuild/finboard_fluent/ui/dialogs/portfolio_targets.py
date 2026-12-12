"""Set target asset-class weights for portfolio rebalancing."""

from __future__ import annotations

from PySide6.QtWidgets import QDialog, QGridLayout, QHBoxLayout, QLabel, QVBoxLayout

from ...i18n import t
from ..fluent_controls import LineEdit
from ..widgets import ThemedButton
from .common import dialog_header, error_label, form_label, root_layout, show_error


class PortfolioTargetsDialog(QDialog):
    """Edit one percentage per asset class; the total must be exactly 100%."""

    def __init__(self, service, parent=None) -> None:
        super().__init__(parent)
        self.service = service
        self.setWindowTitle(t("投资组合目标"))
        self.setMinimumWidth(520)
        root = root_layout(self)
        header, _ = dialog_header(
            t("投资组合目标"),
            t("给每个资产类别设置目标占比，合计必须为 100%"),
            "target",
        )
        root.addLayout(header)

        data = service.portfolio_rebalance()
        names: list[str] = []
        for row in data.get("rows", []):
            name = str(row.get("asset_class") or t("未分类"))
            if name not in names:
                names.append(name)
        for name in data.get("targets", {}):
            if name not in names:
                names.append(name)

        self.inputs: dict[str, LineEdit] = {}
        if names:
            grid = QGridLayout()
            grid.setHorizontalSpacing(14)
            grid.setVerticalSpacing(10)
            grid.addWidget(form_label(t("资产类别")), 0, 0)
            grid.addWidget(form_label(t("目标占比（%）")), 0, 1)
            targets = data.get("targets", {})
            for row, name in enumerate(names, start=1):
                label = QLabel(name)
                grid.addWidget(label, row, 0)
                field = LineEdit()
                field.setFixedWidth(120)
                target_bp = int(targets.get(name, 0))
                field.setText(f"{target_bp / 100:.2f}" if target_bp else "0")
                grid.addWidget(field, row, 1)
                self.inputs[name] = field
            grid.setColumnStretch(2, 1)
            root.addLayout(grid)
        else:
            hint = QLabel(t("还没有持仓，先记录买入后再设置目标占比。"))
            hint.setProperty("role", "muted")
            hint.setWordWrap(True)
            root.addWidget(hint)

        self.error = error_label()
        root.addWidget(self.error)
        self.total_label = QLabel(t("合计：0.00%"))
        self.total_label.setProperty("role", "muted")
        root.addWidget(self.total_label)
        for field in self.inputs.values():
            field.textChanged.connect(self._update_total)
        self._update_total()

        footer = QHBoxLayout()
        footer.setSpacing(10)
        footer.addStretch(1)
        cancel = ThemedButton(t("取消"), "secondary")
        cancel.clicked.connect(self.reject)
        footer.addWidget(cancel)
        save = ThemedButton(t("保存目标"), "primary")
        save.clicked.connect(self._save)
        footer.addWidget(save)
        root.addLayout(footer)

    def _values(self) -> dict[str, float]:
        values: dict[str, float] = {}
        for name, field in self.inputs.items():
            text = field.text().strip()
            if not text:
                values[name] = 0.0
                continue
            values[name] = float(text)
        return values

    def _update_total(self) -> None:
        try:
            total = sum(self._values().values())
        except ValueError:
            self.total_label.setText(t("合计：输入有误"))
            return
        self.total_label.setText(t("合计：{total:.2f}%", total=total))

    def _save(self) -> None:
        show_error(self.error, "")
        try:
            values = self._values()
        except ValueError:
            show_error(self.error, t("请输入有效的百分比"))
            return
        if any(value < 0 or value > 100 for value in values.values()):
            show_error(self.error, t("每个类别的占比必须在 0 到 100 之间"))
            return
        total_bp = sum(round(value * 100) for value in values.values())
        if total_bp != 10000:
            show_error(self.error, t("所有目标占比合计必须为 100%"))
            return
        targets = {name: round(value * 100) for name, value in values.items()}
        self.service.set_portfolio_targets(targets)
        self.accept()


__all__ = ["PortfolioTargetsDialog"]
