<!-- Derived from D:/quant ResultInspector.vue: overview/detail tabs, filtered trade table,
 frozen source disclosure and no-trade empty states. GPL-3.0. Nautilus DTO replaces ftbot. -->
<script setup lang="ts">
import {recordName} from '../record-names';
import {computed,ref,watch} from 'vue';
import type {Run} from '../types';
import {number,utc,statusLabel,errorText,downloadJson} from '../format';
import EquityChart from './EquityChart.vue';
import InventoryDisclosure from './InventoryDisclosure.vue';
import ExecutionEvidence from './ExecutionEvidence.vue';
import {executionLabels} from '../execution';
import {sourceLabel} from '../datasets';
import {costColumns,costCell} from '../cost-display';
const props=defineProps<{run:Run|null;loading:boolean;error:string}>();
defineEmits<{copy:[run:Run]}>();
const actualSource=computed(()=>{const p=props.run?.provenance;return p?sourceLabel({source_status:typeof p.source_status==='string'?p.source_status:'',source_kind:typeof p.source_kind==='string'?p.source_kind:undefined}):'实际来源未记录';});
const detailTab=ref('overview'),search=ref(''),page=ref(1);
watch(()=>props.run?.id,()=>{detailTab.value='overview';search.value='';page.value=1;});
watch([detailTab,search],()=>{page.value=1;});
const tabs=computed(()=>[{id:'overview',label:'权益与价格'},{id:'orders',label:`订单 (${props.run?.orders?.length??0})`},{id:'fills',label:`成交 (${props.run?.fills?.length??0})`},{id:'positions',label:`持仓 (${props.run?.positions?.length??0})`},{id:'cost_events',label:'成本事件'},{id:'source',label:'配置与来源'}]);
const columns:Record<string,{key:string;label:string;kind?:string}[]>={
 orders:[{key:'id',label:'订单 ID'},{key:'side',label:'方向'},{key:'type',label:'类型'},{key:'status',label:'状态'},{key:'quantity',label:'数量 BTC',kind:'qty'},{key:'filled_quantity',label:'已成交 BTC',kind:'qty'},{key:'average_price',label:'均价 USDT',kind:'money'},{key:'submitted_at',label:'提交时间',kind:'time'}],
 fills:[{key:'id',label:'成交 ID'},{key:'order_id',label:'订单 ID'},{key:'side',label:'方向'},{key:'quantity',label:'数量 BTC',kind:'qty'},{key:'price',label:'价格 USDT',kind:'money'},{key:'fee',label:'手续费',kind:'money'},{key:'fee_currency',label:'费用币种'},{key:'signal_time',label:'信号收盘时间',kind:'time'},{key:'time',label:'成交时间',kind:'time'}],
 positions:[{key:'id',label:'持仓 ID'},{key:'side',label:'方向'},{key:'status',label:'状态'},{key:'quantity',label:'交易仓位剩余 BTC',kind:'qty'},{key:'entry_price',label:'开仓价',kind:'money'},{key:'exit_price',label:'平仓价',kind:'money'},{key:'realized_pnl',label:'已实现 PnL',kind:'money'},{key:'unrealized_pnl',label:'未实现 PnL',kind:'money'},{key:'opened_at',label:'开仓时间',kind:'time'},{key:'closed_at',label:'平仓时间',kind:'time'}]};
