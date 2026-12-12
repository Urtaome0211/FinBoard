"""Amortization schedule and debt payoff planner."""

from __future__ import annotations
from ..fluent_controls import ComboBox, LineEdit, TableWidget

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QDialog,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from ...core.loans import PayoffPlan, PrepaymentResult, prepayment_simulation
from ...core.models import Debt
from ...core.money import parse_amount
from ...core.service import FinanceService
from ...i18n import t
from ..widgets import ThemedButton
from .common import (
    dialog_header,
    error_label,
    form_label,
    root_layout,
    show_error,
)


class DebtScheduleDialog(QDialog):
    """Show the amortization table for a loan."""

    def __init__(
        self,
        service: FinanceService,
        debt: Debt,
        *,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.service = service
        self.debt = debt
        self.setWindowTitle(t("还款计划"))
        self.setMinimumSize(760, 620)
        root = root_layout(self)
        header, _ = dialog_header(
            t("还款计划"),
            t("{name} · 剩余本金 {balance}", name=debt.account_name, balance=service.format(debt.outstanding)),
            "calendar",
        )
        root.addLayout(header)

        schedule = service.repo.debt_schedule(debt.account_id)
        self._schedule = list(schedule)
        self._summary_values: dict[str, QLabel] = {}
        summary = QHBoxLayout()
        summary.setSpacing(18)
        for key, label in (
            ("months", t("期数")),
            ("payment", t("月供")),
            ("interest", t("总利息")),
        ):
            column = QVBoxLayout()
            column.setSpacing(2)
            caption = QLabel(label)
            caption.setProperty("role", "muted")
            column.addWidget(caption)
            value_label = QLabel("—")
            value_label.setStyleSheet("font-size: 17px; font-weight: 700;")
            column.addWidget(value_label)
            self._summary_values[key] = value_label
            summary.addLayout(column)
        summary.addStretch(1)
        root.addLayout(summary)

        self.table = TableWidget(0, 6)
        self.table.setHorizontalHeaderLabels(
            [t("期数"), t("日期"), t("月供"), t("本金"), t("利息"), t("剩余本金")]
        )
        self.table.verticalHeader().setVisible(False)
        self.table.setEditTriggers(TableWidget.EditTrigger.NoEditTriggers)
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)

        self._loan_mode = bool(schedule)
        if self._loan_mode:
            controls = QHBoxLayout()
            controls.setSpacing(8)
            controls.addWidget(form_label(t("提前还款")))
            self.extra_input = LineEdit("0.00")
            self.extra_input.setFixedWidth(120)
            controls.addWidget(self.extra_input)
            controls.addWidget(form_label(t("在第几期后")))
            self.after_input = LineEdit("12")
            self.after_input.setFixedWidth(64)
            controls.addWidget(self.after_input)
            simulate_button = ThemedButton(t("模拟"), "soft", "refresh")
            simulate_button.clicked.connect(self._simulate)
            controls.addWidget(simulate_button)
            self.restore_button = ThemedButton(t("恢复原计划"), "ghost")
            self.restore_button.setEnabled(False)
            self.restore_button.clicked.connect(self._restore)
            controls.addWidget(self.restore_button)
            controls.addStretch(1)
            root.addLayout(controls)
            self.sim_error = error_label()
            root.addWidget(self.sim_error)
            self.sim_result = QLabel()
            self.sim_result.setWordWrap(True)
            self.sim_result.setProperty("role", "muted")
            root.addWidget(self.sim_result)
        root.addWidget(self.table, 1)
        self._render_schedule(schedule)
        self._add_close(root)

    def _render_schedule(self, schedule) -> None:
        total_interest = sum(item.interest for item in schedule)
        self._summary_values["months"].setText(str(len(schedule)))
        self._summary_values["payment"].setText(
            self.service.format(schedule[0].payment) if schedule else "—"
        )
        self._summary_values["interest"].setText(self.service.format(total_interest))
        self.table.setRowCount(len(schedule))
        for row, item in enumerate(schedule):
            values = (
                str(item.number),
                item.date,
                self.service.format(item.payment),
                self.service.format(item.principal),
                self.service.format(item.interest),
                self.service.format(item.balance),
            )
            for column, value in enumerate(values):
                cell = QTableWidgetItem(value)
                cell.setTextAlignment(
                    Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
                    if column
                    else Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter
                )
                self.table.setItem(row, column, cell)

    def _simulate(self) -> None:
        show_error(self.sim_error, "")
        try:
            extra = parse_amount(self.extra_input.text())
            if extra <= 0:
                raise ValueError(t("提前还款金额必须大于 0"))
            after = int(self.after_input.text().strip() or "0")
            if after < 0:
                raise ValueError(t("期数不能为负数"))
            if after > len(self._schedule):
                raise ValueError(t("期数不能超过当前还款计划"))
            result = prepayment_simulation(
                self.debt.outstanding,
                self.debt.annual_rate_bp,
                len(self._schedule),
                self._schedule[0].date,
                extra,
                after_months=after,
                method=self.debt.payment_method,
            )
        except ValueError as exc:
            show_error(self.sim_error, str(exc))
            return
        self._show_result(result)
        self._render_schedule(result.schedule)
        self.restore_button.setEnabled(True)

    def _show_result(self, result: PrepaymentResult) -> None:
        saved_interest = self.service.format(result.saved_interest)
        if result.new_months == 0:
            self.sim_result.setText(
                t("一次性还清，节省利息 {interest}。", interest=saved_interest)
            )
        elif result.saved_months > 0:
            self.sim_result.setText(
                t(
                    "提前 {months} 个月还清，节省利息 {interest}；新月供 {payment}。",
                    months=result.saved_months,
                    interest=saved_interest,
                    payment=self.service.format(result.monthly_payment),
                )
            )
        else:
            self.sim_result.setText(
                t("还款期数不变，但最后一期金额减少，节省利息 {interest}。", interest=saved_interest)
            )

    def _restore(self) -> None:
        show_error(self.sim_error, "")
        self.sim_result.setText("")
        self._render_schedule(self._schedule)
        self.restore_button.setEnabled(False)

    def _add_close(self, root: QVBoxLayout) -> None:
        footer = QHBoxLayout()
        footer.addStretch(1)
        close = ThemedButton(t("关闭"), "secondary")
        close.clicked.connect(self.accept)
        footer.addWidget(close)
        root.addLayout(footer)


