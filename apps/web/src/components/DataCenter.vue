<!-- Adapted from D:/quant/apps/workbench/src/components/workbench/MarketDataCenter.vue
 and DatasetVersionSelect.vue (user customization, GPL-3.0). Retains UTF-8 reading,
 revision/operation guards, invalidated previews, diagnostic/sample display and explicit
 version selection. Native frozen versions replace the former Freqtrade merge API. -->
<script setup lang="ts">
import {computed,onBeforeUnmount,onMounted,ref,watch} from 'vue';
import {api} from '../api';
import {datasetProduct} from '../fast-product';
import type {CsvPreview,Dataset,DatasetJob} from '../types';
import {number,utc,statusLabel,errorText} from '../format';
import {datasetLimits,datasetReady,licenseLabel,sourceLabel,sourceCaution} from '../datasets';

const props=defineProps<{datasets:Dataset[];selectedId:string;loading:boolean;error:string}>();
const emit=defineEmits<{refresh:[];select:[dataset:Dataset]}>();
const mode=ref<'archive'|'csv'>('archive');
const startMonth=ref('2025-07'),endMonth=ref('2025-10'),licenseAccepted=ref(false);
const jobs=ref<DatasetJob[]>([]),jobsLoading=ref(false),jobError=ref(''),jobPosting=ref(false),jobUncertain=ref(false);
const fileSha=ref('');
const csv=ref(''),filename=ref(''),name=ref(''),sourceNote=ref(''),timeUnit=ref<'iso'|'ms'|'us'>('iso');
const fileInput=ref<HTMLInputElement>(),action=ref(''),error=ref(''),notice=ref(''),preview=ref<CsvPreview>();
const sourceConfirmed=ref(false),freezeConfirmed=ref(false),detailId=ref(''),search=ref('');
const columns=['date','open','high','low','close','volume'];
const byteLimit=2*1024*1024,validHash=/^[a-f0-9]{64}$/;
let revision=0,operation=0,alive=true,timer:ReturnType<typeof setInterval>|undefined;
const uiBusy=computed(()=>!!action.value);
const csvBytes=computed(()=>new TextEncoder().encode(csv.value).length);
const activeJobs=computed(()=>jobs.value.filter(j=>j.status==='queued'||j.status==='running'));
const canPreview=computed(()=>!uiBusy.value&&!!csv.value.trim()&&!!name.value.trim()&&!!sourceNote.value.trim());
const canFreeze=computed(()=>!uiBusy.value&&preview.value?.valid===true&&sourceConfirmed.value&&freezeConfirmed.value&&validHash.test(preview.value.preview_sha256)&&validHash.test(preview.value.raw_sha256));
const sampleValue=(row:Record<string,unknown>|unknown[],column:string,index:number)=>{const value=Array.isArray(row)?row[index]:row[column];return value===null||value===undefined?'—':String(value);};
const sampleRows=computed(()=>(preview.value?.sample||[]).slice(0,5));
const detailData=computed(()=>props.datasets.find(data=>data.id===detailId.value));
const filtered=computed(()=>props.datasets.filter(d=>`${d.name} ${d.id} ${sourceLabel(d)}`.toLowerCase().includes(search.value.toLowerCase())));
const maxMonth=computed(()=>{const now=new Date();return new Date(Date.UTC(now.getUTCFullYear(),now.getUTCMonth()-1,1)).toISOString().slice(0,7);});
function invalidate(){revision++;preview.value=undefined;sourceConfirmed.value=false;freezeConfirmed.value=false;error.value='';notice.value='';}
watch([csv,name,sourceNote,timeUnit],invalidate,{flush:'sync'});
watch([startMonth,endMonth],()=>{licenseAccepted.value=false;});
const failureText=(e:unknown)=>e instanceof Error?e.message:'本次请求未获确认';
function checkCsvText(value:string){
 if(!value.trim())throw Error('请先选择 CSV 文件。');
 if(new TextEncoder().encode(value).length>byteLimit)throw Error('CSV 超过 2 MiB，请按时间分段后再导入。');
 const lines=value.replace(/^\uFEFF/,'').split(/\r?\n/).filter(line=>line.trim());
 if(lines.length<2)throw Error('CSV 需要表头和至少一行行情。');
}
async function chooseFile(event:Event){
 const input=event.target as HTMLInputElement,file=input.files?.[0];if(!file||uiBusy.value)return;
 invalidate();const mine=++operation;action.value='read';filename.value='';csv.value='';fileSha.value='';
 try{
  if(file.size>byteLimit)throw Error('文件超过 2 MiB，请按时间分段后再导入。');
  if(!/\.csv$/i.test(file.name))throw Error('请选择 UTF-8 编码的 .csv 文件。');
  const buffer=await file.arrayBuffer();let value:string;
  try{value=new TextDecoder('utf-8',{fatal:true,ignoreBOM:true}).decode(buffer);}catch{throw Error('文件不是有效 UTF-8 编码，请先另存为 UTF-8 CSV。');}
  checkCsvText(value);const digest=await crypto.subtle.digest('SHA-256',buffer);if(!alive||mine!==operation)return;fileSha.value=Array.from(new Uint8Array(digest),x=>x.toString(16).padStart(2,'0')).join('');
  csv.value=value;filename.value=file.name;if(!name.value)name.value=file.name.replace(/\.csv$/i,'').slice(0,80);
  notice.value='文件已读取，尚未创建数据版本。请补充来源备注后预览校验。';
 }catch(e){if(alive&&mine===operation)error.value=failureText(e);}
 finally{if(alive&&mine===operation)action.value='';}
}
function clearCsv(){if(uiBusy.value)return;csv.value='';filename.value='';fileSha.value='';invalidate();if(fileInput.value)fileInput.value.value='';}
async function previewCsv(){
 if(!canPreview.value)return;preview.value=undefined;sourceConfirmed.value=false;freezeConfirmed.value=false;error.value='';notice.value='';
 const mine=++operation,current=revision;action.value='preview';
 const snapshot={name:name.value.trim(),csv:csv.value,source_note:sourceNote.value.trim(),time_unit:timeUnit.value};
 try{
  checkCsvText(snapshot.csv);const result=await api<CsvPreview>('/datasets/preview-csv',snapshot);
  if(!alive||current!==revision)return;
  if(result.raw_sha256!==fileSha.value)throw Error('服务端接收内容与所选文件指纹不一致，不能确认冻结，请重新选择文件。');
  if(result.valid&&(!result.preview_id||!validHash.test(result.preview_sha256)||!validHash.test(result.raw_sha256)))throw Error('预览缺少有效内容指纹，不能确认冻结，请重新预览。');
  preview.value=result;
 }catch(e){if(alive&&current===revision)error.value=failureText(e);}
 finally{if(alive&&mine===operation)action.value='';}
}
async function freezeCsv(){
 if(!canFreeze.value||!preview.value)return;const validated=preview.value,mine=++operation,current=revision;
 action.value='freeze';error.value='';notice.value='';
 try{
  const result=await api<{dataset:Dataset;created:boolean}>('/datasets/freeze-csv',{preview_id:validated.preview_id,preview_sha256:validated.preview_sha256});
  if(!alive||current!==revision)return;
  if(!result.dataset?.id)throw Error('后端未确认冻结版本，未更改当前选择。');
  preview.value=undefined;sourceConfirmed.value=false;freezeConfirmed.value=false;
  notice.value=`${result.created?'已冻结新版本':'相同数据版本已存在'}：${result.dataset.name}。请在下方明确选用；当前实验与草稿未改变。`;
  emit('refresh');
 }catch(e){if(alive&&current===revision){preview.value=undefined;sourceConfirmed.value=false;freezeConfirmed.value=false;error.value=failureText(e)+' 未自动重试，请刷新版本列表核对后再预览。';emit('refresh');}}
 finally{if(alive&&mine===operation)action.value='';}
}
async function refreshJobs(){
 if(jobsLoading.value)return false;jobsLoading.value=true;
 try{
  const response=await api<{jobs:DatasetJob[]}>('/dataset-jobs');if(!alive)return false;
  const before=new Set(jobs.value.filter(j=>j.status==='completed').map(j=>j.id));
  jobs.value=response.jobs;jobError.value='';
  if(response.jobs.some(j=>j.status==='completed'&&!before.has(j.id)))emit('refresh');
  return true;
 }catch(e){if(alive)jobError.value=failureText(e);return false;}
 finally{if(alive)jobsLoading.value=false;}
}
async function reconcileJobs(){if(await refreshJobs())jobUncertain.value=false;}
async function downloadArchive(){
 if(jobPosting.value||jobsLoading.value||!!jobError.value||activeJobs.value.length||!licenseAccepted.value||jobUncertain.value)return;
 jobError.value='';
 const monthIndex=(v:string)=>Number(v.slice(0,4))*12+Number(v.slice(5,7));
 if(!/^\d{4}-\d{2}$/.test(startMonth.value)||!/^\d{4}-\d{2}$/.test(endMonth.value)||startMonth.value>endMonth.value||endMonth.value>maxMonth.value){jobError.value='请选择已经结束的月份，结束月份不得早于开始月份。';return;}
 if(monthIndex(endMonth.value)-monthIndex(startMonth.value)>=12){jobError.value='每次最多下载 12 个完整月，请缩小月份范围。';return;}
 jobPosting.value=true;const snapshot={start_month:startMonth.value,end_month:endMonth.value};
 try{
  const job=await api<DatasetJob>('/dataset-jobs',snapshot);if(!alive)return;
  jobs.value=[job,...jobs.value.filter(j=>j.id!==job.id)];licenseAccepted.value=false;
 }catch(e){if(alive){jobUncertain.value=true;jobError.value=failureText(e)+' 提交结果未确认，不会自动重试；请先核对任务记录。';}}
 finally{if(alive)jobPosting.value=false;}
}
const stageLabel=(stage:string)=>({queued:'等待下载',downloading:'下载归档',verifying:'校验归档',validating:'检查 K 线',freezing:'冻结数据版本',completed:'已冻结',failed:'未完成',interrupted:'已中断'} as Record<string,string>)[stage]||stage||'等待阶段信息';
const hasProgress=(job:DatasetJob)=>Number.isFinite(job.progress?.completed)&&Number.isFinite(job.progress?.total)&&job.progress.total>0;
function downloadTemplate(){
 const example='date,open,high,low,close,volume\n2025-07-01T00:00:00Z,100,105,98,103,10\n2025-07-01T01:00:00Z,103,106,101,104,12\n';
 const url=URL.createObjectURL(new Blob([example],{type:'text/csv;charset=utf-8'})),a=document.createElement('a');a.href=url;a.download='CSV格式示例_合成数值_不可用于回测.csv';a.click();setTimeout(()=>URL.revokeObjectURL(url),2000);
}
onMounted(()=>{emit('refresh');void refreshJobs();timer=setInterval(()=>{if(!document.hidden)void refreshJobs();},2500);});
onBeforeUnmount(()=>{alive=false;revision++;operation++;if(timer)clearInterval(timer);});
</script>

