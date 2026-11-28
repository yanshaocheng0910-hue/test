import type {ExecutionParameters} from './types';

// Backend defaults are compatibility values, not suggested trading settings.
export function executionDefaults():ExecutionParameters{return {
 initial_btc:0,initial_position_mode:'none',funding_dataset_id:null,slippage_bps:0,seed:42,account_label:'SIM-CASH',
 max_order_notional:10000000,max_position_notional:10000000,
 max_drawdown_limit_pct:100,daily_loss_limit:10000000,
 order_latency_ms:0,cancel_latency_ms:0,product:'spot',sim_leverage:1,funding_mode:'not_applicable',gas_mode:'not_applicable',research_min_score:null,reject_order_every:0,reject_cancel_every:0,cancel_after_events:0,order_type:'MARKET',limit_offset_bps:0,post_only:false,
};}

export const executionLabels:Record<keyof ExecutionParameters,string>={
 initial_btc:'初始资产 / 启动建仓 BTC',initial_position_mode:'启动持仓方式',funding_dataset_id:'Funding 固定版本',slippage_bps:'配置滑点 bps',seed:'随机种子',
 account_label:'账户标签',max_order_notional:'单笔名义上限 USDT',
 max_position_notional:'持仓名义上限 USDT',max_drawdown_limit_pct:'回撤限制 %',
 daily_loss_limit:'当日损失限制 USDT',order_latency_ms:'下单延迟 ms',
 cancel_latency_ms:'撤单延迟 ms',product:'产品类型',sim_leverage:'模拟杠杆',funding_mode:'Funding 适用性',gas_mode:'Gas 适用性',research_min_score:'可用研究最低分门槛',reject_order_every:'每 N 次下单模拟拒绝',reject_cancel_every:'每 N 次撤单模拟拒绝',cancel_after_events:'待撤单事件数',order_type:'订单类型',limit_offset_bps:'限价偏移 bps',post_only:'只做 Maker',
};
