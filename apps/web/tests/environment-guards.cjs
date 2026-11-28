// Executes actual frontend guard/config helpers with isolated fixtures; no HTTP/venue calls.
const fs=require('node:fs'),vm=require('node:vm'),path=require('node:path'),assert=require('node:assert/strict'),ts=require('typescript');
function load(name){const exports={};vm.runInNewContext(ts.transpileModule(fs.readFileSync(path.resolve(__dirname,'../src/'+name+'.ts'),'utf8'),{compilerOptions:{target:ts.ScriptTarget.ES2022,module:ts.ModuleKind.CommonJS}}).outputText,{exports});return exports;}
const env=load('environment'),execution=load('execution');
const record={id:'unit-only-env',mode:'paper',status:'draft',attempts:[]};
const check={environment_id:record.id,ready:true,checks:[{id:'local_authorization',status:'pass'}]};
const profile={configured:true,authorized:true,credentials_present:true};
assert.equal(env.canStartEnvironment(record,null),false);
assert.equal(env.canStartEnvironment({...record,status:'unknown'},check),false);
assert.equal(env.canStartEnvironment(record,{...check,ready:false}),false);
assert.equal(env.canStartEnvironment(record,{...check,checks:[{id:'risk',status:'blocked'}]}),false);
assert.equal(env.canStartEnvironment(record,{...check,environment_id:'another-environment'}),false);
assert.equal(env.canStartEnvironment({...record,status:'running'},check),false);
assert.equal(env.canStartEnvironment(record,check),true);
for(const mode of ['small_live','live']){
 const live={...record,mode};
 assert.equal(env.canStartEnvironment(live,check),false);
 assert.equal(env.canStartEnvironment(live,check,{...profile,credentials_present:false}),false);
 assert.equal(env.canStartEnvironment(live,check,{...profile,authorized:false}),false);
 assert.equal(env.canStartEnvironment(live,{...check,checks:[]},profile),false);
 assert.equal(env.canStartEnvironment(live,check,profile),true); // readiness only; UI still requires per-attempt user confirmation.
}
const defaults=execution.executionDefaults();assert.equal(defaults.funding_mode,'not_applicable');assert.equal(defaults.initial_btc,0);assert.equal(defaults.reject_order_every,0);assert.equal(defaults.order_type,'MARKET');
const original={name:'old record',dataset_id:'old-id',capital:1234,fee_bps:7};const copied={...execution.executionDefaults(),...original};assert.equal(copied.capital,1234);assert.equal(copied.seed,42);assert.equal(original.seed,undefined);
process.stdout.write('PASS unknown/blocked/wrong-target/active guards\nPASS real-mode profile + credential + explicit authorization guards (no start call)\nPASS execution compatibility defaults do not mutate old archive\n');