<template>
 <div class="qw-market-center">
  <section class="qw-panel">
   <div class="qw-section-heading"><div><h2>添加历史数据</h2><span class="qw-caption">BTC / USDT · 1 小时 · UTC · 每个版本独立冻结，不覆盖已有实验</span></div></div>
   <div class="qw-detail-tabs data-intake-tabs" role="tablist" aria-label="数据获取方式"><button type="button" role="tab" :aria-selected="mode==='archive'" :class="{active:mode==='archive'}" @click="mode='archive'">公开月度归档</button><button type="button" role="tab" :aria-selected="mode==='csv'" :class="{active:mode==='csv'}" @click="mode='csv'">本地 CSV 导入</button></div>
   <template v-if="mode==='archive'">
    <form class="qw-form dataset-form" @submit.prevent="downloadArchive">
     <p>从 Binance 官方公开归档下载已结束月份，逐包核对官方校验和后冻结。只验证下载来源、文件一致性与 K 线结构，不保证行情绝对真实或完整。</p>
     <div class="qw-form-grid"><label>开始月份（含）<input v-model="startMonth" name="start_month" type="month" min="2017-08" :max="maxMonth" :disabled="jobPosting" required /></label><label>结束月份（含）<input v-model="endMonth" name="end_month" type="month" :min="startMonth" :max="maxMonth" :disabled="jobPosting" required /></label></div>
     <p class="license-notice">归档数据许可：CC BY-NC-SA 4.0。此入口仅用于个人非商用研究；商业使用需另行取得许可，并遵守署名、相同方式共享等条件。数据许可不同于界面源码的 GPL-3.0。</p>
     <label class="checkbox-line"><input v-model="licenseAccepted" type="checkbox" :disabled="jobPosting" /><span class="checkbox-copy">本次仅用于本机非商业研究；商业使用需另行取得许可</span></label>
     <div class="qw-inline-actions"><button class="qw-button qw-primary" type="submit" :disabled="jobPosting||jobsLoading||!!jobError||!!activeJobs.length||!licenseAccepted||jobUncertain">{{jobPosting?'提交中…':activeJobs.length?'已有数据任务进行中':'下载并冻结数据'}}</button><span class="qw-caption">两端月份均包含，每次最多 12 个月；完成后不会自动运行策略。</span></div>
    </form>
    <div class="data-jobs">
     <div class="qw-section-heading"><h3>下载任务</h3><button class="qw-text-button" type="button" :disabled="jobsLoading" @click="reconcileJobs">{{jobsLoading?'读取中…':'刷新任务记录'}}</button></div>
     <p v-if="jobError" class="qw-alert" role="alert">{{jobError}}</p>
     <p v-if="jobUncertain" class="data-status-note">请先点击“刷新任务记录”核对，不会自动重复下载。</p>
     <p v-if="!jobs.length" class="qw-empty-state">{{jobsLoading?'正在读取数据任务…':'尚无下载任务。确认月份和许可后开始。'}}</p>
     <ul v-else class="dataset-jobs-list"><li v-for="job in jobs" :key="job.id"><div class="job-row"><strong>{{stageLabel(job.stage)}}</strong><span class="status-label" :data-state="job.status">{{statusLabel(job.status)}}</span><span v-if="hasProgress(job)">{{job.progress.completed}} / {{job.progress.total}}</span><span class="qw-caption">{{utc(job.created_at)}}</span></div><progress v-if="hasProgress(job)" :value="job.progress.completed" :max="job.progress.total" :aria-label="`${stageLabel(job.stage)}进度`"/><p v-if="job.error" class="data-job-error" role="alert">{{errorText(job.error)}}</p><p v-if="job.status==='completed'" class="qw-caption">版本已冻结，请在下方选用；不会替换当前历史实验。</p><code class="qw-caption">{{job.id}}</code></li></ul>
    </div>
   </template>
   <template v-else>
    <p v-if="error" class="qw-alert" role="alert">{{error}}</p><p v-if="notice" class="data-status-note" role="status">{{notice}}</p>
    <form class="qw-form dataset-form" @submit.prevent="previewCsv">
     <div class="qw-market-file-line"><label class="qw-market-file-label">选择 CSV 文件<input ref="fileInput" name="csv_file" type="file" accept=".csv,text/csv" :disabled="uiBusy" @change="chooseFile" /></label><span class="qw-caption">{{filename||'尚未选择文件'}}<template v-if="csv"> · {{number(csvBytes/1024,1)}} KiB</template></span><button class="qw-text-button" type="button" :disabled="uiBusy||!csv" @click="clearCsv">清空文件</button></div>
     <div class="qw-form-grid"><label>版本名称<input v-model="name" name="dataset_name" maxlength="80" :disabled="uiBusy" required /></label><label>date 时间格式<select v-model="timeUnit" name="time_unit" :disabled="uiBusy"><option value="iso">UTC ISO（带 Z 或 +00:00）</option><option value="ms">Unix 毫秒（ms）</option><option value="us">Unix 微秒（us）</option></select></label></div>
     <label>来源与使用许可备注<textarea v-model="sourceNote" name="source_note" rows="2" maxlength="300" :disabled="uiBusy" placeholder="记录你从哪里取得、时间及使用许可；不填凭证或隐私信息" required /></label>
     <p class="qw-caption">UTF-8，最多 2 MiB；表头固定为 date,open,high,low,close,volume。时间代表 UTC 小时开盘，每行间隔 1 小时；至少 624 行（600 根预热加 1 日）。价格最多 2 位小数、成交量最多 6 位；空值、重复、乱序与缺口由后端校验。</p>
     <div class="qw-inline-actions"><button class="qw-button" type="submit" :disabled="!canPreview">{{action==='preview'?'校验中…':'预览并校验 CSV'}}</button><button class="qw-text-button" type="button" @click="downloadTemplate">下载格式示例</button></div><p class="qw-caption">格式示例只有两行合成数值，不是真实行情，不能满足 600 根预热，不可用于回测。</p>
    </form>
    <div v-if="preview" class="qw-market-preview" aria-label="CSV 校验结果">
     <div class="qw-section-heading"><h3>{{preview.valid?'校验通过，等待确认冻结':'校验未通过，不能冻结'}}</h3></div>
     <div class="qw-detail-body"><dl class="source-dl"><dt>K 线行数</dt><dd>{{preview.valid?number(preview.rows,0):'—（尚未通过校验）'}}</dd><dt>原始覆盖（UTC）</dt><dd>{{utc(preview.start)}} 至 {{utc(preview.end)}}（结束不含）</dd><dt>预热</dt><dd>{{number(preview.warmup_bars,0)}} 根小时 K 线</dd><dt>可回测日期（UTC）</dt><dd>{{preview.backtest_start_min||'—'}} 至 {{preview.backtest_end_max||'—'}}（结束不含）</dd><dt>原始 CSV SHA-256</dt><dd><code>{{preview.raw_sha256||'—'}}</code></dd><dt>来源</dt><dd>{{preview.source_note}} · CSV 来源未核验</dd><dt>许可</dt><dd>{{preview.license?.name||'未登记'}} · {{preview.license?.note||'需自行确认使用权'}}</dd></dl>
      <ul v-if="preview.errors?.length" class="data-diagnostics" role="alert"><li v-for="(item,i) in preview.errors.slice(0,12)" :key="i">{{item}}</li></ul><ul v-if="preview.warnings?.length" class="data-diagnostics"><li v-for="(item,i) in preview.warnings.slice(0,12)" :key="i">{{item}}</li></ul>
      <div v-if="sampleRows.length" class="qw-table-scroll"><table><thead><tr><th v-for="column in columns" :key="column">{{column}}</th></tr></thead><tbody><tr v-for="(row,i) in sampleRows" :key="i"><td v-for="(column,columnIndex) in columns" :key="column">{{sampleValue(row,column,columnIndex)}}</td></tr></tbody></table></div>
      <div v-if="preview.valid" class="freeze-confirm"><label class="checkbox-line"><input v-model="sourceConfirmed" type="checkbox" :disabled="uiBusy" /><span class="checkbox-copy">我已核对来源备注并确认有权使用这份数据；通过结构校验不等于来源已核验</span></label><label class="checkbox-line"><input v-model="freezeConfirmed" type="checkbox" :disabled="uiBusy" /><span class="checkbox-copy">冻结本次预览对应内容为独立版本，不覆盖旧数据、不自动改当前实验</span></label><button class="qw-button qw-primary" type="button" :disabled="!canFreeze" @click="freezeCsv">{{action==='freeze'?'冻结中…':'确认冻结此份数据'}}</button></div>
     </div>
    </div>
   </template>
  </section>
  <section class="qw-panel" aria-label="数据版本列表"><div class="qw-section-heading"><div><h2>固定数据版本</h2><span class="qw-caption">选用只改变下次回测草稿，原实验始终保留自身数据 ID 与指纹</span></div><button class="qw-button" type="button" :disabled="loading" @click="emit('refresh')">{{loading?'读取中…':'刷新版本'}}</button></div>
   <p v-if="props.error" class="qw-alert" role="alert">{{props.error}} 以下可能是上次读取的版本。</p>
   <div class="qw-filter-bar"><label class="qw-search"><input v-model="search" aria-label="搜索数据版本" placeholder="搜索名称、来源或 ID" /></label><span class="qw-caption">{{filtered.length}} 个版本</span></div>
   <div class="qw-table-scroll"><table class="dataset-table"><thead><tr><th>版本 / 来源 / 许可</th><th>覆盖与预热后可用区间 · UTC</th><th>K 线</th><th>操作</th></tr></thead><tbody><template v-for="data in filtered" :key="data.id"><tr :class="{'qw-selected-row':selectedId===data.id}"><td><strong>{{data.name}}</strong><small>{{datasetProduct(data)==='perpetual'?'永续 perpetual':'现货 spot'}}</small><small>{{sourceLabel(data)}}</small><small>{{licenseLabel(data)}}</small><span v-if="data.validation_status==='invalid'" class="status-label" data-state="failed">数据校验异常</span></td><td><span>{{utc(data.start)}} 至 {{utc(data.end)}}（不含）</span><small>可回测 {{datasetLimits(data).start||'—'}} 至 {{datasetLimits(data).end||'—'}}（结束不含）</small></td><td class="numeric">{{number(data.rows,0)}}</td><td><div class="qw-inline-actions"><button class="qw-button" type="button" :disabled="!datasetReady(data)||!!props.error" @click="emit('select',data)">{{selectedId===data.id?'已选用 · 回测':'选用此版本'}}</button><button class="qw-text-button" type="button" :aria-expanded="detailId===data.id" @click="detailId=detailId===data.id?'':data.id">{{detailId===data.id?'收起来源':'查看来源与指纹'}}</button></div><small v-if="!datasetReady(data)">不可用于回测</small></td></tr></template><tr v-if="!filtered.length"><td colspan="4" class="qw-empty-cell">{{loading?'正在读取版本列表…':search?'没有匹配版本。':'尚无固定数据版本。先下载归档或预览导入 CSV。'}}</td></tr></tbody></table></div>
   <section v-if="detailData" class="dataset-detail-panel" aria-label="数据来源与指纹详情"><div class="qw-section-heading"><h3>{{detailData.name}} · 来源与指纹</h3><button type="button" class="qw-text-button" @click="detailId=''">关闭详情</button></div><template v-for="data in [detailData]" :key="data.id"><div class="dataset-source-detail"><p>{{sourceCaution(data)}} {{data.source_note}}</p><p>{{data.license?.note||'数据许可未登记，使用前需自行确认。'}}</p><dl class="source-dl"><dt>数据 ID</dt><dd><code>{{data.id}}</code></dd><dt>数据 SHA-256</dt><dd><code>{{data.sha256||'—'}}</code></dd><dt>{{data.source_kind==='binance_public_archive'?'原始归档集合指纹':data.source_kind==='user_csv'?'原始 CSV SHA-256':'原始文件 SHA-256'}}</dt><dd><code>{{data.raw_sha256||'—'}}</code></dd><dt>清单 SHA-256</dt><dd><code>{{data.manifest_sha256||'—'}}</code></dd><dt>预热</dt><dd>{{number(data.warmup_bars,0)}} 根小时 K 线</dd></dl><details v-if="data.source_artifacts?.length" class="data-artifacts"><summary>核对获取记录（获取时刻不等于历史可得时刻）</summary><dl v-for="(artifact,i) in data.source_artifacts" :key="i" class="source-dl"><template v-if="artifact.url"><dt>归档文件 URL</dt><dd><code>{{artifact.url}}</code></dd></template><template v-if="artifact.zip_sha256"><dt>ZIP SHA-256</dt><dd><code>{{artifact.zip_sha256}}</code></dd></template><template v-if="artifact.checksum_url"><dt>校验文件 URL</dt><dd><code>{{artifact.checksum_url}}</code></dd></template><template v-if="artifact.checksum_sha256"><dt>校验文件 SHA-256</dt><dd><code>{{artifact.checksum_sha256}}</code></dd></template><template v-if="data.source_kind==='binance_public_archive'"><dt>归档内 CSV SHA-256</dt><dd><code>{{artifact.csv_sha256||'未记录'}}</code></dd></template><template v-else-if="data.source_kind==='user_csv'&&artifact.raw_sha256"><dt>原始 CSV SHA-256</dt><dd><code>{{artifact.raw_sha256}}</code></dd></template><dt>{{artifact.retrieved_at?'本机抓取时间':'本机接收时间'}}</dt><dd>{{utc(artifact.retrieved_at||artifact.received_at)}}</dd></dl></details><ul v-if="data.errors?.length" class="data-diagnostics"><li v-for="(item,i) in data.errors.slice(0,12)" :key="i">{{item}}</li></ul></div></template></section>
  </section>
 </div>
</template>
