"""Application service: writes go through here and notify the UI."""

from __future__ import annotations

from dataclasses import asdict
from datetime import date as date_cls
from datetime import datetime, timedelta
from pathlib import Path
import json
import mimetypes
import shutil
import uuid

from PySide6.QtCore import QObject, Signal

from . import csv_io
from .backup import (
    create_backup as _create_backup,
    create_full_backup as _create_full_backup,
    list_backups,
    quick_check,
    recovery_drill as _recovery_drill,
    restore_backup as _restore_backup,
    restore_full_backup as _restore_full_backup,
    verify_full_backup as _verify_full_backup,
)
from .dates import today_iso
from .insights import FinancialHealth, FixedCost, detect_fixed_costs, financial_health
from .models import (
    AppNotification,
    AccountValuation,
    Attachment,
    BulkResult,
    CategoryRule,
    CsvRule,
    FixedAsset,
    ForecastPoint,
    Holding,
    HoldingsSummary,
    ImportResult,
    Reconciliation,
    RecurringTransaction,
    SavingsGoal,
    Tag,
    TermDeposit,
    TransactionBalance,
    TransactionFilter,
)
from .money import CURRENCIES, format_cents, format_compact, format_percentage
from .paths import attachment_path, attachments_dir
from .rates import RateSnapshot, RateStore
from .quotes import QUOTE_CURRENCIES, Quote, fetch_quotes, normalize_symbol
from .repository import Repository


