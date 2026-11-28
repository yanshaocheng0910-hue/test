// Actual component setup, mocked transport only: no API, market or order side effects.
const fs=require('node:fs'),path=require('node:path'),vm=require('node:vm'),assert=require('node:assert/strict');
const ts=require('typescript'),vue=require('vue');
const source=fs.readFileSync(path.resolve(__dirname,'../src/components/EventSourceImport.vue'),'utf8').match(/<script setup lang="ts">([\s\S]*?)<\/script>/)[1].replace(/^import .*?;\r?\n/gm,'');
const script=ts.transpileModule(source+'\nglobalThis.component={documentValue,error,receipt,busy,reading,readFile,importSource,template};',{compilerOptions:{target:ts.ScriptTarget.ES2022,module:ts.ModuleKind.CommonJS}}).outputText;
const emitted=[],requests=[],downloads=[];
const context={...vue,onBeforeUnmount:()=>{},TextEncoder,TextDecoder,defineEmits:()=>((...event)=>emitted.push(event)),downloadJson:(value,name)=>downloads.push({value,name}),api:async(route,body)=>{requests.push({route,body});return {id:'unit-only',name:body.name,source_kind:'user_import_unverified',events_count:body.events.length};}};
vm.createContext(context);vm.runInContext(script,context);
function file(text){const bytes=Buffer.from(text);return {target:{files:[{name:'unit-only.json',size:bytes.length,arrayBuffer:async()=>bytes.buffer.slice(bytes.byteOffset,bytes.byteOffset+bytes.byteLength)}]}};}
(async()=>{const c=context.component;
 c.template();assert.equal(requests.length,0);assert.equal(downloads.length,1);assert.match(downloads[0].value.source_note,/合成/);
 await c.readFile(file(JSON.stringify(downloads[0].value)));assert.equal(c.documentValue.value.events.length,2);assert.equal(requests.length,0);
 await c.importSource();assert.equal(requests.length,1);assert.equal(requests[0].route,'/event-sources');assert.equal(c.documentValue.value,null);assert.deepEqual(emitted.map(e=>e[0]),['refresh']);
 await c.readFile(file('{bad json'));assert.equal(c.documentValue.value,null);assert.ok(c.error.value);await c.importSource();assert.equal(requests.length,1);
 await c.readFile({target:{files:[{name:'oversize.json',size:8*1024*1024+1,arrayBuffer:async()=>{throw Error('must not read');}}]}});assert.match(c.error.value,/8 MiB/);
 process.stdout.write('PASS template download never registers synthetic data\nPASS validated import refreshes source list without selecting or starting\nPASS malformed/oversize JSON blocks submission\n');
})().catch(e=>{console.error(e);process.exitCode=1;});
