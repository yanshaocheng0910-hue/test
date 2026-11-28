<script setup lang="ts">
import {computed,onBeforeUnmount,ref} from 'vue';
import {api} from '../api';
import {downloadJson,number,utc} from '../format';
import type {EventSource} from '../environment-types';
const emit=defineEmits<{refresh:[]}>();
const fileName=ref(''),documentValue=ref<Record<string,unknown>|null>(null),error=ref(''),busy=ref(false),reading=ref(false),receipt=ref<EventSource|null>(null);
let revision=0,alive=true;
const events=computed(()=>Array.isArray(documentValue.value?.events)?documentValue.value.events:[]);
const kinds=computed(()=>[...new Set(events.value.map((event:unknown)=>typeof event==='object'&&event!==null?String((event as Record<string,unknown>).kind||'未提供'):'无效事件'))].join(' / '));
async function readFile(event:Event){
 const file=(event.target as HTMLInputElement).files?.[0];const epoch=++revision;documentValue.value=null;receipt.value=null;error.value='';fileName.value=file?.name||'';if(!file)return;
 if(file.size>8*1024*1024){error.value='事件 JSON 文件不能超过 8 MiB。';return;}reading.value=true;
 try{const raw=new TextDecoder('utf-8',{fatal:true}).decode(await file.arrayBuffer());const value=JSON.parse(raw);if(!value||typeof value!=='object'||Array.isArray(value)||!Array.isArray(value.events))throw Error('须为包含 name、source_note 和 events 数组的事件文档。');if(new TextEncoder().encode(JSON.stringify(value)).length>8*1024*1024)throw Error('JSON 请求体不能超过 8 MiB。');if(!alive||epoch!==revision)return;documentValue.value=value;}
 catch(e){if(alive&&epoch===revision)error.value=e instanceof Error?e.message:'无法读取 UTF-8 JSON 文件。';}
 finally{if(alive&&epoch===revision)reading.value=false;}
}
async function importSource(){if(busy.value||!documentValue.value)return;busy.value=true;error.value='';const snapshot=JSON.parse(JSON.stringify(documentValue.value));try{const value=await api<EventSource>('/event-sources',snapshot);if(!alive)return;receipt.value=value;documentValue.value=null;emit('refresh');}catch(e){if(alive)error.value=(e instanceof Error?e.message:'导入未确认。')+' 未自动重试；先刷新事件源列表核对。';}finally{if(alive)busy.value=false;}}
function template(){downloadJson({schema_version:1,name:'格式示例（合成，非真实行情）',source_note:'仅说明事件格式；以下价格和事件均为合成值，不可当作真实历史证据。请替换为有来源的实际事件。',product:'spot',events:[{id:'format-example-book',kind:'book_snapshot',event_time:'2025-07-01T00:00:00Z',available_at:'2025-07-01T00:00:00Z',received_at:'2025-07-01T00:00:00Z',source:'synthetic-format-example-not-real',payload:{sequence:1,bids:[[100,0.1]],asks:[[100.02,0.1]]}},{id:'format-example-trade',kind:'trade',event_time:'2025-07-01T00:00:01Z',available_at:'2025-07-01T00:00:01Z',received_at:'2025-07-01T00:00:01Z',source:'synthetic-format-example-not-real',payload:{price:100.02,quantity:0.01,aggressor:'BUYER'}}]},'event-format-example-not-real');}
onBeforeUnmount(()=>{alive=false;revision++;});
</script>
<template><details class="qw-panel event-import"><summary>导入事件数据（JSON）</summary><div class="qw-detail-body"><p>UTF-8 JSON，最多 8 MiB / 20,000 个事件。每个事件须含 id、kind、event_time、available_at、received_at、source、payload；时间明确为 UTC。须有有效盘口快照，序列缺口会拒绝，来源与可用时间证据由用户提供。</p><p class="qw-caption">服务端验证后冻结规范化内容并计算 SHA-256；该指纹不是上传原始文件的字节哈希。导入仍标为用户来源未核验，不因格式通过变成真实行情；不会自动改选当前环境。</p><div class="qw-inline-actions"><label class="event-file-label">选择事件 JSON<input type="file" accept=".json,application/json" :disabled="busy||reading" @change="readFile"/></label><button type="button" class="qw-button" @click="template">下载格式示例（合成）</button><button type="button" class="qw-button" :disabled="!documentValue||busy||reading" @click="importSource">{{busy?'验证并冻结中…':'验证并冻结事件源'}}</button></div><p v-if="reading" role="status">正在读取文件…</p><div v-if="documentValue" class="environment-source"><strong>{{documentValue.name||'名称未提供'}} · {{fileName}}</strong><p>{{number(events.length,0)}} 个事件 · {{kinds}}</p><p>来源备注：{{documentValue.source_note||'未提供'}}</p><p class="qw-caption">目前仅完成本地 JSON 解析；事件时序、盘口、字段与指纹以服务端验证为准。</p></div><p v-if="error" class="qw-alert" role="alert">{{error}}</p><div v-if="receipt" class="environment-source" role="status"><strong>事件版本已冻结：{{receipt.name}}</strong><p>{{receipt.is_fixture?'显式合成夹具':'用户导入 · 来源未核验'}} · {{number(receipt.events_count,0)}} 个事件 · {{utc(receipt.start)}} 至 {{utc(receipt.end)}}</p><code>{{receipt.sha256||receipt.id}}</code><p>可在“完整事件数据集”手动选用；没有启动任何环境。</p></div></div></details></template>