class FinanceService(QObject):
    """Thin command layer around :class:`Repository`.

    Every mutating operation emits ``changed`` exactly once so widgets can
    refresh without any manual bookkeeping.
    """

    changed = Signal()

    def __init__(
        self,
        repository: Repository,
        currency: str = "CNY",
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self.repo = repository
        self.rate_store: RateStore = repository.rates
        self._currency = currency if currency in CURRENCIES else "CNY"
        repository.set_base_currency(self._currency)

    # -------------------------------------------------------------- formatting
    @property
    def currency(self) -> str:
        return self._currency

    @property
    def symbol(self) -> str:
        return CURRENCIES[self._currency]["symbol"]

    def set_currency(self, code: str) -> None:
        if code not in CURRENCIES:
            raise ValueError("不支持的币种")
        if code == self._currency:
            return
        if code != "CNY" and not self.rate_store.has_rates():
            raise ValueError("请先在“汇率”区域更新汇率，再切换基准币种")
        self._currency = code
        self.repo.set_base_currency(code)
        self.changed.emit()

    def format(self, cents: int, *, plus: bool = False) -> str:
        return format_cents(cents, self.symbol, plus=plus)

    def format_money(self, cents: int, currency: str, *, plus: bool = False) -> str:
        symbol = CURRENCIES.get(currency, CURRENCIES["CNY"])["symbol"]
        return format_cents(cents, symbol, plus=plus)

    def format_compact(self, cents: int) -> str:
        return format_compact(cents, self.symbol)

    def percent(self, part: int, total: int, digits: int = 1) -> str:
        return format_percentage(part, total, digits)

    def to_base(self, cents: int, currency: str, day: str | None = None) -> int:
        return self.repo._to_base(cents, currency, day)

    def available_balance(
        self, account_id: int, exclude_transaction_id: int | None = None
    ) -> int:
        return self.repo.available_balance(account_id, exclude_transaction_id)

    def refresh(self) -> None:
        self.changed.emit()

    # ------------------------------------------------------------------ rates
    def refresh_rates(self, *, force: bool = False) -> RateSnapshot | None:
        snapshot = self.rate_store.refresh(force=force)
        if snapshot is not None:
            self.changed.emit()
        return snapshot

    def rate_summary(self) -> str:
        latest = self.rate_store.latest_date()
        if not latest:
            return "尚未更新汇率"
        error = self.rate_store.last_error()
        if error:
            return f"使用缓存汇率 {latest}（更新失败）"
        return f"汇率日期 {latest}"

    # ------------------------------------------------------------ market quotes
    def quote_symbols(self) -> list[str]:
        symbols = {
            normalize_symbol(item.symbol)
            for item in self.repo.holdings()
            if item.quantity_units > 0 and item.currency in QUOTE_CURRENCIES
        }
        return sorted(symbol for symbol in symbols if symbol)

    def quote_cache(self) -> tuple[list[Quote], str]:
        raw = self.repo.meta_get("quotes/cache", "")
        if not raw:
            return [], ""
        try:
            data = json.loads(raw)
            quotes = [Quote(**item) for item in data.get("quotes", [])]
        except (TypeError, ValueError, KeyError):
            return [], ""
        return quotes, str(data.get("fetched_at", ""))

    def refresh_quotes(self, symbols: list[str] | None = None) -> list[Quote]:
        quotes = self.fetch_market_quotes(symbols)
        self.apply_market_quotes(quotes)
        return quotes

    def fetch_market_quotes(self, symbols: list[str] | None = None) -> list[Quote]:
        """Network-only part, safe to call from a worker thread."""
        codes = symbols if symbols is not None else self.quote_symbols()
        return fetch_quotes(codes)

    def apply_market_quotes(self, quotes: list[Quote]) -> None:
        """Apply fetched prices on the GUI thread, then cache and notify."""
        by_symbol = {quote.symbol: quote for quote in quotes}
        for holding in self.repo.holdings():
            if holding.currency not in QUOTE_CURRENCIES:
                continue
            quote = by_symbol.get(normalize_symbol(holding.symbol))
            if (
                quote is not None
                and quote.currency == holding.currency
                and quote.price != holding.price
            ):
                self.repo.update_holding_price(holding.id, quote.price)
        fetched_at = datetime.now().isoformat(timespec="seconds")
        self.repo.meta_set(
            "quotes/cache",
            json.dumps(
                {
                    "fetched_at": fetched_at,
                    "quotes": [asdict(quote) for quote in quotes],
                },
                ensure_ascii=False,
            ),
        )
        self.changed.emit()

    # ------------------------------------------------------------ templates
    def transaction_templates(self):
        return self.repo.transaction_templates()

    def get_transaction_template(self, template_id: int):
        return self.repo.get_transaction_template(template_id)

    def add_transaction_template(self, name: str, **fields) -> int:
        template_id = self.repo.add_transaction_template(name, **fields)
        self.changed.emit()
        return template_id

    def update_transaction_template(self, template_id: int, **fields) -> None:
        self.repo.update_transaction_template(template_id, **fields)
        self.changed.emit()

    def delete_transaction_template(self, template_id: int) -> None:
        self.repo.delete_transaction_template(template_id)
        self.changed.emit()

    # ------------------------------------------------------------ transactions
    def add_transaction(self, **fields) -> int:
        transaction_id = self.repo.add_transaction(**fields)
        self.changed.emit()
        return transaction_id

    def update_transaction(self, transaction_id: int, **fields) -> None:
        self.repo.update_transaction(transaction_id, **fields)
        self.changed.emit()

    def delete_transaction(self, transaction_id: int) -> None:
        self.repo.delete_transaction(transaction_id)
        self.changed.emit()

    def bulk_update_transactions(
        self,
        transaction_ids: list[int],
        *,
        category_id: int | None = None,
        add_tags: list[str] | None = None,
        remove_tags: list[str] | None = None,
    ) -> BulkResult:
        selected = len(transaction_ids)
        updated = self.repo.bulk_update_transactions(
            transaction_ids,
            category_id=category_id,
            add_tags=add_tags,
            remove_tags=remove_tags,
        )
        if updated:
            self.changed.emit()
        return BulkResult(
            updated=updated,
            skipped=max(0, selected - updated),
            message=f"已更新 {updated} 笔交易",
        )

    def has_undo(self) -> bool:
        return self.repo.has_undo()

    def undo_last(self) -> str:
        message = self.repo.undo_last()
        if message:
            self.changed.emit()
        return message

    # --------------------------------------------------------- core planning
    def save_debt(
        self, account_id: int, **fields
    ) -> int:
        account_id = self.repo.save_debt(account_id, **fields)
        self.changed.emit()
        return account_id

    def delete_debt(self, account_id: int) -> None:
        self.repo.delete_debt(account_id)
        self.changed.emit()

    def debt_payments(self, account_id: int | None = None):
        return self.repo.debt_payments(account_id)

    def debt_payment_preview(self, account_id: int, amount: int) -> dict[str, int]:
        return self.repo.debt_payment_preview(account_id, amount)

    def record_debt_payment(self, account_id: int, **fields) -> dict[str, object]:
        result = self.repo.record_debt_payment(account_id, **fields)
        self.changed.emit()
        return result

    def add_planned_transaction(self, **fields) -> int:
        planned_id = self.repo.add_planned_transaction(**fields)
        self.changed.emit()
        return planned_id

    def update_planned_transaction(self, planned_id: int, **fields) -> None:
        self.repo.update_planned_transaction(planned_id, **fields)
        self.changed.emit()

    def confirm_planned_transaction(self, planned_id: int) -> int:
        transaction_id = self.repo.confirm_planned_transaction(planned_id)
        self.changed.emit()
        return transaction_id

    def cancel_planned_transaction(self, planned_id: int) -> None:
        self.repo.cancel_planned_transaction(planned_id)
        self.changed.emit()

    def delete_planned_transaction(self, planned_id: int) -> None:
        self.repo.delete_planned_transaction(planned_id)
        self.changed.emit()

    def add_receivable(self, **fields) -> int:
        receivable_id = self.repo.add_receivable(**fields)
        self.changed.emit()
        return receivable_id

    def settle_receivable(self, receivable_id: int) -> None:
        self.repo.settle_receivable(receivable_id)
        self.changed.emit()

    def reopen_receivable(self, receivable_id: int) -> None:
        self.repo.reopen_receivable(receivable_id)
        self.changed.emit()

    def delete_receivable(self, receivable_id: int) -> None:
        self.repo.delete_receivable(receivable_id)
        self.changed.emit()

    def record_fixed_asset_valuation(
        self, asset_id: int, value: int, valued_on: str, note: str = ""
    ) -> None:
        self.repo.record_fixed_asset_valuation(asset_id, value, valued_on, note)
        self.changed.emit()

    # ---------------------------------------------------------- category rules
    def category_rules(self) -> list[CategoryRule]:
        return self.repo.category_rules()

    def add_category_rule(
        self,
        pattern: str,
        kind: str,
        category_id: int,
        tags: list[str] | None = None,
        *,
        amount_min: int | None = None,
        amount_max: int | None = None,
        account_id: int | None = None,
    ) -> int:
        rule_id = self.repo.add_category_rule(
            pattern,
            kind,
            category_id,
            tags,
            amount_min=amount_min,
            amount_max=amount_max,
            account_id=account_id,
        )
        self.changed.emit()
        return rule_id

    def update_category_rule(
        self,
        rule_id: int,
        *,
        pattern: str | None = None,
        category_id: int | None = None,
        tags: list[str] | None = None,
        amount_min: int | None = None,
        amount_max: int | None = None,
        account_id: int | None = None,
    ) -> None:
        self.repo.update_category_rule(
            rule_id,
            pattern=pattern,
            category_id=category_id,
            tags=tags,
            amount_min=amount_min,
            amount_max=amount_max,
            account_id=account_id,
        )
        self.changed.emit()

    def delete_category_rule(self, rule_id: int) -> None:
        self.repo.delete_category_rule(rule_id)
        self.changed.emit()

    def match_category_rule(
        self,
        payee: str,
        kind: str,
        *,
        amount: int | None = None,
        account_id: int | None = None,
    ) -> CategoryRule | None:
        return self.repo.match_category_rule(
            payee, kind, amount=amount, account_id=account_id
        )

    def record_rule_hit(self, rule_id: int) -> None:
        self.repo.record_rule_hit(rule_id)

    def learn_category_rules(self, min_count: int = 2) -> int:
        created = self.repo.learn_category_rules(min_count)
        if created:
            self.changed.emit()
        return created

    def apply_rule_tags_to_history(self, rule_id: int | None = None) -> int:
        changed = self.repo.apply_rule_tags_to_history(rule_id)
        if changed:
            self.changed.emit()
        return changed

    # ------------------------------------------------------------------ backup
    def create_backup(self, *, keep: int = 10) -> Path:
        return _create_backup(self.repo.db, keep=keep)

    def backups(self) -> list[Path]:
        return list_backups(self.repo.db.path)

    def check_integrity(self) -> tuple[bool, str]:
        return quick_check(self.repo.db)

    def restore_backup(self, source: str | Path) -> None:
        _restore_backup(self.repo.db, source)
        self.rate_store = self.repo.rates
        self.changed.emit()

    def create_full_backup(self, *, password: str | None = None) -> Path:
        return _create_full_backup(self.repo.db, password=password)

    def verify_full_backup(self, path: str | Path, *, password: str | None = None):
        return _verify_full_backup(path, password=password)

    def restore_full_backup(self, path: str | Path, *, password: str | None = None):
        info = _restore_full_backup(self.repo.db, path, password=password)
        self.rate_store = self.repo.rates
        self.changed.emit()
        return info

    def recovery_drill(self, *, password: str | None = None):
        return _recovery_drill(self.repo.db, password=password)

    def transaction_balances(
        self, transaction_ids: list[int]
    ) -> dict[int, TransactionBalance]:
        return self.repo.transaction_balances(transaction_ids)

    # ---------------------------------------------------------------- accounts
    def add_account(
        self,
        name: str,
        type_: str,
        opening_balance: int = 0,
        note: str = "",
        currency: str = "CNY",
    ) -> int:
        if currency != "CNY" and not self.rate_store.has_rates():
            raise ValueError("请先在设置中更新汇率，再创建外币账户")
        account_id = self.repo.add_account(
            name, type_, opening_balance, note, currency=currency
        )
        self.changed.emit()
        return account_id

    def update_account(self, account_id: int, **fields) -> None:
        currency = fields.get("currency")
        if currency and currency != "CNY" and not self.rate_store.has_rates():
            raise ValueError("请先在设置中更新汇率，再使用外币账户")
        self.repo.update_account(account_id, **fields)
        self.changed.emit()

    def delete_account(self, account_id: int) -> None:
        self.repo.delete_account(account_id)
        self.changed.emit()

    def set_account_archived(self, account_id: int, archived: bool) -> None:
        self.repo.set_account_archived(account_id, archived)
        self.changed.emit()

    def fixed_assets(self) -> list[FixedAsset]:
        return self.repo.fixed_assets()

    def add_fixed_asset(
        self,
        name: str,
        type_: str,
        purchase_price: int,
        current_value: int,
        valuation_date: str,
        *,
        currency: str = "CNY",
        note: str = "",
    ) -> int:
        asset_id = self.repo.add_fixed_asset(
            name,
            type_,
            purchase_price,
            current_value,
            valuation_date,
            currency=currency,
            note=note,
        )
        self.changed.emit()
        return asset_id

    def update_fixed_asset(
        self,
        asset_id: int,
        *,
        name: str,
        type_: str,
        purchase_price: int,
        current_value: int,
        valuation_date: str,
        currency: str = "CNY",
        note: str = "",
    ) -> None:
        self.repo.update_fixed_asset(
            asset_id,
            name=name,
            type_=type_,
            purchase_price=purchase_price,
            current_value=current_value,
            valuation_date=valuation_date,
            currency=currency,
            note=note,
        )
        self.changed.emit()

    def delete_fixed_asset(self, asset_id: int) -> None:
        self.repo.delete_fixed_asset(asset_id)
        self.changed.emit()

    def valuations(
        self, account_id: int, *, limit: int | None = None
    ) -> list[AccountValuation]:
        return self.repo.valuations(account_id, limit=limit)

    def set_valuation(
        self, account_id: int, day: str, value: int, note: str = ""
    ) -> int:
        valuation_id = self.repo.set_valuation(account_id, day, value, note)
        self.changed.emit()
        return valuation_id

    def update_valuation(
        self, valuation_id: int, day: str, value: int, note: str = ""
    ) -> None:
        self.repo.update_valuation(valuation_id, day, value, note)
        self.changed.emit()

    def delete_valuation(self, valuation_id: int) -> None:
        self.repo.delete_valuation(valuation_id)
        self.changed.emit()

    # --------------------------------------------------------------- recurring
    def recurring_rules(
        self, *, active_only: bool = False
    ) -> list[RecurringTransaction]:
        return self.repo.recurring_rules(active_only=active_only)

    def due_recurring(self, day: str | None = None) -> list[RecurringTransaction]:
        return self.repo.due_recurring(day)

    def add_recurring(self, **fields) -> int:
        recurring_id = self.repo.add_recurring(**fields)
        self.changed.emit()
        return recurring_id

    def update_recurring(self, recurring_id: int, **fields) -> None:
        self.repo.update_recurring(recurring_id, **fields)
        self.changed.emit()

    def delete_recurring(self, recurring_id: int) -> None:
        self.repo.delete_recurring(recurring_id)
        self.changed.emit()

    def set_recurring_active(self, recurring_id: int, active: bool) -> None:
        self.repo.set_recurring_active(recurring_id, active)
        self.changed.emit()

    def post_recurring(self, recurring_id: int) -> int:
        transaction_id = self.repo.post_recurring(recurring_id)
        self.changed.emit()
        return transaction_id

    def post_all_due_recurring(self, day: str | None = None) -> int:
        day = day or today_iso()
        count = 0
        for rule in self.repo.due_recurring(day):
            for _ in range(120):
                current = self.repo.get_recurring(rule.id)
                if not current.active or current.next_date > day:
                    break
                self.repo.post_recurring(rule.id)
                count += 1
        if count:
            self.changed.emit()
        return count

    def auto_post_recurring(self, day: str | None = None) -> int:
        posted = self.repo.auto_post_recurring(day)
        if posted:
            self.changed.emit()
            self.repo.add_notification(
                f"auto-post:{today_iso()}:{posted}",
                "info",
                "定期账目已自动入账",
                f"共 {posted} 笔，已写入收支",
                "recurring",
            )
        return posted

    # --------------------------------------------------------- notifications
    def notifications(self, *, limit: int = 50) -> list[AppNotification]:
        return self.repo.notifications(limit=limit)

    def unread_notifications(self) -> int:
        return self.repo.unread_notification_count()

    def mark_notification_read(self, notification_id: int) -> None:
        self.repo.mark_notification_read(notification_id)

    def mark_all_notifications_read(self) -> None:
        self.repo.mark_all_notifications_read()
        self.changed.emit()

    def clear_notifications(self) -> None:
        self.repo.clear_read_notifications()
        self.changed.emit()

    def refresh_alerts(self, day: str | None = None) -> int:
        """Turn currently due items into idempotent notifications."""
        day = day or today_iso()
        horizon = (date_cls.fromisoformat(day) + timedelta(days=7)).isoformat()
        created = 0

        def add(key: str, kind: str, title: str, body: str, link: str) -> None:
            nonlocal created
            created += int(self.repo.add_notification(key, kind, title, body, link))

        for rule in self.repo.due_recurring(day):
            if rule.auto_post:
                continue
            add(
                f"recurring:{rule.id}:{rule.next_date}",
                "due",
                f"待确认定期账目：{rule.title}",
                f"{rule.next_date} 到期，确认后写入收支",
                "recurring",
            )
        for item in self.repo.planned_transactions(status="planned"):
            if day <= item.date <= horizon:
                add(
                    f"planned:{item.id}:{item.date}",
                    "planned",
                    f"计划支出临近：{item.title if hasattr(item, 'title') else item.payee or item.category_name}",
                    f"{item.date} · 待确认",
                    "planned",
                )
        for item in self.repo.receivables(status="open"):
            if item.due_date and item.due_date < day:
                add(
                    f"receivable:{item.id}:{item.due_date}",
                    "overdue",
                    f"逾期未结：{item.counterparty}",
                    f"应结日 {item.due_date}",
                    "receivables",
                )
        for line in self.repo.budget_lines(day[:7]):
            budget = line.amount + line.rollover
            if budget > 0 and line.spent > budget:
                add(
                    f"budget:{day[:7]}:{line.category_id}",
                    "budget",
                    f"预算超支：{line.name}",
                    f"已用 {line.spent / 100:.2f} / 预算 {budget / 100:.2f}",
                    "budgets",
                )
        for goal in self.repo.savings_goals():
            forecast = self.repo.savings_goal_forecast(goal.id)
            if forecast["remaining"] and not forecast["on_track"]:
                add(
                    f"goal:{goal.id}:{goal.target_date}",
                    "goal",
                    f"储蓄目标可能延期：{goal.name}",
                    "按近 3 个月结余速度，预计无法在目标日前达成",
                    "savings",
                )
        return created

    # ------------------------------------------------------------- budgeting
    def copy_budgets(self, from_month: str, to_month: str) -> int:
        copied = self.repo.copy_budgets(from_month, to_month)
        if copied:
            self.changed.emit()
        return copied

    def monthly_surplus(self, months: int = 3) -> int:
        return self.repo.average_monthly_surplus(months)

    # ---------------------------------------------------------------- savings
    def savings_goal_forecast(self, goal_id: int) -> dict[str, object]:
        return self.repo.savings_goal_forecast(goal_id)

    # ----------------------------------------------------------- data health
    def health_checks(self) -> list[dict[str, object]]:
        return self.repo.data_health()

    # ------------------------------------------------------------ view state
    def view_state(self, key: str) -> str:
        return self.repo.meta_get(f"view:{key}", "")

    def set_view_state(self, key: str, value: str) -> None:
        self.repo.meta_set(f"view:{key}", value)

    # -------------------------------------------------------------- investing
    def benchmark_rate_bp(self) -> int:
        try:
            return int(self.repo.meta_get("invest:benchmark_bp", "0") or 0)
        except ValueError:
            return 0

    def set_benchmark_rate_bp(self, bp: int) -> None:
        self.repo.meta_set("invest:benchmark_bp", str(int(bp)))
        self.changed.emit()

    def portfolio_targets(self) -> dict[str, int]:
        raw = self.repo.meta_get("invest:targets", "")
        if not raw:
            return {}
        try:
            data = json.loads(raw)
        except (TypeError, ValueError):
            return {}
        if not isinstance(data, dict):
            return {}
        targets: dict[str, int] = {}
        for name, value in data.items():
            try:
                bp = int(value)
            except (TypeError, ValueError):
                continue
            name = str(name).strip()[:40]
            if name and 0 <= bp <= 10_000:
                targets[name] = bp
        return targets

    def set_portfolio_targets(self, targets: dict[str, int]) -> None:
        clean: dict[str, int] = {}
        for name, value in targets.items():
            name = str(name).strip()[:40]
            if not name:
                continue
            bp = int(value)
            if bp < 0 or bp > 10_000:
                raise ValueError("目标比例应在 0% 到 100% 之间")
            clean[name] = bp
        if sum(clean.values()) != 10_000:
            raise ValueError("资产配置目标合计必须为 100%")
        self.repo.meta_set(
            "invest:targets", json.dumps(clean, ensure_ascii=False)
        )
        self.changed.emit()

    def portfolio_rebalance(self) -> dict[str, object]:
        """Market value by asset class, with target and rebalance amounts."""
        holdings = self.repo.holdings()
        markets: dict[str, int] = {}
        realized = 0
        dividends = 0
        for holding in holdings:
            name = (holding.asset_class or "未分类").strip()[:40] or "未分类"
            markets[name] = markets.get(name, 0) + holding.market_value
            realized += holding.realized_profit
            dividends += holding.dividends
        total = sum(markets.values())
        targets = self.portfolio_targets()
        rows: list[dict[str, object]] = []
        for name in sorted(set(markets) | set(targets)):
            market = markets.get(name, 0)
            target_bp = targets.get(name, 0)
            current_bp = round(market * 10_000 / total) if total else 0
            target_amount = (total * target_bp + 5_000) // 10_000
            rows.append(
                {
                    "asset_class": name,
                    "market": market,
                    "current_bp": current_bp,
                    "target_bp": target_bp,
                    "target_amount": target_amount,
                    "rebalance": target_amount - market,
                }
            )
        rows.sort(key=lambda row: (-int(row["market"]), str(row["asset_class"])))
        return {
            "total": total,
            "rows": rows,
            "realized": realized,
            "dividends": dividends,
            "targets": targets,
            "has_targets": bool(targets),
        }

    # ------------------------------------------------------------- planned
    def planned_transactions(self, *, status: str | None = None):
        return self.repo.planned_transactions(status=status)

    # ---------------------------------------------------------- reconciliation
    def reconciliations(
        self, account_id: int, *, limit: int = 50
    ) -> list[Reconciliation]:
        return self.repo.reconciliations(account_id, limit=limit)

    def reconcile_account(
        self,
        account_id: int,
        statement_balance: int,
        *,
        day: str | None = None,
        note: str = "",
    ) -> Reconciliation:
        reconciliation = self.repo.reconcile_account(
            account_id, statement_balance, day=day, note=note
        )
        self.changed.emit()
        return reconciliation

    def delete_reconciliation(self, reconciliation_id: int) -> None:
        self.repo.delete_reconciliation(reconciliation_id)
        self.changed.emit()

    # -------------------------------------------------------------- categories
    def add_category(self, name: str, kind: str, color: str = "#95A0B5") -> int:
        category_id = self.repo.add_category(name, kind, color)
        self.changed.emit()
        return category_id

    def update_category(self, category_id: int, **fields) -> None:
        self.repo.update_category(category_id, **fields)
        self.changed.emit()

    def delete_category(self, category_id: int) -> str:
        fallback = self.repo.delete_category(category_id)
        self.changed.emit()
        return fallback

    # ----------------------------------------------------------------- budgets
    def set_budget(
        self, month: str, category_id: int, amount: int, rollover: bool = False
    ) -> None:
        self.repo.upsert_budget(month, category_id, amount, rollover)
        self.changed.emit()

    def delete_budget(self, budget_id: int) -> None:
        self.repo.delete_budget(budget_id)
        self.changed.emit()

    def annual_budget(self, year: int) -> dict[str, object]:
        """Return the annual limit, actual spend and a straight-line forecast."""
        year = int(year)
        if year < 2000 or year > 2100:
            raise ValueError("年份无效")
        raw = self.repo.meta_get(f"budget:annual:{year}", "")
        try:
            budget = max(0, int(raw)) if raw else 0
        except ValueError:
            budget = 0
        months: list[dict[str, object]] = []
        spent = 0
        for month_number in range(1, 13):
            month = f"{year}-{month_number:02d}"
            expense = int(self.repo.month_stats(month).expense)
            spent += expense
            months.append({"month": month, "spent": expense})
        current = date_cls.today()
        if year < current.year:
            elapsed = 12
        elif year > current.year:
            elapsed = 0
        else:
            elapsed = current.month
        projected = round(spent / elapsed * 12) if elapsed else spent
        return {
            "year": year,
            "budget": budget,
            "spent": spent,
            "remaining": budget - spent,
            "ratio": (spent / budget) if budget else 0.0,
            "projected": projected,
            "months": months,
        }

    def set_annual_budget(self, year: int, amount: int) -> None:
        year = int(year)
        if year < 2000 or year > 2100:
            raise ValueError("年份无效")
        amount = int(amount)
        if amount < 0:
            raise ValueError("年度预算不能为负数")
        self.repo.meta_set(f"budget:annual:{year}", str(amount))
        self.changed.emit()

    # --------------------------------------------------------------- holdings
    def holdings(self, account_id: int | None = None) -> list[Holding]:
        return self.repo.holdings(account_id)

    def holdings_summary(self, account_id: int | None = None) -> HoldingsSummary:
        return self.repo.holdings_summary(account_id)

    def fixed_costs(self, months: int = 12) -> list[FixedCost]:
        return detect_fixed_costs(self.repo.expense_history(months))

    def financial_health(self, month: str | None = None) -> FinancialHealth:
        return financial_health(self.repo, month)

    def tag_breakdown(self, month: str | None = None, kind: str = "expense"):
        return self.repo.tag_breakdown(month, kind)

    def daily_expense(self, month: str):
        return self.repo.daily_expense(month)

    def range_report(self, start_date: str, end_date: str, dimension: str = "category"):
        return self.repo.range_report(start_date, end_date, dimension)

    def add_holding(self, account_id: int, name: str, **fields) -> int:
        holding_id = self.repo.add_holding(account_id, name, **fields)
        self.changed.emit()
        return holding_id

    def update_holding(self, holding_id: int, **fields) -> None:
        self.repo.update_holding(holding_id, **fields)
        self.changed.emit()

    def portfolio_xirr(self, account_id: int | None = None) -> float | None:
        return self.repo.portfolio_xirr(account_id)

    def investment_trades(self, account_id: int | None = None):
        return self.repo.investment_trades(account_id)

    def investment_lots(self, account_id: int | None = None):
        return self.repo.investment_lots(account_id)

    def record_investment_trade(self, account_id: int, **fields) -> int:
        trade_id = self.repo.record_investment_trade(account_id, **fields)
        self.changed.emit()
        return trade_id

    def delete_holding(self, holding_id: int) -> None:
        self.repo.delete_holding(holding_id)
        self.changed.emit()

    def set_cash_balance(self, account_id: int, target: int) -> int:
        value = self.repo.set_cash_balance(account_id, target)
        self.changed.emit()
        return value

    def sync_holdings_value(self, account_id: int, day: str | None = None) -> int:
        summary = self.repo.holdings_summary(account_id)
        if not summary.count:
            raise ValueError("请先添加持仓")
        account = self.repo.get_account(account_id)
        # ``adjustment`` is added back by the balance query, so exclude it
        # from the snapshot to avoid counting it twice.
        cash = account.cash_balance - account.adjustment
        snapshot = cash + summary.market
        total = snapshot + account.adjustment
        self.repo.set_valuation(
            account_id,
            day or today_iso(),
            snapshot,
            "按持仓市值更新",
        )
        self.changed.emit()
        return total

    # ---------------------------------------------------------------- savings
    def savings_goals(self, *, include_archived: bool = False) -> list[SavingsGoal]:
        return self.repo.savings_goals(include_archived=include_archived)

    def add_savings_goal(self, name: str, target_amount: int, **fields) -> int:
        goal_id = self.repo.add_savings_goal(name, target_amount, **fields)
        self.changed.emit()
        return goal_id

    def update_savings_goal(self, goal_id: int, **fields) -> None:
        self.repo.update_savings_goal(goal_id, **fields)
        self.changed.emit()

    def add_goal_funds(self, goal_id: int, delta: int) -> None:
        self.repo.add_goal_funds(goal_id, delta)
        self.changed.emit()

    def delete_savings_goal(self, goal_id: int) -> None:
        self.repo.delete_savings_goal(goal_id)
        self.changed.emit()

    # ----------------------------------------------------------- term deposits
    def term_deposits(self, *, include_closed: bool = True) -> list[TermDeposit]:
        return self.repo.term_deposits(include_closed=include_closed)

    def matured_term_deposits(self) -> list[TermDeposit]:
        return self.repo.matured_term_deposits()

    def add_term_deposit(self, name: str, principal: int, **fields) -> int:
        deposit_id = self.repo.add_term_deposit(name, principal, **fields)
        self.changed.emit()
        return deposit_id

    def close_term_deposit(self, deposit_id: int, **fields) -> dict[str, object]:
        result = self.repo.close_term_deposit(deposit_id, **fields)
        self.changed.emit()
        return result

    # --------------------------------------------------------------- forecast
    def cash_flow_forecast(
        self, months: int = 6, start_month: str | None = None
    ) -> list[ForecastPoint]:
        return self.repo.cash_flow_forecast(months, start_month)

    def liquid_balance(self) -> int:
        return self.repo.liquid_balance()

    # -------------------------------------------------------------- data tools
    def import_csv(
        self,
        path: str | Path,
        *,
        rule: CsvRule | None = None,
        dedup: bool = True,
        default_account_id: int | None = None,
        apply_rules: bool = True,
    ) -> ImportResult:
        result = csv_io.import_csv(
            self.repo,
            path,
            rule=rule,
            dedup=dedup,
            default_account_id=default_account_id,
            apply_rules=apply_rules,
        )
        if result.imported:
            self.changed.emit()
        return result

    def import_headers(self, path: str | Path) -> list[str]:
        return csv_io.read_headers(path)

    def csv_rules(self) -> list[CsvRule]:
        return self.repo.csv_rules()

    def add_csv_rule(
        self,
        name: str,
        mapping: dict[str, str],
        *,
        dedup: bool = True,
    ) -> int:
        rule_id = self.repo.add_csv_rule(name, mapping=mapping, dedup=dedup)
        self.changed.emit()
        return rule_id

    def update_csv_rule(
        self,
        rule_id: int,
        name: str,
        mapping: dict[str, str],
        *,
        dedup: bool = True,
    ) -> None:
        self.repo.update_csv_rule(rule_id, name=name, mapping=mapping, dedup=dedup)
        self.changed.emit()

    def delete_csv_rule(self, rule_id: int) -> None:
        self.repo.delete_csv_rule(rule_id)
        self.changed.emit()

    def tags(self) -> list[Tag]:
        return self.repo.tags()

    def set_transaction_metadata(
        self,
        transaction_id: int,
        *,
        splits: list[tuple[int, int, str]] | None = None,
        tags: list[str] | None = None,
    ) -> None:
        self.repo.set_transaction_metadata(transaction_id, splits=splits, tags=tags)
        self.changed.emit()

    def attachments(self, transaction_id: int) -> list[Attachment]:
        return self.repo.attachments(transaction_id)

    def add_attachment(self, transaction_id: int, source: str | Path) -> int:
        source = Path(source)
        if not source.is_file():
            raise ValueError("附件文件不存在")
        attachments_dir()
        suffix = source.suffix[:20]
        stored_name = f"{uuid.uuid4().hex}{suffix}"
        target = attachment_path(stored_name)
        try:
            shutil.copy2(source, target)
        except OSError as exc:
            raise ValueError(f"无法复制附件：{exc}") from None
        try:
            attachment_id = self.repo.add_attachment(
                transaction_id,
                filename=source.name[:255],
                stored_name=stored_name,
                mime_type=mimetypes.guess_type(source.name)[0] or "",
                size=target.stat().st_size,
            )
        except Exception:
            target.unlink(missing_ok=True)
            raise
        self.changed.emit()
        return attachment_id

    def delete_attachment(self, attachment_id: int) -> None:
        attachment = self.repo.delete_attachment(attachment_id)
        attachment_path(attachment.stored_name).unlink(missing_ok=True)
        self.changed.emit()

    def attachment_file(self, attachment: Attachment) -> Path:
        return attachment_path(attachment.stored_name)

    def export_csv(
        self, path: str | Path, filters: TransactionFilter | None = None
    ) -> int:
        return csv_io.export_csv(self.repo, path, filters)

    def seed_demo(self) -> None:
        from .demo import seed_demo

        seed_demo(self.repo)
        self.changed.emit()

    def clear_all(self) -> None:
        self.repo.clear_all(seed_defaults=True)
        self.changed.emit()
