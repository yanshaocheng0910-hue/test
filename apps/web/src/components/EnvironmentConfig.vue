<script setup lang="ts">
import {computed} from 'vue';
import ExecutionSettings from './ExecutionSettings.vue';
import FastProductSettings from './FastProductSettings.vue';
import {datasetProduct,switchFastProduct} from '../fast-product';
import type {Dataset} from '../types';
import type {EnvironmentCapabilities,EnvironmentConfig} from '../environment-types';
import {datasetReady,datasetLimits,sourceLabel} from '../datasets';
import {isExternal,usesEvents,displayEvidence,eventSourceLabel} from '../environment';
import {utc,number} from '../format';
import {sourceLimitationText} from '../source-display';
const props=defineProps<{capabilities:EnvironmentCapabilities;datasets:Dataset[];disabled:boolean}>();
const model=defineModel<EnvironmentConfig>({required:true});
defineEmits<{save:[]}>();
const capability=computed(()=>props.capabilities.modes.find(m=>m.id===model.value.mode));
const dataset=computed(()=>props.datasets.find(d=>d.id===model.value.run.dataset_id));
const marketDatasets=computed(()=>props.datasets.filter(data=>datasetProduct(data)===(model.value.run.product??'spot')));
const source=computed(()=>props.capabilities.event_sources.find(s=>s.id===model.value.event_dataset_id));
const profiles=computed(()=>props.capabilities.venue_profiles.filter(p=>p.mode===model.value.mode));
const profile=computed(()=>profiles.value.find(p=>p.id===model.value.venue_profile_id));
function chooseDataset(){model.value.run.funding_dataset_id=null;const data=dataset.value;if(!data)return;const limits=datasetLimits(data);if(model.value.run.start<limits.start||model.value.run.end>limits.end){model.value.run.start=limits.start;model.value.run.end=limits.end;}}
function chooseFastProduct(){const candidate=marketDatasets.value.find(datasetReady);model.value.run.dataset_id=candidate?.id||'';chooseDataset();}
function chooseEventSource(){model.value.run.funding_dataset_id=null;const product=source.value?.product;if(!['spot','perpetual','chain_spot'].includes(product||''))return;if((model.value.run.product??'spot')!==product){model.value.run.initial_btc=0;model.value.run.initial_position_mode='none';}model.value.run.product=product as 'spot'|'perpetual'|'chain_spot';model.value.run.funding_mode=product==='perpetual'?'event_rate':'not_applicable';model.value.run.gas_mode=product==='chain_spot'?'event_cost':'not_applicable';model.value.run.sim_leverage=1;}
function changeMode(){model.value.venue_profile_id=null;model.value.skip_validation=false;if(usesEvents(model.value.mode)){chooseEventSource();}else{switchFastProduct(model.value.run,model.value.mode==='fast_backtest'&&model.value.run.product==='perpetual'?'perpetual':'spot');if(model.value.mode==='fast_backtest')chooseFastProduct();}}
</script>
<template><section class="qw-panel environment-config"><div class="qw-section-heading"><h2>新建环境</h2><span class="qw-caption">保存后检查配置，不会立即运行。</span></div>
 <form class="qw-form" @submit.prevent="$emit('save')"><fieldset :disabled="disabled" class="plain-fieldset">
  <label>环境名称<input v-model="model.name" name="environment_name" maxlength="80" required /></label>
  <label>运行模式<select v-model="model.mode" name="environment_mode" @change="changeMode"><option v-for="mode in capabilities.modes" :key="mode.id" :value="mode.id">{{mode.label}}</option></select></label>
  <details class="model-details"><summary>所选模式说明</summary><p>{{displayEvidence(capability?.notes)}}</p></details>
  <template v-if="usesEvents(model.mode)"><label>完整事件数据集<select v-model="model.event_dataset_id" name="event_dataset_id" required @change="chooseEventSource"><option :value="null" disabled>请选择事件源</option><option v-for="item in capabilities.event_sources" :key="item.id" :value="item.id" :disabled="item.validation_status!=='valid'">{{item.name}} · {{eventSourceLabel(item)}}</option></select></label><div v-if="source" class="environment-source"><strong>{{eventSourceLabel(source)}}</strong><p>{{utc(source.start)}} 至 {{utc(source.end)}}</p><p>{{source.source_note||'来源备注未提供'}}</p><p>来源分类 {{source.source_kind}} · 状态 {{source.source_status||'未声明'}}。文件校验不代表完整历史覆盖或当时实时可得；费用覆盖未声明不按零或全覆盖处理。</p><p>{{number(source.events_count,0)}} 个事件 · {{source.product}} · {{(source.kinds||[]).join(' / ')}}</p><ul><li v-for="item in source.limitations||[]" :key="item">{{sourceLimitationText(item)}}</li></ul><details><summary>核对来源、时间证据与成本覆盖</summary><pre>{{JSON.stringify(source,null,2)}}</pre></details></div><p class="qw-caption">选用事件源会同步产品、Funding/Gas 模式并将模拟杠杆恢复为 1；更换产品时初始资产 / 启动建仓数量清零，方式恢复不启动建仓；同产品切源保留启动配置。其余资金与风险字段保留。按所选完整事件序列回放。通用配置保留的 K 线日期不是本模式执行区间。{{source?.kinds?.includes('bar')?'SMA 按已完成 K 线计数。':'未提供 K 线时，SMA 周期按逐笔成交价格计数，不是小时数。'}}</p><label>回放节奏间隔（ms）<input v-model.number="model.playback_delay_ms" name="playback_delay_ms" type="number" min="0" max="1000" step="1" required /></label></template>
  <template v-else-if="model.mode==='fast_backtest'"><FastProductSettings :model-value="model.run" :dataset="dataset" :funding-sources="capabilities.funding_sources" :disabled="disabled" @update:model-value="Object.assign(model.run,$event)" @product-change="chooseFastProduct"><label>固定 K 线版本<select v-model="model.run.dataset_id" name="environment_dataset" required @change="chooseDataset"><option v-for="item in marketDatasets" :key="item.id" :value="item.id" :disabled="!datasetReady(item)">{{item.name}}</option></select></label></FastProductSettings><p class="qw-caption">{{sourceLabel(dataset)}}</p><div class="qw-form-grid"><label>开始日期（UTC，含）<input v-model="model.run.start" name="environment_start" type="date" :min="datasetLimits(dataset).start" :max="datasetLimits(dataset).end" required /></label><label>结束日期（UTC，不含）<input v-model="model.run.end" name="environment_end" type="date" :min="model.run.start" :max="datasetLimits(dataset).end" required /></label></div></template>
  <template v-if="isExternal(model.mode)"><label>本机场所配置<select v-model="model.venue_profile_id" name="venue_profile_id"><option :value="null">未配置 / 未接账户</option><option v-for="item in profiles" :key="item.id" :value="item.id">{{item.label}} · {{item.venue}}</option></select></label><p v-if="!profiles.length" class="environment-warning">本机没有此模式的场所配置，当前不能启动。请由用户自行在本机配置账户和授权；此页面不采集或展示密钥。</p><div v-if="profile" class="environment-source"><strong>{{profile.label}} · {{profile.venue}} · {{profile.product}}</strong><p>配置：{{profile.configured?'已登记':'未配置'}} · 凭证：{{profile.credentials_present?'已检测到':'未检测到'}} · 授权：{{profile.authorized?'已登记':'未授权'}}</p><p>外部验证：{{displayEvidence(profile.external_validation)}}。{{displayEvidence(profile.notes)}}</p></div><label class="checkbox-line"><input v-model="model.skip_validation" type="checkbox"/><span class="checkbox-copy">跳过先前环境验证步骤，仅提示并留痕；不绕过账户授权、新币批准或真实风控检查</span></label></template>
  <div class="qw-form-grid"><label>快 SMA 周期<input v-model.number="model.run.fast_period" name="environment_fast" type="number" min="2" max="300" step="1" required /></label><label>慢 SMA 周期<input v-model.number="model.run.slow_period" name="environment_slow" type="number" min="3" max="500" step="1" required /></label></div>
  <ExecutionSettings :model-value="model.run" :disabled="disabled" :external="isExternal(model.mode)" :events="usesEvents(model.mode)" @update:model-value="Object.assign(model.run,$event)"/>
  <button class="qw-button qw-primary" type="submit" :disabled="disabled">{{disabled?'处理中…':'保存环境并预检'}}</button><p class="qw-caption">保存为新环境，不修改已有记录。</p>
 </fieldset></form>
</section></template>
