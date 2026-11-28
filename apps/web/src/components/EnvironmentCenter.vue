<!-- Control flow adapted from the user's PaperRiskPanel.vue: explicit read confirmation,
 request/context revisions, frozen control target and no automatic mutation retry. GPL-3.0. -->
<script setup lang="ts">
import {recordName} from '../record-names';
import {computed,onBeforeUnmount,onMounted,reactive,ref,watch} from 'vue';
import type {Dataset,RunConfig} from '../types';
import type {EnvironmentCapabilities,EnvironmentConfig,EnvironmentRecord,EnvironmentComparison,Preflight} from '../environment-types';
import {api} from '../api';
import {verifyExportPackage} from '../export-package';
import {executionDefaults} from '../execution';
import {fastProductIssue} from '../fast-product';
import {activeEnvironment,canStartEnvironment,displayEvidence,environmentStatus,isExternal,isLive,modeLabels,usesEvents} from '../environment';
import {number,utc,errorText,downloadJson} from '../format';
import EnvironmentConfigForm from './EnvironmentConfig.vue';
import EnvironmentPreflight from './EnvironmentPreflight.vue';
import EnvironmentInspector from './EnvironmentInspector.vue';
import EventSourceImport from './EventSourceImport.vue';
import TestnetEvidence from './TestnetEvidence.vue';
const props=defineProps<{datasets:Dataset[];defaultRun:RunConfig}>();
const capabilities=ref<EnvironmentCapabilities|null>(null),capError=ref(''),records=ref<EnvironmentRecord[]>([]),listError=ref(''),listLoading=ref(false);
const selected=ref<EnvironmentRecord|null>(null),selectedId=ref(''),detailLoading=ref(false),detailError=ref('');
const preflight=ref<Preflight|null>(null),checking=ref(false),preflightError=ref('');
const action=ref(''),error=ref(''),notice=ref(''),lastReadConfirmed=ref(false),confirmedTarget=ref('');
const search=ref(''),selectedCompare=ref<string[]>([]),comparison=ref<EnvironmentComparison|null>(null),comparing=ref(false),comparisonError=ref('');
const draft=reactive<EnvironmentConfig>({name:'独立环境实验',mode:'fast_backtest',run:{...executionDefaults(),...props.defaultRun},event_dataset_id:null,playback_delay_ms:0,venue_profile_id:null,skip_validation:false});
let alive=true,readRevision=0,contextRevision=0,preflightRevision=0,timer:ReturnType<typeof setInterval>|undefined;
try{selectedId.value=localStorage.getItem('nautilus-environment-id')||'';}catch{}
watch(()=>props.defaultRun.dataset_id,id=>{if(!draft.run.dataset_id&&id)Object.assign(draft.run,executionDefaults(),props.defaultRun);});
const filtered=computed(()=>records.value.filter(record=>`${recordName(record)} ${record.name} ${record.mode} ${record.id}`.toLowerCase().includes(search.value.toLowerCase())));
const selectedProfile=computed(()=>capabilities.value?.venue_profiles.find(profile=>profile.id===selected.value?.config.venue_profile_id));
const startReady=computed(()=>lastReadConfirmed.value&&!action.value&&!checking.value&&canStartEnvironment(selected.value,preflight.value,selectedProfile.value));
const liveConfirmationNeeded=computed(()=>!!selected.value&&isLive(selected.value.mode));
const controlIdentity=computed(()=>selected.value?selected.value.id+':'+selected.value.attempts.length:'');
const stopReady=computed(()=>lastReadConfirmed.value&&!action.value&&!!selected.value&&['prechecking','running'].includes(selected.value.status));
const configRows=[['funding_dataset_id','Funding 版本'],['initial_position_mode','启动建仓方式'],['product','产品类型'],['sim_leverage','模拟杠杆'],['funding_mode','Funding 模式'],['gas_mode','Gas 模式'],['research_min_score','研究最低分门槛'],['capital','配置资金 USDT'],['initial_btc','模拟初始 BTC'],['fast_period','快 SMA'],['slow_period','慢 SMA'],['fee_bps','单边费用 bps'],['slippage_bps','配置滑点 bps'],['seed','随机种子'],['max_order_notional','单笔上限 USDT'],['max_position_notional','持仓上限 USDT'],['max_drawdown_limit_pct','回撤限制 %'],['daily_loss_limit','日损上限 USDT']] as const;
const failureText=(e:unknown)=>e instanceof Error?e.message:'本机服务未返回可确认结果';
async function loadCapabilities(){capError.value='';try{const value=await api<EnvironmentCapabilities>('/environments/capabilities');if(!alive)return;if(!Array.isArray(value.modes)||!Array.isArray(value.event_sources)||!Array.isArray(value.venue_profiles))throw Error('环境能力回执不完整。');capabilities.value=value;}catch(e){if(alive){capabilities.value=null;capError.value=failureText(e);}}}
async function readEnvironment(id:string,reset=true){
 const revision=++readRevision;selectedId.value=id;lastReadConfirmed.value=false;detailLoading.value=true;detailError.value='';
 if(reset){contextRevision++;preflightRevision++;selected.value=null;preflight.value=null;preflightError.value='';checking.value=false;confirmedTarget.value='';error.value='';notice.value='';}
 try{localStorage.setItem('nautilus-environment-id',id);}catch{}
 try{const value=await api<EnvironmentRecord>('/environments/'+encodeURIComponent(id));if(!alive||revision!==readRevision)return;if(value.id!==id)throw Error('返回环境身份与请求不符。');if(selected.value&&(selected.value.attempts.length!==value.attempts.length||(selected.value.status!==value.status&&(activeEnvironment(selected.value)||activeEnvironment(value))))){preflight.value=null;confirmedTarget.value='';}selected.value=value;lastReadConfirmed.value=true;}
 catch(e){if(alive&&revision===readRevision){detailError.value=failureText(e);lastReadConfirmed.value=false;}}
 finally{if(alive&&revision===readRevision)detailLoading.value=false;}
}
async function refreshList(){
 if(listLoading.value)return;listLoading.value=true;
 try{const response=await api<{environments:EnvironmentRecord[]}>('/environments');if(!alive)return;records.value=response.environments;listError.value='';selectedCompare.value=selectedCompare.value.filter(id=>records.value.some(r=>r.id===id));if(!selectedId.value&&records.value.length)await readEnvironment(records.value[0].id);else if(selectedId.value&&!detailLoading.value&&!action.value){const latest=records.value.find(r=>r.id===selectedId.value);if(!lastReadConfirmed.value||!selected.value||latest?.status!==selected.value.status||selected.value&&activeEnvironment(selected.value))await readEnvironment(selectedId.value,false);}}
 catch(e){if(alive){listError.value=failureText(e);lastReadConfirmed.value=false;}}
 finally{if(alive)listLoading.value=false;}
}
async function checkEnvironment(){
 if(!selected.value||checking.value||action.value)return;const id=selected.value.id,context=contextRevision,revision=++preflightRevision;checking.value=true;preflight.value=null;confirmedTarget.value='';preflightError.value='';
 try{const result=await api<Preflight>('/environments/'+encodeURIComponent(id)+'/preflight');if(!alive||context!==contextRevision||revision!==preflightRevision)return;if(result.environment_id&&result.environment_id!==id)throw Error('预检回执环境身份不符。');if(typeof result.ready!=='boolean'||!Array.isArray(result.checks))throw Error('预检回执不完整。');preflight.value=result;}
 catch(e){if(alive&&context===contextRevision&&revision===preflightRevision)preflightError.value=failureText(e);}
 finally{if(alive&&revision===preflightRevision)checking.value=false;}
}
async function saveEnvironment(){
 if(action.value||!capabilities.value)return;error.value='';notice.value='';
 if(!draft.name.trim()){error.value='请填写环境名称。';return;}
 if(draft.run.fast_period>=draft.run.slow_period){error.value='快均线周期必须小于慢均线。';return;}
 if(draft.mode==='fast_backtest'){const issue=fastProductIssue(draft.run,props.datasets.find(data=>data.id===draft.run.dataset_id),capabilities.value.funding_sources);if(issue){error.value=issue;return;}}
 if(draft.mode==='fast_backtest'&&draft.run.start>=draft.run.end){error.value='K 线回测结束日期必须晚于开始日期。';return;}
 if(usesEvents(draft.mode)&&!draft.event_dataset_id){error.value='请明确选择事件数据源。';return;}
 const snapshot:EnvironmentConfig=JSON.parse(JSON.stringify({...draft,name:draft.name.trim(),run:{...draft.run,name:draft.name.trim()}}));action.value='save';
 try{const result=await api<EnvironmentRecord>('/environments',snapshot);if(!alive)return;await readEnvironment(result.id);notice.value='环境已独立保存，尚未启动。正在执行预检。';}
 catch(e){if(alive)error.value=failureText(e)+' 没有自动重试，请先核对环境列表。';}
 finally{if(alive)action.value='';}
 await refreshList();if(selected.value&&!error.value)await checkEnvironment();
}
function copyConfiguration(record:EnvironmentRecord){Object.assign(draft,JSON.parse(JSON.stringify(record.config)));draft.name=recordName(record)+' · 副本';draft.run={...executionDefaults(),...draft.run};notice.value='已复制到左侧新环境草稿；未修改原环境或当前运行。';error.value='';}
async function control(kind:'start'|'stop'){
 if(!selected.value||action.value)return;
 if(kind==='start'&&(!startReady.value||liveConfirmationNeeded.value&&confirmedTarget.value!==controlIdentity.value))return;
 if(kind==='stop'&&!stopReady.value)return;
 const target=selected.value.id,context=contextRevision;action.value=kind;error.value='';notice.value='';confirmedTarget.value='';preflight.value=null;lastReadConfirmed.value=false;
 try{const result=await api<EnvironmentRecord>(`/environments/${encodeURIComponent(target)}/${kind}`,kind==='start'&&isLive(selected.value.mode)?{confirmation:'启动真实交易:'+target}:{});if(!alive||context!==contextRevision)return;if(result.id!==target)throw Error('控制回执环境身份不符。');selected.value=result;lastReadConfirmed.value=true;notice.value=kind==='start'?'启动请求已返回，以下状态以后台实际运行记录为准。':'停止请求已返回；只有后台状态确认停止才视为已停止，不自动清空持仓。';}
 catch(e){if(alive&&context===contextRevision)error.value=failureText(e)+' 控制结果未确认，未自动重试。请刷新结果核对。';}
 finally{if(alive)action.value='';}
 await refreshList();
}
async function exportEnvironment(record:EnvironmentRecord){if(action.value)return;action.value='export';error.value='';try{const result=await api<unknown>(`/environments/${encodeURIComponent(record.id)}/export`);if(alive)downloadJson(result,'environment-'+record.id);}catch(e){if(alive)error.value=failureText(e);}finally{if(alive)action.value='';}}
async function exportBundle(record:EnvironmentRecord){if(action.value)return;action.value='export';error.value='';try{const payload=await api<unknown>(`/environments/${encodeURIComponent(record.id)}/export-package`);const verified=await verifyExportPackage(payload);if(!alive)return;const url=URL.createObjectURL(verified.blob),link=document.createElement('a');link.href=url;link.download=verified.filename;link.click();setTimeout(()=>URL.revokeObjectURL(url),1000);}catch(e){if(alive)error.value=failureText(e);}finally{if(alive)action.value='';}}
function toggleCompare(id:string,checked:boolean){if(checked&&selectedCompare.value.length<2)selectedCompare.value=[...selectedCompare.value,id];else if(!checked)selectedCompare.value=selectedCompare.value.filter(value=>value!==id);}
async function compare(){if(comparing.value||selectedCompare.value.length!==2)return;comparison.value=null;comparisonError.value='';comparing.value=true;try{const response=await api<EnvironmentComparison>('/environments/compare',{ids:[...selectedCompare.value]});if(alive)comparison.value=response;}catch(e){if(alive)comparisonError.value=failureText(e);}finally{if(alive)comparing.value=false;}}
onMounted(async()=>{await Promise.all([loadCapabilities(),refreshList()]);timer=setInterval(()=>{if(!document.hidden)void refreshList();},2000);});
onBeforeUnmount(()=>{alive=false;readRevision++;contextRevision++;preflightRevision++;if(timer)clearInterval(timer);});
</script>
<template><div class="environment-center">
 <details class="qw-panel environment-help"><summary>运行模式说明</summary><div class="qw-section-heading"><div><h2>模式与接入状态</h2></div><button type="button" class="qw-button" :disabled="!!action" @click="loadCapabilities">刷新状态</button></div><p v-if="capError" class="qw-alert" role="alert">{{capError}}</p><div v-else-if="!capabilities" class="qw-empty-state">正在读取…</div><div v-else class="qw-table-scroll"><table class="capability-table"><thead><tr><th>环境</th><th>执行方式</th><th>验证记录</th><th>使用说明</th></tr></thead><tbody><tr v-for="mode in capabilities.modes" :key="mode.id"><th>{{mode.label}}</th><td>{{({implemented:'已实现',conditional:'依赖账户与条件',partial:'部分实现'})[mode.availability]||mode.availability}}<small>{{({native_simulated:'本地模拟',native_simulated_replay:'事件回放',venue_test:'交易所测试网',venue_real:'实盘账户'} as Record<string,string>)[mode.execution]||mode.execution}}</small></td><td>{{displayEvidence(mode.verification)}}</td><td>{{displayEvidence(mode.notes)}}</td></tr></tbody></table></div></details>
 <TestnetEvidence/>
 <EventSourceImport @refresh="loadCapabilities"/>
 <p v-if="error" class="qw-alert" role="alert">{{error}}</p><p v-if="notice" class="data-status-note" role="status">{{notice}}</p>
 <div class="environment-workspace"><EnvironmentConfigForm v-if="capabilities" :model-value="draft" :capabilities="capabilities" :datasets="datasets" :disabled="!!action" @update:model-value="Object.assign(draft,$event)" @save="saveEnvironment"/><section class="qw-panel environment-current"><div class="qw-section-heading"><div><h2>{{recordName(selected)||'选择一个已保存环境'}}</h2><span v-if="selected" class="qw-caption">{{modeLabels[selected.mode]}} · 记录 {{selected.id.slice(0,8)}}</span></div><span v-if="selected" class="status-label" :data-state="selected.status">{{environmentStatus(selected.status)}}</span></div><p v-if="detailError" class="qw-alert" role="alert">{{detailError}} 当前运行状态未确认，控制已禁用。</p><p v-if="detailLoading&&!selected" class="qw-empty-state" role="status">正在读取环境…</p><template v-else-if="selected"><div class="environment-controls"><button class="qw-button" type="button" :disabled="!!action||checking||detailLoading" @click="readEnvironment(selected.id,false)">刷新结果</button><button class="qw-button" type="button" :disabled="!!action||checking||!lastReadConfirmed" @click="checkEnvironment">{{checking?'预检中…':'重新预检'}}</button><button class="qw-button" type="button" :disabled="!!action" @click="copyConfiguration(selected)">复制为新环境</button><button class="qw-button" type="button" :disabled="!!action" @click="exportEnvironment(selected)">导出完整 JSON</button><button class="qw-button" type="button" :disabled="!!action" @click="exportBundle(selected)">下载实验包 ZIP</button></div><p v-if="selected.error" class="qw-alert" role="alert">{{errorText(selected.error)}}</p><p v-if="selected.progress && activeEnvironment(selected)" class="environment-progress">进度：{{displayEvidence(selected.progress)}}</p><EnvironmentPreflight :value="preflight" :loading="checking" :error="preflightError"/><div class="environment-start-stop"><label v-if="liveConfirmationNeeded&&startReady" class="checkbox-line"><input type="checkbox" :checked="confirmedTarget===controlIdentity" @change="confirmedTarget=($event.target as HTMLInputElement).checked?controlIdentity:''"/><span class="checkbox-copy">我确认启动这个真实资金环境，已核对本机授权、账户和风险上限；真实订单可能产生资金损失。此确认仅绑定本环境本次启动。</span></label><div class="qw-inline-actions"><button class="qw-button qw-primary" type="button" :disabled="!startReady||(liveConfirmationNeeded&&confirmedTarget!==controlIdentity)" @click="control('start')">{{action==='start'?'启动请求中…':liveConfirmationNeeded?'确认启动真实环境':'启动此环境'}}</button><button class="qw-button" type="button" :disabled="!stopReady" @click="control('stop')">{{action==='stop'?'停止请求中…':'停止此环境'}}</button></div><p class="qw-caption">{{isExternal(selected.mode)?'启动前需完成账户授权和风控检查。':'使用模拟账户，不向交易所发单。'}} 停止不会自动平仓。</p></div><EnvironmentInspector :environment="selected"/></template><p v-else class="qw-empty-state">在左侧新建环境，或从下方记录中选择一个环境。</p></section></div>
 <section class="qw-panel"><div class="qw-section-heading"><h2>环境记录</h2><button class="qw-button" type="button" :disabled="listLoading" @click="refreshList">{{listLoading?'读取中…':'刷新环境列表'}}</button></div><p v-if="listError" class="qw-alert" role="alert">{{listError}} 以下可能是上次读取的记录。</p><div class="qw-filter-bar"><label class="qw-search"><input v-model="search" aria-label="搜索环境" placeholder="搜索名称、模式或 ID"/></label><button class="qw-button" type="button" :disabled="selectedCompare.length!==2||comparing" @click="compare">{{comparing?'比较中…':`比较环境（${selectedCompare.length}/2）`}}</button></div><div class="qw-table-scroll"><table class="environment-table"><thead><tr><th>对比</th><th>环境 / 创建时间</th><th>模式</th><th>状态</th><th>启动次数</th><th>操作</th></tr></thead><tbody><tr v-for="record in filtered" :key="record.id"><td><input type="checkbox" :aria-label="`对比环境 ${recordName(record)}`" :checked="selectedCompare.includes(record.id)" :disabled="!selectedCompare.includes(record.id)&&selectedCompare.length>=2" @change="toggleCompare(record.id,($event.target as HTMLInputElement).checked)"/></td><td><strong :title="record.name">{{recordName(record)}}</strong><small>{{utc(record.created_at)}}</small><code>{{record.id}}</code></td><td>{{modeLabels[record.mode]}}</td><td>{{environmentStatus(record.status)}}</td><td>{{record.attempts.length}}</td><td><button class="qw-text-button" type="button" :disabled="!!action" @click="readEnvironment(record.id)">查看环境</button></td></tr><tr v-if="!filtered.length"><td colspan="6" class="qw-empty-cell">{{listLoading?'正在读取…':'没有匹配的环境记录。'}}</td></tr></tbody></table></div></section>
 <section v-if="comparison||comparing||comparisonError" class="qw-panel"><div class="qw-section-heading"><h2>环境对比</h2><span class="qw-caption">数据、周期或成本不同，会在下方提示。</span></div><p v-if="comparisonError" class="qw-alert" role="alert">{{comparisonError}}</p><p v-else-if="comparing" class="data-status-note">读取两份环境及可比性检查…</p><template v-else-if="comparison"><p class="compare-note" :class="{warning:!comparison.comparable}">{{comparison.comparable?'比较条件一致。':'比较条件有差异，请先查看下方说明。'}}</p><ul class="environment-warnings"><li v-for="(issue,i) in comparison.issues" :key="i">{{issue}}</li></ul><div class="qw-table-scroll"><table class="comparison-table"><thead><tr><th>条件 / 结果</th><th v-for="record in comparison.environments" :key="record.id">{{recordName(record)}}</th></tr></thead><tbody><tr><th>模式 / 状态</th><td v-for="record in comparison.environments" :key="record.id">{{modeLabels[record.mode]}} / {{environmentStatus(record.status)}}</td></tr><tr v-for="key in ['final_equity','net_pnl','max_drawdown_pct','fees','funding_cost','gas_cost','total_fills']" :key="key"><th>{{({final_equity:'总权益 USDT',net_pnl:'净盈亏 / 外部范围权益变化 USDT',max_drawdown_pct:'最大回撤 %',fees:'USDT 手续费',funding_cost:'Funding 净成本 USDT',gas_cost:'Gas 成本 USDT',total_fills:'成交次数'} as Record<string,string>)[key]}}</th><td v-for="record in comparison.environments" :key="record.id">{{number(record.result?.summary?.[key as keyof NonNullable<typeof record.result>['summary']],key==='total_fills'?0:2)}}</td></tr><tr v-for="[key,label] in configRows" :key="key"><th>{{label}}</th><td v-for="record in comparison.environments" :key="record.id">{{record.config.run[key]??'未记录'}}</td></tr><tr><th>事件源 / K 线版本</th><td v-for="record in comparison.environments" :key="record.id">{{usesEvents(record.mode)?record.config.event_dataset_id:record.config.run.dataset_id}}</td></tr><tr><th>导出冻结记录</th><td v-for="record in comparison.environments" :key="record.id"><button class="qw-text-button" type="button" :disabled="!!action" @click="exportEnvironment(record)">导出 JSON</button></td></tr></tbody></table></div></template></section>
</div></template>

<style scoped>.environment-help>summary{padding:14px 18px;cursor:pointer;color:var(--qw-muted)}.environment-help[open]>summary{border-bottom:1px solid var(--qw-border);color:var(--qw-ink)}</style>
