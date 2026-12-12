"""Cash-flow forecast page."""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QFrame, QHBoxLayout, QLabel, QVBoxLayout, QWidget

from ...core.models import ForecastPoint, MonthStats
from ...core.dates import short_month_label
from ...core.money import parse_signed_amount
from ...core.service import FinanceService
from ...i18n import t
from ..fluent_controls import LineEdit
from ..widgets import (
    Card,
    ComboBox,
    Page,
    PageHeader,
    ThemedButton,
    ValueLabel,
    clear_layout,
    divider,
)
from .components import StatCard
from ..charts import TrendChart


class ForecastRow(QFrame):
    def __init__(self, point: ForecastPoint, service: FinanceService, parent=None) -> None:
        super().__init__(parent)
        self.setObjectName("ListRow")
        self.setFixedHeight(44)
        row = QHBoxLayout(self)
        row.setContentsMargins(4, 0, 4, 0)
        row.setSpacing(8)
        month = QLabel(short_month_label(point.month))
        month.setMinimumWidth(80)
        row.addWidget(month, 1)
        for value, tone, width in (
            (point.income, "income", 130),
            (point.expense, "expense", 130),
            (point.net, "income" if point.net >= 0 else "expense", 140),
            (point.ending_cash, "text" if point.ending_cash >= 0 else "expense", 140),
        ):
            label = ValueLabel(
                service.format(value, plus=value > 0 and tone == "income"),
                tone=tone,
                size=12,
                weight=500,
            )
            label.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            label.setFixedWidth(width)
            row.addWidget(label)


