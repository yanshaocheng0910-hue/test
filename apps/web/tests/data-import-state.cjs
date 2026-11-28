// Unit-only fixtures against the real component setup; never touches backend storage.
const fs=require('node:fs'),path=require('node:path'),vm=require('node:vm'),assert=require('node:assert/strict');
const ts=require('typescript'),vue=require('vue'),{createHash,webcrypto}=require('node:crypto');
const source=fs.readFileSync(path.resolve(__dirname,'../src/components/DataCenter.vue'),'utf8').match(/<script setup lang="ts">([\s\S]*?)<\/script>/)[1].replace(/^import .*?;\r?\n/gm,'');
const script=ts.transpileModule(source+'\nglobalThis.component={csv,name,sourceNote,timeUnit,preview,sourceConfirmed,freezeConfirmed,canFreeze,error,chooseFile,previewCsv,freezeCsv};',{compilerOptions:{target:ts.ScriptTarget.ES2022,module:ts.ModuleKind.CommonJS}}).outputText;
const bytes=Buffer.from('\ufeffdate,open,high,low,close,volume\r\n2025-07-01T00:00:00Z,100,105,98,103,10\r\n','utf8');
const rawSha=createHash('sha256').update(bytes).digest('hex'),hash='f'.repeat(64),events=[],requests=[];
const reply={preview_id:'unit-preview',preview_sha256:hash,raw_sha256:rawSha,valid:true,errors:[],warnings:[]};
let pendingResolve,pending=false;
const context={...vue,onMounted:()=>{},onBeforeUnmount:()=>{},setInterval,clearInterval,TextEncoder,TextDecoder,crypto:webcrypto,defineProps:()=>({datasets:[],selectedId:'old-dataset',loading:false,error:''}),defineEmits:()=>((...event)=>events.push(event)),
 api:async(route,body)=>{requests.push({route,body});if(route==='/datasets/freeze-csv')return {created:true,dataset:{id:'new-dataset',name:'unit-only'}};if(pending)return new Promise(resolve=>{pendingResolve=resolve;});return {...reply};}
};
vm.createContext(context);vm.runInContext(script,context);
(async()=>{
 const c=context.component;
 await c.chooseFile({target:{files:[{name:'unit-only.csv',size:bytes.length,arrayBuffer:async()=>bytes.buffer.slice(bytes.byteOffset,bytes.byteOffset+bytes.byteLength)}]}});
 assert.deepEqual(Buffer.from(c.csv.value,'utf8'),bytes);
 c.sourceNote.value='unit-only source';await c.previewCsv();assert.equal(c.preview.value.preview_id,'unit-preview');
 c.sourceConfirmed.value=true;c.freezeConfirmed.value=true;assert.equal(c.canFreeze.value,true);
 c.sourceNote.value='changed source';assert.equal(c.preview.value,undefined);assert.equal(c.canFreeze.value,false);
 pending=true;const stale=c.previewCsv();c.timeUnit.value='ms';pendingResolve({...reply});await stale;assert.equal(c.preview.value,undefined,'late preview cannot validate edited inputs');
 pending=false;c.timeUnit.value='iso';await c.previewCsv();c.sourceConfirmed.value=true;c.freezeConfirmed.value=true;await c.freezeCsv();
 const freeze=requests.find(r=>r.route==='/datasets/freeze-csv');assert.equal(JSON.stringify(freeze.body),JSON.stringify({preview_id:'unit-preview',preview_sha256:hash}));
 assert.deepEqual(events.map(e=>e[0]),['refresh'],'successful freeze refreshes versions but must not auto-select');
 assert.equal(c.preview.value,undefined);assert.equal(c.canFreeze.value,false);
 await c.chooseFile({target:{files:[{name:'too-big.csv',size:2*1024*1024+1,arrayBuffer:async()=>{throw Error('oversize must not read');}}]}});
 assert.match(c.error.value,/2 MiB/);assert.equal(c.csv.value,'');
 process.stdout.write('PASS exact CSV bytes and preview fingerprint binding\nPASS edited inputs invalidate confirmation and discard late preview\nPASS freeze sends only preview ID/hash and never selects new version\nPASS 2 MiB limit rejects before reading\n');
})().catch(error=>{console.error(error);process.exitCode=1;});
