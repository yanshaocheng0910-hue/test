// Actual decoder plus actual export handler; isolated transport, no service or extensions touched.
const fs=require('node:fs'),path=require('node:path'),vm=require('node:vm'),assert=require('node:assert/strict'),ts=require('typescript'),vue=require('vue');
const {createHash,webcrypto}=require('node:crypto');
const exportsValue={};vm.runInNewContext(ts.transpileModule(fs.readFileSync(path.resolve(__dirname,'../src/export-package.ts'),'utf8'),{compilerOptions:{target:ts.ScriptTarget.ES2022,module:ts.ModuleKind.CommonJS}}).outputText,{exports:exportsValue,crypto:webcrypto,Blob,atob,Error});
const verifyExportPackage=exportsValue.verifyExportPackage;
// Real empty ZIP bytes, unit fixture only. It is never registered as an experiment.
const bytes=Buffer.from('504b05060000000000000000000000000000000000000000','hex');
const payload={filename:'environment-unit.zip',content_type:'application/zip',encoding:'base64',sha256:createHash('sha256').update(bytes).digest('hex'),data:bytes.toString('base64')};
const componentSource=fs.readFileSync(path.resolve(__dirname,'../src/components/EnvironmentCenter.vue'),'utf8').match(/<script setup lang="ts">([\s\S]*?)<\/script>/)[1].replace(/^import .*?;\r?\n/gm,'');
const code=ts.transpileModule(componentSource+'\nglobalThis.component={exportBundle,action,error};',{compilerOptions:{target:ts.ScriptTarget.ES2022,module:ts.ModuleKind.CommonJS}}).outputText;
function helpers(name){const exports={};vm.runInNewContext(ts.transpileModule(fs.readFileSync(path.resolve(__dirname,'../src/'+name+'.ts'),'utf8'),{compilerOptions:{target:ts.ScriptTarget.ES2022,module:ts.ModuleKind.CommonJS}}).outputText,{exports});return exports;}
(async()=>{
 const large=Buffer.concat([bytes,Buffer.alloc(8*1024*1024,1)]);const checkedLarge=await verifyExportPackage({...payload,data:large.toString('base64'),sha256:createHash('sha256').update(large).digest('hex')});assert.equal(checkedLarge.blob.size,large.length,'large encoded bytes must not overflow regex stack');
 const verified=await verifyExportPackage(payload);assert.equal(verified.filename,payload.filename);assert.deepEqual(Buffer.from(await verified.blob.arrayBuffer()),bytes);
 await assert.rejects(()=>verifyExportPackage({...payload,sha256:'0'.repeat(64)}),/SHA-256 校验不符/);
 await assert.rejects(()=>verifyExportPackage({...payload,data:''}),/缺失/);
 await assert.rejects(()=>verifyExportPackage({...payload,data:'not base64?'}),/Base64/);
 await assert.rejects(()=>verifyExportPackage({...payload,content_type:'text/html'}),/类型/);
 await assert.rejects(()=>verifyExportPackage({...payload,filename:'../escape.zip'}),/文件名/);
 const requests=[],downloaded=[];let currentPayload=payload;
 const context={Error,...vue,...helpers('execution'),...helpers('environment'),verifyExportPackage,defineProps:()=>({datasets:[],defaultRun:{}}),localStorage:{getItem:()=>'',setItem:()=>{}},onMounted:()=>{},onBeforeUnmount:()=>{},setInterval,clearInterval,setTimeout:fn=>fn(),URL:{createObjectURL:blob=>{downloaded.push({blob});return 'blob:unit-only';},revokeObjectURL:()=>{}},document:{createElement:()=>({click:()=>downloaded.push({clicked:true})})},api:async(route,body)=>{requests.push({route,body});return currentPayload;}};
 vm.createContext(context);vm.runInContext(code,context);const c=context.component;
 await c.exportBundle({id:'unit-only'});assert.equal(requests[0].route,'/environments/unit-only/export-package');assert.equal(requests[0].body,undefined);assert.equal(downloaded.length,2);assert.equal(c.action.value,'');assert.equal(c.error.value,'');
 currentPayload={...payload,sha256:'f'.repeat(64)};await c.exportBundle({id:'unit-only'});assert.equal(downloaded.length,2,'mismatched SHA must never create a Blob URL or click');assert.match(c.error.value,/SHA-256 校验不符/);
 process.stdout.write('PASS JSON ZIP bytes decode exactly and SHA verifies\nPASS malformed metadata/base64/hash rejects without download\nPASS actual handler uses JSON GET and only clicks after integrity verification\n');
})().catch(error=>{console.error(error);process.exitCode=1;});