class ForecastPage(Page):
    def __init__(self, service: FinanceService, window: QWidget) -> None:
        super().__init__()
        self.service = service
        self.window = window
        header = PageHeader(t("现金流预测"), t("按定期交易和近 3 个月的非定期支出估算"))
        self.months_combo = ComboBox()
        for label, value in ((t("未来 3 个月"), 3), (t("未来 6 个月"), 6), (t("未来 12 个月"), 12)):
            self.months_combo.addItem(label, value)
        self.months_combo.setCurrentIndex(1)
        self.months_combo.currentIndexChanged.connect(lambda _index: self.refresh())
        header.add_action(self.months_combo)
        self.body.addWidget(header)

        stats = QHBoxLayout()
        stats.setSpacing(14)
        self.start_card = StatCard(t("当前可用现金"), "wallet")
        self.average_card = StatCard(t("平均月结余"), "trending-up", tone="income")
        self.low_card = StatCard(t("最低现金"), "alert", tone="warning")
        self.end_card = StatCard(t("期末现金"), "chart", tone="accent")
        for card in (self.start_card, self.average_card, self.low_card, self.end_card):
            stats.addWidget(card)
        self.body.addLayout(stats)

        chart_card = Card()
        chart_card.add_header(t("未来现金流曲线"), t("收入与支出按月对比"))
        self.chart = TrendChart()
        self.chart.setMinimumHeight(260)
        chart_card.body.addWidget(self.chart)
        self.body.addWidget(chart_card)

        table_card = Card()
        table_card.add_header(t("逐月预测"), t("期末现金 = 期初现金 + 收入 - 支出"))
        head = QHBoxLayout()
        head.setContentsMargins(4, 0, 4, 0)
        head.setSpacing(8)
        first = QLabel(t("月份"))
        first.setProperty("role", "muted")
        head.addWidget(first, 1)
        for title, width in (
            (t("收入"), 130),
            (t("支出"), 130),
            (t("净现金流"), 140),
            (t("期末现金"), 140),
        ):
            label = QLabel(title)
            label.setProperty("role", "muted")
            label.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            label.setFixedWidth(width)
            head.addWidget(label)
        table_card.body.addLayout(head)
        table_card.body.addWidget(divider())
        self.rows_layout = QVBoxLayout()
        self.rows_layout.setSpacing(0)
        table_card.body.addLayout(self.rows_layout)
        self.body.addWidget(table_card)

        scenario_card = Card(padding=20, spacing=10)
        scenario_card.add_header(
            t("情景模拟"),
            t("假设每月多赚或多花一些，看看期末现金会怎么变"),
        )
        scenario_row = QHBoxLayout()
        scenario_row.setSpacing(10)
        for label, attr, default in (
            (t("每月额外收入"), "extra_income", "0.00"),
            (t("每月额外支出"), "extra_expense", "0.00"),
            (t("一次性支出"), "one_time_expense", "0.00"),
        ):
            scenario_row.addWidget(QLabel(label))
            field = LineEdit(default)
            field.setFixedWidth(110)
            setattr(self, attr, field)
            scenario_row.addWidget(field)
        apply_button = ThemedButton(t("应用情景"), "soft", "sparkles")
        apply_button.clicked.connect(self._apply_scenario)
        scenario_row.addWidget(apply_button)
        clear_button = ThemedButton(t("清除"), "ghost")
        clear_button.clicked.connect(self._clear_scenario)
        scenario_row.addWidget(clear_button)
        scenario_row.addStretch(1)
        scenario_card.body.addLayout(scenario_row)
        self.scenario_error = QLabel("")
        self.scenario_error.setProperty("role", "danger")
        self.scenario_error.setWordWrap(True)
        self.scenario_error.hide()
        scenario_card.body.addWidget(self.scenario_error)
        self.scenario_status = QLabel(t("当前显示基准预测"))
        self.scenario_status.setProperty("role", "faint")
        scenario_card.body.addWidget(self.scenario_status)
        self.body.addWidget(scenario_card)

        note = QLabel(
            t(
                "预测假设：定期交易按计划入账；非定期收支取近 3 个月平均值；"
                "转账不计入现金流；投资账户和负债不参与期初现金。"
            )
        )
        note.setProperty("role", "faint")
        note.setWordWrap(True)
        self.body.addWidget(note)
        self.body.addStretch(1)
        self._scenario_on = False
        self._base_points: list[ForecastPoint] = []
        self._start_cash = self.service.liquid_balance()

    def refresh(self) -> None:
        months = int(self.months_combo.currentData() or 6)
        self._base_points = list(self.service.cash_flow_forecast(months))
        self._start_cash = self.service.liquid_balance()
        points = self._base_points
        if self._scenario_on:
            try:
                points = self._scenario_points()
            except ValueError as exc:
                self._scenario_on = False
                self.scenario_error.setText(str(exc))
                self.scenario_error.show()
                points = self._base_points
        if not self._scenario_on:
            self.scenario_status.setText(t("当前显示基准预测"))
        self._render(points)

    def _scenario_values(self) -> tuple[int, int, int]:
        values = []
        for field, label in (
            (self.extra_income, t("每月额外收入")),
            (self.extra_expense, t("每月额外支出")),
            (self.one_time_expense, t("一次性支出")),
        ):
            amount = parse_signed_amount(field.text() or "0")
            if amount < 0:
                raise ValueError(t("{label}不能为负数", label=label))
            values.append(amount)
        return values[0], values[1], values[2]

    def _scenario_points(self) -> list[ForecastPoint]:
        extra_income, extra_expense, one_time = self._scenario_values()
        delta = extra_income - extra_expense
        cumulative = 0
        points: list[ForecastPoint] = []
        for index, point in enumerate(self._base_points):
            extra = one_time if index == 0 else 0
            cumulative += delta - extra
            income = point.income + extra_income
            expense = point.expense + extra_expense + extra
            points.append(
                ForecastPoint(
                    month=point.month,
                    income=income,
                    expense=expense,
                    net=income - expense,
                    ending_cash=point.ending_cash + cumulative,
                )
            )
        return points

    def _apply_scenario(self) -> None:
        try:
            self._scenario_values()
        except ValueError as exc:
            self.scenario_error.setText(str(exc))
            self.scenario_error.show()
            return
        self.scenario_error.hide()
        self._scenario_on = True
        income, expense, one_time = self._scenario_values()
        self.scenario_status.setText(
            t(
                "情景：每月额外收入 {income}、额外支出 {expense}、一次性支出 {one_time}",
                income=self.service.format(income),
                expense=self.service.format(expense),
                one_time=self.service.format(one_time),
            )
        )
        self.refresh()

    def _clear_scenario(self) -> None:
        self.extra_income.setText("0.00")
        self.extra_expense.setText("0.00")
        self.one_time_expense.setText("0.00")
        self.scenario_error.hide()
        self._scenario_on = False
        self.scenario_status.setText(t("当前显示基准预测"))
        self.refresh()

    def _render(self, points: list[ForecastPoint]) -> None:
        start = self._start_cash
        average = round(sum(point.net for point in points) / len(points)) if points else 0
        lowest = min([start] + [point.ending_cash for point in points])
        end = points[-1].ending_cash if points else start
        self.start_card.set_value(self.service.format(start))
        self.average_card.set_value(
            self.service.format(average, plus=True),
            tone="income" if average >= 0 else "expense",
        )
        self.low_card.set_value(
            self.service.format(lowest),
            tone="expense" if lowest < 0 else "warning",
        )
        self.end_card.set_value(
            self.service.format(end),
            tone="income" if end >= 0 else "expense",
        )
        stats = [
            MonthStats(month=point.month, income=point.income, expense=point.expense)
            for point in points
        ]
        self.chart.set_data(stats)
        clear_layout(self.rows_layout)
        for point in points:
            self.rows_layout.addWidget(ForecastRow(point, self.service))
