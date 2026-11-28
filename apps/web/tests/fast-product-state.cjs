// Real helpers and App setup, isolated fixtures only. No network or strategy execution.
const fs=require('node:fs'),path=require('node:path'),vm=require('node:vm'),assert=require('node:assert/strict'),ts=require('typescript'),vue=require('vue');
function load(name){const exports={};vm.runInNewContext(ts.transpileModule(fs.readFileSync(path.resolve(__dirname,'../src/'+name+'.ts'),'utf8'),{compilerOptions:{target:ts.ScriptTarget.ES2022,module:ts.ModuleKind.CommonJS}}).outputText,{exports});return exports;}
const fast=load('fast-product'),env=load('environment'),execution=load('execution'),dataHelpers=load('datasets');
const market={id:'a'.repeat(64),sha256:'b'.repeat(64),product:'perpetual',name:'unit-perp',validation_status:'valid',start:'2025-07-01T00:00:00Z',end:'2025-08-01T00:00:00Z',backtest_start_min:'2025-07-01',backtest_end_max:'2025-08-01'};
const funding={id:'c'.repeat(64),product:'perpetual',market_dataset_id:market.id,market_sha256:market.sha256,validation_status:'valid'};
assert.equal(fast.datasetProduct({}), 'spot');assert.equal(fast.fundingMatches(funding,market),true);
assert.equal(fast.fundingMatches({...funding,market_sha256:'other'},market),false);assert.equal(fast.fundingMatches(funding,{...market,product:'spot'}),false);
const before={...execution.executionDefaults(),product:'spot',funding_dataset_id:'old-funding',initial_btc:0.1,initial_position_mode:'native_market_at_start'};
const switched={...before};fast.switchFastProduct(switched,'perpetual');assert.equal(switched.funding_dataset_id,null);assert.equal(switched.initial_btc,0);assert.equal(switched.initial_position_mode,'none');assert.equal(switched.funding_mode,'event_rate');assert.equal(before.initial_btc,0.1);
assert.match(fast.fastProductIssue({...switched,dataset_id:market.id},market,[funding]),/必须明确选择/);
assert.equal(fast.fastProductIssue({...switched,funding_dataset_id:funding.id},market,[funding]),'');
assert.match(env.eventSourceLabel({is_fixture:false,source_kind:'user_import_unverified'}),/未核验/);
assert.match(env.eventSourceLabel({is_fixture:true,source_kind:'public_historical_trace',source_status:'source_artifact_verified'}),/合成/);
assert.match(env.eventSourceLabel({is_fixture:false,source_kind:'public_historical_trace',source_status:'source_artifact_verified'}),/历史片段/);
const source=fs.readFileSync(path.resolve(__dirname,'../src/App.vue'),'utf8').match(/<script setup lang="ts">([\s\S]*?)<\/script>/)[1].replace(/^import .*?;\r?\n/gm,'');
const code=ts.transpileModule(source+'\nglobalThis.app={draft,meta,selected,selectDataset,copyRun,submit,submitError};',{compilerOptions:{target:ts.ScriptTarget.ES2022,module:ts.ModuleKind.CommonJS}}).outputText;
let posts=0;const context={...vue,...load('record-names'),...fast,...execution,...dataHelpers,onMounted:()=>{},onBeforeUnmount:()=>{},setInterval,clearInterval,location:{hash:''},window:{scrollTo(){}},localStorage:{getItem:()=>null,setItem:()=>{}},api:async()=>{posts++;throw Error('no mutation allowed in this test');}};
vm.createContext(context);vm.runInContext(code,context);
(async()=>{const c=context.app;c.meta.value={datasets:[market]};c.selectDataset(market,false);assert.equal(c.draft.product,'perpetual');assert.equal(c.draft.funding_dataset_id,null);await c.submit();assert.equal(posts,0);assert.match(c.submitError.value,/Funding/);
 const archived={id:'unit-frozen',name:'unit',config:{...c.draft,funding_dataset_id:funding.id,initial_btc:0.01,initial_position_mode:'native_market_at_start'}};const frozen=JSON.stringify(archived);c.selected.value=archived;c.copyRun(archived);assert.equal(c.draft.funding_dataset_id,funding.id);c.selectDataset(market,false);assert.equal(c.draft.funding_dataset_id,null);assert.equal(JSON.stringify(archived),frozen);
 process.stdout.write('PASS product/Funding identity checks and explicit product resets\nPASS fixture, historical artifact and unverified source labels remain distinct\nPASS actual App blocks missing Funding; copy preserves original then user data change clears draft binding\n');
})().catch(e=>{console.error(e);process.exitCode=1;});
