<!-- The actual ECharts UTC/time-axis, line builder, padded bounds, richText tooltip,
 SVG rendering and chart/meta layout are adapted from CatalogEquityChart.vue (D:/quant), GPL-3.0.
 Static catalog/stress data removed. All plotted points now come from the current Nautilus run. -->
<script setup lang="ts">
import {computed,ref,watch} from 'vue';
import ECharts from 'vue-echarts';
import {use} from 'echarts/core';
import {SVGRenderer} from 'echarts/renderers';
import {LineChart} from 'echarts/charts';
import {GridComponent,TooltipComponent,LegendComponent,DataZoomComponent} from 'echarts/components';
import type {EChartsOption,LineSeriesOption} from 'echarts';
import type {Point} from '../types';
import {number,utc} from '../format';
use([SVGRenderer,LineChart,GridComponent,TooltipComponent,LegendComponent,DataZoomComponent]);
const props=defineProps<{points:Point[];runId:string;initial:number|null;product?:'spot'|'perpetual'|'chain_spot';eventDriven?:boolean;external?:boolean;signalObservations?:string}>();
const kind=ref<'equity'|'price'>('equity');
watch(()=>props.runId,()=>{kind.value='equity';});
const option=computed<EChartsOption>(()=>{
 const equity=kind.value==='equity';
 const keys:('equity'|'close'|'fast_ma'|'slow_ma')[]=equity?['equity']:['close','fast_ma','slow_ma'];
 const names={equity:'MTM 总权益',close:props.external?'场所估值价格':props.eventDriven?'事件估值价格':'收盘价',fast_ma:'快均线 SMA',slow_ma:'慢均线 SMA'};
 const allY=props.points.flatMap(d=>keys.map(k=>d[k])).filter((n):n is number=>typeof n==='number'&&Number.isFinite(n));
 let hi=-Infinity,lo=Infinity;for(const value of allY){if(value>hi)hi=value;if(value<lo)lo=value;}const pad=allY.length?Math.max((hi-lo)*.1,1):1;
 function line(key:typeof keys[number],color:string,dashed:boolean):LineSeriesOption{
  return {name:names[key],type:'line',smooth:false,showSymbol:false,symbolSize:5,clip:true,connectNulls:false,
   lineStyle:{color,width:dashed?1.5:1.8,type:dashed?'dashed':'solid'},itemStyle:{color},data:props.points.map(d=>[Date.parse(d.time),d[key]])};
 }
 return {useUTC:true,animation:false,grid:{left:64,right:20,top:40,bottom:55},
  legend:{top:0,textStyle:{color:'#b7c9c5'},itemWidth:18,itemHeight:3},
  tooltip:{trigger:'axis',renderMode:'richText',confine:true,valueFormatter:n=>{const value=Array.isArray(n)?n.at(-1):n;return number(typeof value==='number'?value:null)+' USDT';}},
  xAxis:{type:'time',min:'dataMin',max:'dataMax',axisLabel:{color:'#a7b9b6',hideOverlap:true,formatter:n=>new Date(n).toISOString().slice(5,10)},axisLine:{lineStyle:{color:'#526462'}},axisTick:{show:false}},
  yAxis:{type:'value',scale:true,min:allY.length?Math.floor(lo-pad):undefined,max:allY.length?Math.ceil(hi+pad):undefined,splitNumber:4,axisLabel:{color:'#a7b9b6'},splitLine:{lineStyle:{color:'#536662',opacity:.34,type:'dashed'}}},
  dataZoom:[{type:'inside',filterMode:'none'},{type:'slider',height:16,bottom:4,borderColor:'#344b47',textStyle:{color:'#a7b9b6'},fillerColor:'rgba(69,191,167,.12)',handleStyle:{color:'#45bfa7'}}],
  series:equity?[line('equity','#45bfa7',false)]:[line('close','#b4c3d5',false),line('fast_ma','#45bfa7',false),line('slow_ma','#ccaa6e',true)]};
});
</script>
<template><section class="run-chart" aria-label="回测曲线"><header class="chart-tools"><h3>{{kind==='equity'?'按市值计价的总权益':'BTC/USDT 价格与均线'}}</h3><div class="qw-detail-tabs" role="group" aria-label="图表类型"><button type="button" :class="{active:kind==='equity'}" :aria-pressed="kind==='equity'" @click="kind='equity'">MTM 权益</button><button type="button" :class="{active:kind==='price'}" :aria-pressed="kind==='price'" @click="kind='price'">价格 / SMA</button></div></header><ECharts v-if="points.length" class="lineplot" :key="runId+kind" :option="option" :init-options="{renderer:'svg'}" :update-options="{notMerge:true}" autoresize/><p v-else class="qw-empty-state">没有可核对的行情序列，暂不绘图。</p><div class="plot-meta"><span>{{points.length}} 个记录点 · {{utc(points[0]?.time)}} 至 {{utc(points.at(-1)?.time)}}</span><span>初始 {{number(initial)}} USDT</span></div><p class="qw-caption">{{kind==='equity'?(external?'图中仅展示该场所返回的 BTC/USDT 范围权益；不代表全账户或纯策略收益，外部资金变化需独立核对。':product==='perpetual'?'按本产品原生账户口径返回的总权益；不是名义持仓市值，也不是仅累加已平仓收益。':eventDriven?'总权益按原生现金与未平仓 BTC 的事件估值返回；不是仅累加已平仓收益。':'总权益 = 现金 + 未平仓 BTC 按收盘价估值；不是仅累加已平仓收益。'):(eventDriven?'均线按本事件源实际价格观察序列计算，不将逐笔周期冒充小时 K 线。':'均线由已完成 K 线计算；预热不足的点保留为空，不补造信号。')}} 可拖动下方时间窗口查看细节。</p></section></template>
<style scoped>.run-chart{min-width:0;padding:14px 0}.chart-tools,.plot-meta{display:flex;align-items:center;justify-content:space-between;gap:10px;flex-wrap:wrap}.chart-tools h3{font-size:15px;margin:0;font-weight:600}.lineplot{width:100%;height:300px;min-width:0;overflow:hidden}.plot-meta{font-size:12px;color:var(--qw-muted);font-variant-numeric:tabular-nums}.qw-detail-tabs{margin:0!important}@media(max-width:640px){.lineplot{height:250px}.plot-meta{display:block}.plot-meta span{display:block;margin:4px 0}}</style>
