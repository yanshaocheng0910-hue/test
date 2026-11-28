"""Explicit scheduled simulation costs applied to the native exchange account."""
from decimal import Decimal
import pandas as pd
from nautilus_trader.model.currencies import USDT
from nautilus_trader.model.objects import Money
from .native_models import ExecutionModule
from .event_data import utc_ns


class ScheduledCosts(ExecutionModule):
    def __init__(self, events, cache, instrument_id):
        super().__init__()
        self.events = [e for e in events if e["kind"] in {"funding", "gas"}]
        self.cache_ref = cache
        self.instrument_id = instrument_id
        self.cursor = 0
        self.ledger = []

    def process(self, ts_now):
        while self.cursor < len(self.events):
            event = self.events[self.cursor]
            if utc_ns(event["available_at"]) > ts_now:
                break
            payload = event["payload"]
            quantity = sum((Decimal(str(p.signed_qty)) for p in self.cache_ref.positions_open(instrument_id=self.instrument_id)), Decimal(0))
            quantity = Decimal(str(quantity))
            if event["kind"] == "funding":
                amount = quantity * Decimal(str(payload["mark_price"])) * Decimal(str(payload["rate"]))
            else:
                amount = Decimal(str(payload["amount"]))
            # Pinned Money.__init__ converts even Decimal/string to float. from_str
            # instead uses Decimal -> currency precision ROUND_HALF_EVEN -> raw integer.
            adjustment = Money.from_str(f"{-amount:f} {USDT.code}")
            before = self.exchange.get_account().balance_total(USDT).as_decimal()
            if adjustment.as_decimal() != 0:
                self.exchange.adjust_account(adjustment)
            after = self.exchange.get_account().balance_total(USDT).as_decimal()
            if after - before != adjustment.as_decimal():
                raise RuntimeError("Native scheduled cost account adjustment did not reconcile")
            self.ledger.append({
                "id": event["id"], "kind": event["kind"], "event_time": event["event_time"],
                "available_at": event["available_at"], "applied_at": pd.Timestamp(int(ts_now),unit="ns",tz="UTC").isoformat(), "currency": "USDT",
                "position_quantity": float(quantity), "amount": float(-(after-before)),
                "account_delta": float(after-before), "balance_before": float(before),
                "balance_after": float(after), "rate": payload.get("rate"),
                "mark_price": payload.get("mark_price"), "reference": payload["reference"],
                "native_account_adjusted": True,
            })
            self.cursor += 1

    def reset(self):
        self.cursor = 0
        self.ledger = []
