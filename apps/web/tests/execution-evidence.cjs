// Render the actual evidence component; no generated results or API calls.
const fs=require('node:fs'),path=require('node:path'),vm=require('node:vm'),assert=require('node:assert/strict');
const vue=require('vue'),{renderToString}=require('@vue/server-renderer'),{parse,compileScript}=require('@vue/compiler-sfc'),ts=require('typescript');
function moduleValue(file){const exports={};vm.runInNewContext(ts.transpileModule(fs.readFileSync(path.resolve(__dirname,'../src/'+file+'.ts'),'utf8'),{compilerOptions:{target:ts.ScriptTarget.ES2022,module:ts.ModuleKind.CommonJS}}).outputText,{exports});return exports;}
const filename=path.resolve(__dirname,'../src/components/ExecutionEvidence.vue'),{descriptor}=parse(fs.readFileSync(filename,'utf8'),{filename});
const exportsValue={};const format=moduleValue('format'),environment=moduleValue('environment');
vm.runInNewContext(ts.transpileModule(compileScript(descriptor,{id:'unit-evidence',inlineTemplate:true}).content,{compilerOptions:{target:ts.ScriptTarget.ES2022,module:ts.ModuleKind.CommonJS}}).outputText,{exports:exportsValue,require:name=>name==='vue'?vue:name==='../environment'?environment:format});
(async()=>{
 const render=provenance=>renderToString(vue.createSSRApp(exportsValue.default,{product:'perpetual',provenance,summary:{funding_cost:1.23}}));
 const timing='测试记录中的实际 Funding 结算时序';const html=await render({funding_timing:timing,cost_coverage:{coverage_status:'provided_schedule'}});assert.ok(html.includes(timing));assert.ok(html.includes('provided_schedule'));
 const preferred=await render({cost_model:'模型口径优先',funding_timing:'不应代替已有模型'});assert.ok(preferred.includes('模型口径优先'));assert.ok(!preferred.includes('不应代替已有模型'));
 const unknown=await render({});assert.ok(unknown.includes('未声明'));assert.ok(unknown.includes('未声明的覆盖不当作零成本或完整覆盖'));
 const inspector=fs.readFileSync(path.resolve(__dirname,'../src/components/EnvironmentInspector.vue'),'utf8');assert.ok(inspector.includes('cost_model??result.provenance?.funding_timing??result.provenance?.cost_coverage'));
 process.stdout.write('PASS actual evidence rendering uses Funding timing fallback and preserves model precedence\nPASS absent cost evidence remains explicitly unknown in both overview paths\n');
})().catch(error=>{console.error(error);process.exitCode=1;});
