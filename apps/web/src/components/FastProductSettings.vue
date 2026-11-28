<script setup lang="ts">
import {computed,onBeforeUnmount,onMounted,ref} from 'vue';
import {api} from '../api';
import type {Dataset,FundingSource,RunConfig} from '../types';
import {fundingMatches,switchFastProduct} from '../fast-product';
import {number,utc} from '../format';
const props=defineProps<{dataset?:Dataset;fundingSources?:FundingSource[];disabled?:boolean}>();
const model=defineModel<RunConfig>({required:true});
const emit=defineEmits<{productChange:[]}>();
const loaded=ref<FundingSource[]>([]),loading=ref(false),error=ref('');let alive=true;
const available=computed(()=>props.fundingSources??loaded.value);
const matched=computed(()=>available.value.filter(source=>source.market_dataset_id===model.value.dataset_id));
const selected=computed(()=>matched.value.find(source=>source.id===model.value.funding_dataset_id));
async function refresh(){if(loading.value)return;loading.value=true;error.value='';try{const result=await api<{funding_sources:FundingSource[]}>('/funding-sources');if(!Array.isArray(result.funding_sources))throw Error('Funding 版本列表回执不完整。');if(alive)loaded.value=result.funding_sources;}catch(e){if(alive)error.value=e instanceof Error?e.message:'无法读取 Funding 固定版本。';}finally{if(alive)loading.value=false;}}
function changeProduct(){switchFastProduct(model.value,model.value.product==='perpetual'?'perpetual':'spot');emit('productChange');}
onMounted(()=>{if(props.fundingSources===undefined)void refresh();});onBeforeUnmount(()=>alive=false);
</script>
<template><div class="fast-product-settings"><label>快速回测产品<select v-model="model.product" name="fast_product" :disabled="disabled" @change="changeProduct"><option value="spot">现货 spot</option><option value="perpetual">永续 perpetual</option></select></label><p class="qw-caption">切换产品会清除 Funding、启动建仓数量和方式，并将杠杆恢复为 1；不会修改任何旧实验。</p><slot/><template v-if="model.product==='perpetual'"><label>绑定行情的 Funding 版本<select v-model="model.funding_dataset_id" name="funding_dataset_id" :disabled="disabled||loading" required><option :value="null" disabled>请选择独立 Funding 固定版本</option><option v-for="source in matched" :key="source.id" :value="source.id" :disabled="!fundingMatches(source,dataset)">{{source.name}}</option></select></label><p v-if="!matched.length&&!loading" class="environment-warning">所选行情尚无可匹配的 Funding 版本。缺失不按零费率处理，不能提交为完整永续回测。</p><p v-if="error" class="qw-alert" role="alert">{{error}}</p><button v-if="fundingSources===undefined" class="qw-text-button" type="button" :disabled="loading||disabled" @click="refresh">{{loading?'读取 Funding…':'刷新 Funding 版本'}}</button><div v-if="selected" class="environment-source"><strong>{{selected.name}}</strong><p>{{selected.source_status}} · {{selected.source_note}}</p><p>声明覆盖 {{utc(selected.coverage_start)}} 至 {{utc(selected.coverage_end)}}（起含止不含） · {{number(selected.events_count,0)}} 个结算事件</p><p>计价依据：{{selected.mark_price_basis||'未声明'}}。文件校验不等于结算 mark 实测；覆盖完整性以服务端预检为准。</p><p>许可：{{selected.license?.name||selected.license?.id||'未登记'}} · {{selected.license?.note||''}}</p><details><summary>Funding 版本与行情绑定</summary><p>Funding ID <code>{{selected.id}}</code></p><p>行情 ID <code>{{selected.market_dataset_id}}</code></p><p>行情 SHA-256 <code>{{selected.market_sha256}}</code></p><p v-for="item in selected.errors||[]" :key="item">{{item}}</p></details></div></template></div></template>