const activeColumns=computed(()=>detailTab.value==='cost_events'?costColumns:columns[detailTab.value]);
const rows=computed(()=>{const key=detailTab.value as 'orders'|'fills'|'positions'|'cost_events';return ((props.run?.[key]||[]) as unknown as Record<string,unknown>[]).filter(t=>Object.values(t).join(' ').toLowerCase().includes(search.value.toLowerCase()));});
const paged=computed(()=>rows.value.slice((page.value-1)*25,page.value*25));
function cell(v:unknown,kind?:string){const rendered=costCell(v,kind);if(rendered!==null)return rendered;if(kind==='time')return utc(v);if(kind==='money'||kind==='qty')return number(v,kind==='qty'?8:2);return v===null||v===undefined?'—':typeof v==='object'?JSON.stringify(v):String(v);}
const configLabels:Record<string,string>={...executionLabels,name:'实验名称',dataset_id:'固定样本 ID',start:'开始时间（UTC，含）',end:'结束时间（UTC，不含）',fast_period:'快 SMA 周期',slow_period:'慢 SMA 周期',capital:'初始资金（USDT）',allocation_pct:'开仓资金占比（%）',fee_bps:'单边费率（bps）'};
</script>
<template><section class="qw-panel result-panel" aria-label="实验结果" :aria-busy="loading"><div class="qw-section-heading"><div><h2>实验结果</h2><span class="qw-caption">{{recordName(run)||'选择或创建一次实验'}}</span></div><span v-if="run" class="status-label" :data-state="run.status">{{statusLabel(run.status)}}</span></div>
 <p v-if="error" class="qw-alert" role="alert">{{error}} 当前结果未能确认，未用其他实验替代。</p>
 <div v-else-if="loading&&!run" class="qw-empty-state" role="status">正在读取实验记录…</div>
 <div v-else-if="!run" class="qw-empty-state"><h3>先运行一份可复查的实验</h3><p>左侧核对数据与参数，提交后将在这里展示真实引擎结果。</p></div>
 <template v-else><div class="result-identity"><code>{{run.id}}</code><span class="run-actual-source" :title="run.config.dataset_id">本实验实际来源：{{actualSource}} · 数据 {{run.config.dataset_id.slice(0,12)}}</span><span>创建 {{utc(run.created_at)}}</span><div class="qw-inline-actions"><button class="qw-button" type="button" @click="$emit('copy',run)">载入配置</button><button class="qw-button" type="button" @click="downloadJson(run,run.id)">导出 JSON</button></div></div>
  <div v-if="run.status!=='completed'" class="qw-empty-state" :role="run.status==='failed'?'alert':'status'"><h3>{{statusLabel(run.status)}}</h3><p v-if="run.status==='queued'">等待后台执行，页面刷新不会重复提交。</p><p v-else-if="run.status==='running'">NautilusTrader 正在处理历史事件，完成前不展示收益数字。</p><p v-else>{{run.error?errorText(run.error):'本次实验未成功完成，没有可展示的新结果。'}}</p></div>
  <template v-else><div v-if="run.summary" class="qw-result-kpis"><div><span>期末总权益 · USDT</span><strong>{{number(run.summary.final_equity)}}</strong></div><div><span>净盈亏 · USDT</span><strong :class="typeof run.summary.net_pnl==='number'?(run.summary.net_pnl>=0?'qw-profit':'qw-loss'):''">{{number(run.summary.net_pnl)}}</strong></div><div><span>总收益率</span><strong>{{number(run.summary.return_pct)}}%</strong></div><div><span>最大回撤</span><strong>{{number(run.summary.max_drawdown_pct)}}%</strong></div><div><span>实际手续费 · USDT</span><strong>{{number(run.summary.fees)}}</strong></div><div><span>成交 / 未平持仓</span><strong>{{number(run.summary.total_fills,0)}} / {{number(run.summary.open_positions,0)}}</strong></div></div>
   <div class="qw-detail-tabs" role="tablist" aria-label="结果详情栏目"><button v-for="t in tabs" :key="t.id" type="button" role="tab" :aria-selected="detailTab===t.id" :class="{active:detailTab===t.id}" @click="detailTab=t.id">{{t.label}}</button></div>
   <div v-if="detailTab==='overview'" class="qw-detail-body"><InventoryDisclosure :note="run.provenance?.initial_inventory_note" :balance="run.summary?.holding_quantity" :product="run.config.product"/><ExecutionEvidence :product="run.config.product" :initialization="run.initialization" :provenance="run.provenance" :summary="run.summary"/><EquityChart :product="run.config.product" :run-id="run.id" :points="run.series||[]" :initial="run.summary?.initial_equity??null"/><p v-if="run.config.product!=='perpetual'" class="qw-caption">现金 {{number(run.summary?.cash)}} USDT · BTC 余额 {{number(run.summary?.holding_quantity,8)}} · 持仓市值 {{number(run.summary?.holding_value)}} USDT。期末不强制平仓。</p></div>
   <div v-else-if="detailTab==='source'" class="qw-detail-body"><h3>冻结配置</h3><dl class="source-dl"><template v-for="(value,key) in run.config" :key="key"><dt>{{configLabels[key]||key}}</dt><dd>{{value}}</dd></template></dl><h3>实际运行来源与执行假设</h3><p v-if="!run.provenance" class="qw-caption">此结果未返回来源记录，不能推断。</p><dl v-else class="source-dl"><template v-for="(value,key) in run.provenance" :key="key"><dt>{{key}}</dt><dd><pre>{{typeof value==='object'?JSON.stringify(value,null,2):value}}</pre></dd></template></dl></div>
   <div v-else class="qw-detail-body"><InventoryDisclosure v-if="detailTab==='positions'" :note="run.provenance?.initial_inventory_note" :balance="run.summary?.holding_quantity" :product="run.config.product"/><div class="qw-filter-bar"><label class="qw-search"><input v-model="search" aria-label="筛选明细" placeholder="搜索 ID、方向或状态" /></label><span class="qw-caption">{{rows.length}} 条 · 每页 25 条 · 时间均为 UTC</span></div><div class="qw-table-scroll"><table class="detail-table"><thead><tr><th v-for="c in activeColumns" :key="c.key">{{c.label}}</th></tr></thead><tbody><tr v-for="(row,i) in paged" :key="String(row.id||i)"><td v-for="c in activeColumns" :key="c.key" :class="{numeric:c.kind==='money'||c.kind==='qty'}">{{cell(row[c.key],c.kind)}}</td></tr><tr v-if="!rows.length"><td :colspan="activeColumns?.length" class="qw-empty-cell">{{search?'没有匹配记录。':'本次实验没有此类记录；不生成示例明细。'}}</td></tr></tbody></table></div><div v-if="rows.length>25" class="pagination"><button class="qw-button" type="button" :disabled="page===1" @click="page--">上一页</button><span>{{page}} / {{Math.ceil(rows.length/25)}}</span><button class="qw-button" type="button" :disabled="page*25>=rows.length" @click="page++">下一页</button></div></div>
  </template>
 </template>
</section></template>