class PayoffDialog(QDialog):
    """Snowball / avalanche debt payoff simulator."""

    def __init__(
        self,
        service: FinanceService,
        *,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.service = service
        self.setWindowTitle(t("清偿规划"))
        self.setMinimumSize(720, 600)
        root = root_layout(self)
        header, _ = dialog_header(
            t("清偿规划"),
            t("先还哪一笔、还要几个月，用雪球或雪崩法算清楚"),
            "trending-down",
        )
        root.addLayout(header)

        controls = QHBoxLayout()
        controls.setSpacing(12)
        controls.addWidget(form_label(t("每月额外还款")))
        self.extra_input = LineEdit("0.00")
        self.extra_input.setFixedWidth(130)
        controls.addWidget(self.extra_input)
        controls.addWidget(form_label(t("策略")))
        self.method_combo = ComboBox()
        self.method_combo.addItem(t("雪崩法（先还高利率）"), "avalanche")
        self.method_combo.addItem(t("雪球法（先还小余额）"), "snowball")
        controls.addWidget(self.method_combo)
        run = ThemedButton(t("重新计算"), "secondary", "refresh")
        run.clicked.connect(self._calculate)
        controls.addWidget(run)
        controls.addStretch(1)
        root.addLayout(controls)

        self.error = error_label()
        root.addWidget(self.error)
        self.summary = QLabel()
        self.summary.setWordWrap(True)
        self.summary.setProperty("role", "muted")
        root.addWidget(self.summary)

        self.table = TableWidget(0, 3)
        self.table.setHorizontalHeaderLabels([t("月份"), t("还款"), t("剩余负债")])
        self.table.verticalHeader().setVisible(False)
        self.table.setEditTriggers(TableWidget.EditTrigger.NoEditTriggers)
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        root.addWidget(self.table, 1)
        self._add_close(root)
        self._calculate()

    def _add_close(self, root: QVBoxLayout) -> None:
        footer = QHBoxLayout()
        footer.addStretch(1)
        close = ThemedButton(t("关闭"), "secondary")
        close.clicked.connect(self.accept)
        footer.addWidget(close)
        root.addLayout(footer)

    def _calculate(self) -> None:
        show_error(self.error, "")
        try:
            extra = parse_amount(self.extra_input.text())
            if extra < 0:
                raise ValueError(t("额外还款不能为负数"))
            plan = self.service.repo.debt_payoff_plan(
                extra_monthly=extra, method=str(self.method_combo.currentData())
            )
        except ValueError as exc:
            show_error(self.error, str(exc))
            self.summary.setText("")
            self.table.setRowCount(0)
            return
        self._render(plan)

    def _render(self, plan: PayoffPlan) -> None:
        if not plan.rows:
            self.summary.setText(t("当前没有需要清偿的负债。"))
            self.table.setRowCount(0)
            return
        self.summary.setText(
            t("预计 {months} 个月还清，总利息 {interest}；还款顺序：{order}").format(
                months=plan.months,
                interest=self.service.format(plan.total_interest),
                order=" → ".join(plan.order),
            )
        )
        self.table.setRowCount(len(plan.rows))
        for row, item in enumerate(plan.rows):
            for column, value in enumerate(
                (
                    item.month,
                    self.service.format(item.payments),
                    self.service.format(item.balances),
                )
            ):
                cell = QTableWidgetItem(value)
                cell.setTextAlignment(
                    Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
                )
                self.table.setItem(row, column, cell)


__all__ = ["DebtScheduleDialog", "PayoffDialog"]
