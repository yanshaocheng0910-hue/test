"""Read-only sanitized operational evidence, separate from strategy authorizations."""
import json
from pathlib import Path
from .common import ROOT

PATH = ROOT / 'output' / 'testnet-native-acceptance.json'


def read_evidence(path: Path = PATH):
    if not path.is_file():
        return {'available': False, 'passed': False, 'status': 'not_run'}
    if path.stat().st_size > 1_000_000:
        raise ValueError('验收回执超出大小限制')
    raw = json.loads(path.read_text(encoding='utf-8'))
    if raw.get('schema') != 1 or raw.get('scope') != 'bounded_native_spot_testnet_acceptance' or raw.get('real_funds') is not False:
        raise ValueError('验收回执范围不匹配')
    # Explicit projection; no arbitrary internal/debug fields leak through this API.
    keys = ['schema','scope','started_at','finished_at','recovery_started_at','status','passed','engine','engine_version',
            'symbol','execution','target_notional_usdt','max_order_notional_usdt','max_order_submissions',
            'real_funds','mainnet_accessed','native_node_started','stage','limitations','failure','previous_failure',
            'final_open_order_count','remaining_test_inventory_btc','cleanup_attention_required',
            'final_reconciliation_failed','shutdown_attention_required']
    result = {k:raw[k] for k in keys if k in raw}
    for key,fields in {
        'orders':['label','type','side','quantity','quote_quantity','estimated_notional','state','recovered_state'],
        'fills':['order','side','quantity','price','fee','fee_currency','ts_event'],
        'lifecycle':['order','event','ts_event'],
    }.items():
        result[key] = [{f:r[f] for f in fields if f in r} for r in raw.get(key,[])[:1000]]
    allowed_checks = ['startup_open_orders_zero','native_quote_and_account_stream','rest_balance_reconciled',
        'native_balance_reconciled','native_limit_cancel_lifecycle','prior_fills_independently_verified',
        'prior_native_terminal_recovered','exchange_trades_fees_match_native','market_fill_lifecycle',
        'actual_commission_nonzero','final_open_orders_zero']
    result['checks'] = {k:v for k,v in raw.get('checks',{}).items() if k in allowed_checks and isinstance(v,bool)}
    result['balance_deltas'] = {k:v for k,v in raw.get('balance_deltas',{}).items() if k in {'BTC','USDT','BNB'}}
    fields=['bid','ask','spread_bps','bid_depth_5_usdt','ask_depth_5_usdt','mainnet_comparison']
    result['testnet_book_observation'] = {k:v for k,v in raw.get('testnet_book_observation',{}).items() if k in fields}
    result['limitations'] = list(dict.fromkeys(result.get('limitations', [])))
    required = ['startup_open_orders_zero','native_quote_and_account_stream','rest_balance_reconciled',
                'native_balance_reconciled','native_limit_cancel_lifecycle','exchange_trades_fees_match_native',
                'market_fill_lifecycle','final_open_orders_zero']
    result['passed'] = bool(raw.get('passed') and raw.get('status')=='passed'
        and all(result['checks'].get(k) is True for k in required)
        and raw.get('final_open_order_count') == 0 and len(result['orders']) == 3
        and not any(raw.get(k) for k in ['final_reconciliation_failed','shutdown_attention_required','cleanup_attention_required']))
    result['available'] = True
    return result
