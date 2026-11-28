"""Reproduce specific review hypotheses; synthetic fixtures are NOT live validation."""
import copy
from decimal import Decimal, ROUND_HALF_EVEN
from types import SimpleNamespace
import unittest
from unittest.mock import patch
import pandas as pd
from nautilus_trader.model.currencies import USDT
from nautilus_trader.model.objects import Money
from apps.api import environments, native_runner
from apps.api.native_costs import ScheduledCosts
from apps.api.test_fast_perpetual import isolated, config, frames, funding_document


class ReviewTests(unittest.TestCase):
    def test_cost_module_retains_decimal_through_native_money(self):
        class Exchange:
            balance = Money.from_str('1000000000.00000000 USDT')
            def get_account(self): return self
            def balance_total(self, currency): return self.balance
            def adjust_account(self, amount):
                self.delta = amount
                self.balance = self.balance + amount
        for amount in ('123456789.12345678', '-123456789.12345678', '0.000000005', '0.000000015'):
            event = copy.deepcopy(funding_document()['events'][0])
            event['kind'] = 'gas'
            event['payload'] = {'amount': amount, 'reference': 'explicit synthetic precision test'}
            exchange = Exchange()
            module = SimpleNamespace(events=[event], cursor=0, ledger=[], instrument_id=None,
                cache_ref=SimpleNamespace(positions_open=lambda **kw: []), exchange=exchange)
            ScheduledCosts.process(module, pd.Timestamp(event['available_at']).value)
            expected = (-Decimal(amount)).quantize(Decimal('0.00000001'), rounding=ROUND_HALF_EVEN)
            actual = getattr(exchange, 'delta', Money.from_str('0 USDT')).as_decimal()
            self.assertEqual(actual, expected)

    def test_two_times_leverage_and_zero_latency_fill_timestamp(self):
        prices = [100,100,100,90,90,100,110,110,100,90,90,100,110,110,100,90,90,100,110,110,110,90,90,150]
        with isolated(market_frames=frames(prices)) as identifier:
            result = native_runner.run(config(identifier, initial_btc=0,
                initial_position_mode='none', sim_leverage=2, allocation_pct=80))
        first = result['orders'][0]
        self.assertEqual(first['status'], 'FILLED')
        self.assertGreater(first['filled_quantity']*first['average_price'], 10000)
        self.assertTrue(result['provenance']['account_reconciled'])
        self.assertTrue(result['fills'])
        for fill in result['fills']:
            self.assertEqual(pd.Timestamp(fill['time']), pd.Timestamp(fill['decision_time']))
            self.assertLess(pd.Timestamp(fill['available_at']), pd.Timestamp(fill['time']))

    def test_compare_sampling_and_sma_periods(self):
        base = {'id':'a', 'mode':'fast_backtest', 'status':'completed',
            'config':{'run':{'fast_period':20,'slow_period':60}},
            'result':{'provenance':{'data_sha256':'x','engine_version':'x','adapter_sha256':'x','execution_model':'x'}}}
        other = copy.deepcopy(base)
        other.update(id='b',mode='event_replay')
        other['result']['provenance']['event_source']={'kinds':['book_snapshot','trade']}
        rows={'a':base,'b':other}
        # Run the real comparator without creating/loading any user runtime records.
        fake = SimpleNamespace(get=lambda identifier: rows[identifier])
        result = environments.EnvironmentManager.compare(fake,['a','b'])
        self.assertTrue(any('采样粒度' in x for x in result['issues']))
        other['mode']='fast_backtest'
        other['config']['run']['fast_period']=10
        result = environments.EnvironmentManager.compare(fake,['a','b'])
        self.assertIn('fast_period 条件不同。',result['issues'])
        self.assertFalse(any('采样粒度' in x for x in result['issues']))


if __name__ == '__main__':
    unittest.main()
