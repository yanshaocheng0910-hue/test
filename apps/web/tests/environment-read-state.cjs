// Actual EnvironmentCenter setup with isolated read-only transport fixtures.
const fs=require('node:fs'),path=require('node:path'),vm=require('node:vm'),assert=require('node:assert/strict'),ts=require('typescript'),vue=require('vue');
function helpers(name){const exports={};vm.runInNewContext(ts.transpileModule(fs.readFileSync(path.resolve(__dirname,'../src/'+name+'.ts'),'utf8'),{compilerOptions:{target:ts.ScriptTarget.ES2022,module:ts.ModuleKind.CommonJS}}).outputText,{exports});return exports;}
const source=fs.readFileSync(path.resolve(__dirname,'../src/components/EnvironmentCenter.vue'),'utf8').match(/<script setup lang="ts">([\s\S]*?)<\/script>/)[1].replace(/^import .*?;\r?\n/gm,'');
const code=ts.transpileModule(source+'\nglobalThis.component={selected,draft,lastReadConfirmed,preflight,refreshList,readEnvironment,copyConfiguration};',{compilerOptions:{target:ts.ScriptTarget.ES2022,module:ts.ModuleKind.CommonJS}}).outputText;
const record={id:'unit-only',name:'Unit only',mode:'paper',status:'completed',attempts:[{id:'attempt-1'}],config:{run:{}},result:null};const requests=[];
const context={...vue,...helpers('record-names'),...helpers('execution'),...helpers('environment'),defineProps:()=>({datasets:[],defaultRun:{}}),localStorage:{getItem:()=>record.id,setItem:()=>{}},onMounted:()=>{},onBeforeUnmount:()=>{},setInterval,clearInterval,api:async(route,body)=>{assert.equal(body,undefined,'this regression only allows GET');requests.push(route);return route==='/environments'?{environments:[{...record}]}:{...record};}};
vm.createContext(context);vm.runInContext(code,context);
(async()=>{const c=context.component;c.selected.value={...record};c.lastReadConfirmed.value=false;
 await c.refreshList();assert.equal(c.lastReadConfirmed.value,true);assert.deepEqual(requests,['/environments','/environments/unit-only']);
 c.preflight.value={ready:true,checks:[]};c.selected.value={...record,status:'draft'};record.status='blocked';await c.readEnvironment(record.id,false);assert.equal(c.preflight.value.ready,true,'non-execution state refresh does not erase a newly read check');
 const frozen=JSON.stringify(c.selected.value);c.copyConfiguration(c.selected.value);c.draft.run.capital=9876;assert.equal(JSON.stringify(c.selected.value),frozen,'copy edits must not mutate current result');assert.equal(c.draft.name,record.name+' · 副本');
 record.status='running';await c.readEnvironment(record.id,false);assert.equal(c.preflight.value,null,'entering execution invalidates prior check');
 process.stdout.write('PASS recovered list re-reads unchanged terminal record without mutation\nPASS copy is a new draft and leaves current saved result untouched\nPASS execution transition invalidates preflight while passive state refresh preserves checks\n');
})().catch(e=>{console.error(e);process.exitCode=1;});
