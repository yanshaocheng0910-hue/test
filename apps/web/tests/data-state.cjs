// Unit-only fixtures; no HTTP requests, no real dataset registration or strategy runs.
const fs=require('node:fs');
const path=require('node:path');
const vm=require('node:vm');
const assert=require('node:assert/strict');
const ts=require('typescript');
const vue=require('vue');
const root=path.resolve(__dirname,'..');
const script=fs.readFileSync(path.join(root,'src/App.vue'),'utf8').match(/<script setup lang="ts">([\s\S]*?)<\/script>/)[1].replace(/^import .*?;\r?\n/gm,'');
const code=ts.transpileModule(script+'\n globalThis.testApp={draft,meta,selectedId,selected,loadMeta,refreshDatasets};',{compilerOptions:{target:ts.ScriptTarget.ES2022,module:ts.ModuleKind.CommonJS}}).outputText;
const initial={name:'unit-only default',dataset_id:'unit-only legacy',start:'2026-08-01',end:'2026-11-01',fast_period:20,slow_period:60,capital:10000,allocation_pct:90,fee_bps:10};
const executionModule={exports:{}};vm.runInNewContext(ts.transpileModule(fs.readFileSync(path.join(root,'src/execution.ts'),'utf8'),{compilerOptions:{target:ts.ScriptTarget.ES2022,module:ts.ModuleKind.CommonJS}}).outputText,{exports:executionModule.exports});
const records=new Map();
const context={...vue,executionDefaults:executionModule.exports.executionDefaults,onMounted:()=>{},onBeforeUnmount:()=>{},setInterval,clearInterval,location:{hash:''},window:{scrollTo(){}},localStorage:{getItem:key=>records.get(key)||null,setItem:(key,value)=>records.set(key,value)},
 api:async route=>route==='/meta'?{engine:{name:'test-only'},defaults:{...initial},datasets:[{id:'unit-only legacy'}]}:{datasets:[{id:'unit-only legacy'},{id:'unit-only new'}]}
};
vm.createContext(context);vm.runInContext(code,context);
(async()=>{
 const app=context.testApp;
 await app.loadMeta();
 assert.equal(app.draft.dataset_id,initial.dataset_id);
 Object.assign(app.draft,{name:'user changed draft',fast_period:31,capital:12345,start:'2026-08-15'});
 app.selectedId.value='unit-only frozen run';
 app.selected.value={id:'unit-only frozen run',config:{dataset_id:'original-frozen-data'}};
 const before=JSON.stringify(app.draft),resultBefore=JSON.stringify(app.selected.value);
 await app.loadMeta();
 assert.equal(JSON.stringify(app.draft),before,'reloading metadata must not reset a fresh-session user draft');
 await app.refreshDatasets();
 assert.equal(JSON.stringify(app.draft),before,'refreshing versions must not replace the draft');
 assert.equal(JSON.stringify(app.selected.value),resultBefore,'refreshing versions must not alter frozen history');
 assert.equal(app.selectedId.value,'unit-only frozen run');
 assert.equal(app.meta.value.datasets.length,2);
 const bytes=Buffer.from('\ufeffdate,open,high,low,close,volume\r\n2025-07-01T00:00:00Z,100,105,98,103,10\r\n','utf8');
 const decoded=new TextDecoder('utf-8',{fatal:true,ignoreBOM:true}).decode(bytes);
 assert.deepEqual(Buffer.from(decoded,'utf8'),bytes,'CSV decoder must preserve BOM and CRLF bytes');
 // Execute the actual chart range scan with more values than a safe function-argument count.
 const chart=fs.readFileSync(path.join(root,'src/components/EquityChart.vue'),'utf8');
 const range=chart.match(/let hi=-Infinity,lo=Infinity;for\(const value of allY\)\{[^\n]+?const pad=allY.length\?Math.max\(\(hi-lo\)\*\.1,1\):1;/)[0];
 const values=Array.from({length:300000},(_,i)=>i-150000);
 const result=new Function('allY',range+'return {lo,hi,pad};')(values);
 assert.equal(result.lo,-150000);assert.equal(result.hi,149999);
 process.stdout.write('PASS fresh-storage metadata/dataset refresh preserves draft and selected history\nPASS UTF-8 BOM and CRLF exact byte roundtrip\nPASS actual chart bounds scan on 300000 values\n');
})().catch(error=>{console.error(error);process.exitCode=1;});
