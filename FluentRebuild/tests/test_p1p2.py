"""Tests for the P1/P2 additions: prepayment, annual budgets and rebalancing."""

from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from finboard_fluent.core.database import Database
from finboard_fluent.core.dates import today_iso, month_of
from finboard_fluent.core.loans import amortization, prepayment_simulation
from finboard_fluent.core.repository import Repository
from finboard_fluent.core.service import FinanceService


class P1P2Tests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.db = Database(Path(self.tmp.name) / "p1p2.db")
        self.repo = Repository(self.db)
        self.svc = FinanceService(self.repo)

    def tearDown(self) -> None:
        self.db.close()
        self.tmp.cleanup()

    def test_prepayment_shortens_loan_and_saves_interest(self) -> None:
        base = amortization(10_000_000, 600, 60, "2026-01-01")
        result = prepayment_simulation(
            10_000_000, 600, 60, "2026-01-01", 1_000_000, after_months=12
        )
        self.assertEqual(result.baseline_months, len(base))
        self.assertEqual(result.new_months, len(result.schedule))
        self.assertLess(result.new_months, result.baseline_months)
        self.assertGreater(result.saved_months, 0)
        self.assertGreater(result.saved_interest, 0)
        self.assertEqual(result.schedule[-1].balance, 0)
        self.assertEqual(
            result.baseline_interest,
            sum(item.interest for item in base),
        )

    def test_prepayment_zero_is_identity_and_negative_rejected(self) -> None:
        same = prepayment_simulation(10_000_000, 600, 60, "2026-01-01", 0)
        self.assertEqual(same.saved_months, 0)
        self.assertEqual(same.saved_interest, 0)
        self.assertEqual(same.new_months, same.baseline_months)
        after_end = prepayment_simulation(
            10_000_000, 600, 60, "2026-01-01", 1_000_000, after_months=60
        )
        self.assertEqual(after_end.saved_months, 0)
        self.assertEqual(after_end.new_months, after_end.baseline_months)
        payoff = prepayment_simulation(
            10_000_000, 600, 60, "2026-01-01", 10_000_000
        )
        self.assertEqual(payoff.new_months, 0)
        self.assertEqual(payoff.monthly_payment, 0)
        self.assertEqual(payoff.saved_months, 60)
        with self.assertRaises(ValueError):
            prepayment_simulation(10_000_000, 600, 60, "2026-01-01", -1)
        with self.assertRaises(ValueError):
            prepayment_simulation(10_000_000, 600, 60, "2026-01-01", 1000, after_months=-1)

    def test_annual_budget_tracks_spend_and_projection(self) -> None:
        account = self.repo.add_account("工资卡", "debit", 5_000_000)
        food = self.repo.find_category("餐饮", "expense").id
        self.repo.add_transaction(
            date=today_iso(),
            kind="expense",
            amount=120_000,
            account_id=account,
            category_id=food,
        )
        year = int(today_iso()[:4])
        self.svc.set_annual_budget(year, 1_200_000)
        data = self.svc.annual_budget(year)
        self.assertEqual(data["budget"], 1_200_000)
        self.assertEqual(data["spent"], 120_000)
        self.assertEqual(data["remaining"], 1_080_000)
        self.assertAlmostEqual(float(data["ratio"]), 0.1)
        self.assertGreaterEqual(int(data["projected"]), 120_000)
        self.assertEqual(len(data["months"]), 12)
        with self.assertRaises(ValueError):
            self.svc.set_annual_budget(year, -1)
        with self.assertRaises(ValueError):
            self.svc.annual_budget(1999)

    def test_portfolio_targets_drive_rebalance_amounts(self) -> None:
        account = self.repo.add_account("证券账户", "investment", 0)
        self.repo.add_holding(
            account,
            "沪深300ETF",
            symbol="510300",
            quantity_units=6_000_000,
            cost_price=90_000,
            price=100_000,
            asset_class="股票",
            realized_profit=50_000,
            dividends=20_000,
        )
        self.repo.add_holding(
            account,
            "国债ETF",
            symbol="511010",
            quantity_units=4_000_000,
            cost_price=99_000,
            price=100_000,
            asset_class="债券",
        )
        self.svc.set_portfolio_targets({"股票": 6000, "债券": 4000})
        report = self.svc.portfolio_rebalance()
        self.assertEqual(report["total"], 1_000_000)
        rows = {row["asset_class"]: row for row in report["rows"]}
        self.assertEqual(rows["股票"]["current_bp"], 6000)
        self.assertEqual(rows["债券"]["current_bp"], 4000)
        self.assertEqual(rows["股票"]["rebalance"], 0)
        self.assertEqual(report["realized"], 50_000)
        self.assertEqual(report["dividends"], 20_000)

        self.svc.set_portfolio_targets({"股票": 7000, "债券": 3000})
        rows = {row["asset_class"]: row for row in self.svc.portfolio_rebalance()["rows"]}
        self.assertEqual(rows["股票"]["rebalance"], 100_000)
        self.assertEqual(rows["债券"]["rebalance"], -100_000)

    def test_portfolio_targets_validation(self) -> None:
        with self.assertRaises(ValueError):
            self.svc.set_portfolio_targets({"股票": 5000})
        with self.assertRaises(ValueError):
            self.svc.set_portfolio_targets({"股票": 9000, "债券": 2000})
        with self.assertRaises(ValueError):
            self.svc.set_portfolio_targets({})
        with self.assertRaises(ValueError):
            self.svc.set_portfolio_targets({"股票": -1, "债券": 10001})

    def test_uncategorized_holdings_appear_in_rebalance(self) -> None:
        account = self.repo.add_account("证券账户", "investment", 0)
        self.repo.add_holding(
            account,
            "现金管理",
            quantity_units=1_000_000,
            cost_price=100_000,
            price=100_000,
        )
        report = self.svc.portfolio_rebalance()
        self.assertEqual(report["rows"][0]["asset_class"], "未分类")
        self.assertEqual(report["rows"][0]["current_bp"], 10000)
        self.assertFalse(report["has_targets"])

    def test_saved_filter_view_state_roundtrip(self) -> None:
        raw = '[{"name": "餐饮本月", "kind": "expense", "search": "午餐"}]'
        self.svc.set_view_state("transactions:saved_filters", raw)
        self.assertEqual(
            self.svc.view_state("transactions:saved_filters"),
            raw,
        )
        self.assertEqual(month_of(today_iso()), today_iso()[:7])


if __name__ == "__main__":
    unittest.main()
