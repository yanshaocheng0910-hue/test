<!-- Derived from the actual D:/quant WorkbenchShell.vue template, GPL-3.0.
     Retains shell/sidebar/nav/instance/footer layout; removes Freqtrade polling/login. -->
<script setup lang="ts">
import {sourceLabel,sourceCaution,licenseLabel} from '../datasets';
import {datasetProduct} from '../fast-product';
import type { Meta,Dataset } from '../types';
defineProps<{tab:string;meta:Meta|null;connected:boolean;count:number;dataset?:Dataset}>();
defineEmits<{navigate:[tab:string]}>();
const nav=[{id:'backtest',label:'回测实验室',icon:'▤'},{id:'history',label:'实验记录',icon:'≡'},{id:'environments',label:'运行环境',icon:'◫'},{id:'data',label:'数据中心',icon:'▦'},{id:'about',label:'关于与数据说明',icon:'◇'}];
</script>
<template>
 <div class="qw-shell">
  <aside class="qw-sidebar" aria-label="工作台导航与选择">
   <a class="qw-brand" href="#backtest" @click.prevent="$emit('navigate','backtest')"><span class="brand-mark" aria-hidden="true">N</span><span>本机量化工作台<small>NautilusTrader</small></span></a>
   <nav class="qw-nav" aria-label="主导航"><a v-for="item in nav" :key="item.id" :href="'#'+item.id" :class="{active:tab===item.id}" :aria-current="tab===item.id?'page':undefined" @click.prevent="$emit('navigate',item.id)"><span class="nav-glyph" aria-hidden="true">{{item.icon}}</span>{{item.label}}<span v-if="item.id==='history'" class="qw-count">{{count}}</span></a></nav>
   <section class="qw-sidebar-section"><h2>行情与交易对</h2><label>{{tab==='environments'?'当前工作区':'所选数据'}}</label><div class="qw-instance"><strong>{{dataset?.symbol||'未选择'}}</strong><small>{{tab==='environments'?'交易对与周期在环境中设置':(dataset?.timeframe||'—')+' · '+(datasetProduct(dataset)==='perpetual'?'永续模拟只做多':'现货只做多')}}</small></div><p v-if="tab!=='environments'" class="qw-rule-summary">{{dataset?.name||'请在数据中心选用版本'}}<br>{{sourceLabel(dataset)}}<br>{{licenseLabel(dataset)}}</p><p v-else class="qw-rule-summary">选择环境后查看数据和账户配置。</p></section>
   <section class="qw-sidebar-section"><h2>示例策略</h2><div class="qw-instance"><strong>{{(tab==='environments'||datasetProduct(dataset)==='perpetual')?'SMA 双均线 · 只做多':meta?.strategy.name||'等待策略信息'}}</strong><small>{{meta?.engine.name||'引擎未确认'}} {{meta?.engine.version||''}}</small></div><p v-if="tab!=='environments'" class="qw-rule-summary">历史模拟</p></section>
   <footer class="qw-sidebar-footer"><span class="qw-dot" :class="{connected}"></span>{{connected?'本机服务已连接':'正在连接 / 服务不可用'}}<small>FreqUI · GPL-3.0</small></footer>
  </aside>
  <main class="qw-main"><div class="app-source-bar"><span>{{tab==='environments'?'运行环境':'历史研究'}} · UTC</span><span v-if="tab!=='environments'" class="source-context" :title="sourceCaution(dataset)">草稿选用：{{dataset?.name||'未选择'}} · {{sourceLabel(dataset)}}</span><span v-if="tab!=='environments'">不发送真实订单</span><span v-else>模拟账户与实盘账户分开管理</span></div><slot /></main>
 </div>
</template>
