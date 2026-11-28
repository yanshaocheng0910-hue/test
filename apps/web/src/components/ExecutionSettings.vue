<!-- Adapted from D:/quant/apps/workbench/src/components/workbench/ExecutionSettings.vue, GPL-3.0. -->
<script setup lang="ts">
import type {RunConfig} from '../types';
defineProps<{disabled?:boolean;expanded?:boolean;external?:boolean;events?:boolean}>();
const model=defineModel<RunConfig>({required:true});
</script>
<template><fieldset class="qw-execution-settings" :disabled="disabled"><legend>资金与执行配置</legend><div class="qw-form-grid">
 <label>{{external?'配置资金（非账户余额）':'模拟初始资金'}}（USDT）<input v-model.number="model.capital" name="capital" type="number" min="100" max="10000000" step="any" required /></label>
 <label>每次开仓资金占比（%）<input v-model.number="model.allocation_pct" name="allocation_pct" type="number" min="1" max="95" step="any" required /></label>
 <label>单边手续费（bps）<input v-model.number="model.fee_bps" name="fee_bps" type="number" min="0" max="100" step="any" required /><small>10 bps = 0.1%；实际适用模型按环境记录</small></label>
 <label>{{events?'额外滑点（本模式须为 0）':'配置滑点（bps）'}}<input v-model.number="model.slippage_bps" name="slippage_bps" type="number" min="0" :max="events?0:100" step="any" required /></label>
 </div>
 <div v-if="events" class="environment-source"><strong>产品：{{({spot:'现货',perpetual:'永续合约模拟',chain_spot:'链上现货成本模拟'} as Record<string,string>)[model.product||'spot']}}</strong><p>由所选事件版本确定，不把不同产品资金模型混算。</p></div>
 <details :open="expanded"><summary>独立模拟账户与初始持仓</summary><div class="qw-form-grid">
 <label>账户标签<input v-model="model.account_label" name="account_label" maxlength="60" required /></label>
 <label>{{model.product==='perpetual'?'启动建仓数量 BTC':'模拟初始 BTC'}}<input v-model.number="model.initial_btc" name="initial_btc" type="number" min="0" max="100" step="0.000001" required /></label>
 <label v-if="!external">模拟杠杆<input v-model.number="model.sim_leverage" name="sim_leverage" type="number" min="1" :max="model.product==='perpetual'?10:1" step="any" required /><small>{{model.product==='perpetual'?'仅模拟保证金模型，最大 10 倍；不是建议杠杆。':'当前产品仅允许 1 倍。'}}</small></label>
 <label v-if="model.product==='perpetual'&&!external">启动建仓方式<select v-model="model.initial_position_mode" name="initial_position_mode"><option value="none">不启动建仓（数量须为 0）</option><option value="native_market_at_start">启动时原生模拟市价建仓</option></select><small>非零数量必须显式选择市价建仓；按首个已知边界行情执行，手续费和滑点计入本次损益。不是免费初仓或恢复历史持仓成本。</small></label>
 <label>随机种子<input v-model.number="model.seed" name="seed" type="number" min="0" max="2147483647" step="1" required /></label>
 </div><p class="qw-caption">模拟资金和持仓按环境隔离。这里不是账户入金，也不证明任何真实账户余额。{{model.product==='perpetual'?'永续启动建仓会生成真实原生模拟订单；不是已有历史仓位恢复。':''}}</p></details>
 <details :open="expanded"><summary>风险上限</summary><div class="qw-form-grid">
 <label>单笔名义金额上限（USDT）<input v-model.number="model.max_order_notional" name="max_order_notional" type="number" min="10" max="10000000" step="any" required /></label>
 <label>持仓名义金额上限（USDT）<input v-model.number="model.max_position_notional" name="max_position_notional" type="number" min="10" max="10000000" step="any" required /></label>
 <label>回撤限制（%）<input v-model.number="model.max_drawdown_limit_pct" name="max_drawdown_limit_pct" type="number" min="0" max="100" step="any" required /></label>
 <label>当日损失限制（USDT）<input v-model.number="model.daily_loss_limit" name="daily_loss_limit" type="number" min="0" max="10000000" step="any" required /></label>
 </div><p class="qw-caption">这是执行边界，不是推荐参数。是否可启动以本环境账户、数据与风控预检为准。</p></details>
 <details :open="expanded"><summary>执行延迟与适用费用</summary><div class="qw-form-grid">
 <label>下单延迟（ms）<input v-model.number="model.order_latency_ms" name="order_latency_ms" type="number" min="0" max="60000" step="1" required /></label>
 <label>撤单延迟（ms）<input v-model.number="model.cancel_latency_ms" name="cancel_latency_ms" type="number" min="0" max="60000" step="1" required /></label>
 </div><p class="qw-caption">Funding：{{model.funding_mode==='event_rate'?'按固定来源费率记账（计价依据见 Funding / 事件来源）':'不适用'}}。Gas：{{model.gas_mode==='event_cost'?'按事件提供的 USDT 折算成本记账':'不适用'}}。{{external?'实际余额与成本以场所回执为准。':'费用是否已应用，以本次原生成本事件与账户核对结果为准。'}}不把缺失费用当作零成本。</p></details>
 <details v-if="events" :open="expanded"><summary>事件订单生命周期与失败模拟</summary><div class="qw-form-grid">
 <label>订单类型<select v-model="model.order_type" name="order_type"><option value="MARKET">市价 MARKET</option><option value="LIMIT">限价 LIMIT</option></select></label>
 <label>限价偏移（bps）<input v-model.number="model.limit_offset_bps" name="limit_offset_bps" type="number" min="-100" max="100" step="any" required /></label>
 <label class="checkbox-line"><input v-model="model.post_only" name="post_only" type="checkbox"/><span class="checkbox-copy">Post-only（仅限价适用）</span></label>
 <label class="checkbox-line"><input type="checkbox" :checked="model.research_min_score!==null&&model.research_min_score!==undefined" @change="model.research_min_score=($event.target as HTMLInputElement).checked?0:null"/><span class="checkbox-copy">启用已可用研究事件门槛</span></label>
 <label v-if="model.research_min_score!==null&&model.research_min_score!==undefined">所有已到达类别的最低分门槛<input v-model.number="model.research_min_score" name="research_min_score" type="number" min="-1" max="1" step="any" required /><small>只用 available_at &lt; decision 的类别最新 score；取最低分，不是加权 AI 结论。启用后缺少可得研究将拒单，不补 0。</small></label>
 <label>每 N 次下单模拟拒绝<input v-model.number="model.reject_order_every" name="reject_order_every" type="number" min="0" max="10000" step="1" required /></label>
 <label>每 N 次撤单模拟拒绝<input v-model.number="model.reject_cancel_every" name="reject_cancel_every" type="number" min="0" max="10000" step="1" required /></label>
 <label>限价单经过 N 个事件后撤单<input v-model.number="model.cancel_after_events" name="cancel_after_events" type="number" min="0" max="10000" step="1" required /></label>
 </div><p class="qw-caption">N = 0 表示关闭。原生事件回放生成明确的模拟拒绝/撤单事件，不代表真实场所故障概率；事件深度模式不叠加非零滑点。</p></details>
 <p v-if="!events&&!external" class="qw-caption">K 线滑点采用引擎配置的报价模型；非零滑点时替换为足量模拟报价，不是真实盘口深度。</p>
 <p v-if="!events&&!external" class="qw-caption">完成的实验保留冻结配置。K 线撮合无法还原真实盘口；原生 OHLC 分段量耗尽时，市价余量可能以不利 1 tick 续成，不保证每笔按收盘价成交。</p>
 </fieldset></template>
<style scoped>.qw-execution-settings{border:1px solid var(--qw-border);border-radius:5px;margin:4px 0;padding:12px;min-width:0}legend{padding:0 6px;color:var(--qw-ink);font-size:14px;font-weight:600}small{font-size:12px;color:var(--qw-muted);font-weight:400}.qw-form-grid{grid-template-columns:1fr;gap:12px}.qw-caption{margin-bottom:0}details{border-top:1px solid var(--qw-border);margin-top:14px;padding-top:12px}summary{cursor:pointer;font-size:14px;color:var(--qw-ink);margin-bottom:10px}</style>
