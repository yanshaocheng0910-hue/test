<script setup lang="ts">
import {computed} from 'vue';
import {eventSourceLabel} from '../environment';
import {number,utc} from '../format';
import type {Summary} from '../types';
const props=defineProps<{product?:string;initialization?:Record<string,unknown>;provenance?:Record<string,unknown>;summary?:Summary|null}>();
const eventSource=computed(()=>{const value=props.provenance?.event_source;return value&&typeof value==='object'?value as Record<string,unknown>:null;});
const fundingSource=computed(()=>{const value=props.provenance?.funding_source;return value&&typeof value==='object'?value as Record<string,unknown>:null;});
const text=(value:unknown)=>value==null?'未声明':typeof value==='object'?JSON.stringify(value):String(value);
</script>
<template><details v-if="initialization||product==='perpetual'||eventSource" class="environment-source"><summary>数据来源与成本计算</summary><template v-if="eventSource"><strong>本次实际事件来源：{{eventSourceLabel(eventSource)}}</strong><p>{{eventSource.name}} · {{eventSource.source_note}}</p><p>实际成本覆盖：{{text(provenance?.cost_coverage)}}；文件校验或 0 条已供给成本事件不证明历史完整或实际成本为零。</p></template><template v-if="initialization"><strong>本次启动建仓（原生模拟订单）</strong><p>请求 {{number(initialization.requested_quantity,6)}} BTC · 实际成交 {{number(initialization.filled_quantity,6)}} BTC · 状态 {{text(initialization.status)}}</p><p>方式 {{text(initialization.mode)}} · 订单 {{text(initialization.order_id)}}</p><p>该成交及手续费、滑点计入本次实验，不是恢复既有历史仓位或成本。</p></template><template v-if="product==='perpetual'"><div v-if="fundingSource"><p>Funding 来源：{{fundingSource.name}} · {{fundingSource.source_status}}</p><p>本次覆盖 {{utc(fundingSource.selected_start)}} 至 {{utc(fundingSource.selected_end)}}（结束不含） · {{number(fundingSource.selected_events_count,0)}} 个结算事件 · {{text(fundingSource.coverage_status)}}</p><p>计价依据：{{text(fundingSource.mark_price_basis)}}</p></div><p>已计 Funding 净成本 {{number(summary?.funding_cost)}} USDT；该数值不单独证明费用覆盖完整。</p><p>覆盖披露：{{text(provenance?.cost_coverage??provenance?.funding_coverage)}}。未声明的覆盖不当作零成本或完整覆盖。</p><p>{{text(provenance?.equity_model)}}；{{text(provenance?.cost_model??provenance?.funding_timing??provenance?.cost_coverage)}}</p></template></details></template>
