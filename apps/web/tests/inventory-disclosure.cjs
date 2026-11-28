// Render the actual component; no engine, API or historical result mutation.
const fs=require('node:fs'),path=require('node:path'),vm=require('node:vm'),assert=require('node:assert/strict');
const vue=require('vue'),{renderToString}=require('@vue/server-renderer'),{parse,compileScript}=require('@vue/compiler-sfc'),ts=require('typescript');
const filename=path.resolve(__dirname,'../src/components/InventoryDisclosure.vue');
const {descriptor}=parse(fs.readFileSync(filename,'utf8'),{filename});
const compiled=compileScript(descriptor,{id:'unit-inventory',inlineTemplate:true});
const formatExports={};vm.runInNewContext(ts.transpileModule(fs.readFileSync(path.resolve(__dirname,'../src/format.ts'),'utf8'),{compilerOptions:{target:ts.ScriptTarget.ES2022,module:ts.ModuleKind.CommonJS}}).outputText,{exports:formatExports});
const exportsValue={};vm.runInNewContext(ts.transpileModule(compiled.content,{compilerOptions:{target:ts.ScriptTarget.ES2022,module:ts.ModuleKind.CommonJS}}).outputText,{exports:exportsValue,require:name=>name==='vue'?vue:formatExports});
async function render(note,balance){return renderToString(vue.createSSRApp(exportsValue.default,{note,balance}));}
(async()=>{
 const note='测试：初始成本基础未知，不虚构开仓成交';const html=await render(note,0.084845);
 assert.match(html,/0\.08484500 BTC/);assert.ok(html.includes(note));assert.match(html,/原生交易仓位不等于账户资产总余额/);assert.ok(!html.includes('0.074845'));
 assert.equal((await render(undefined,0.084845)).includes('账户 BTC'),false,'older results without a note remain undisclosed, not invented');
 assert.match(await render(note,undefined),/— BTC/);assert.match(await render(note,0),/0\.00000000 BTC/);
 for(const name of ['ResultInspector','EnvironmentInspector']){const source=fs.readFileSync(path.resolve(__dirname,'../src/components/'+name+'.vue'),'utf8');assert.equal((source.match(/<InventoryDisclosure/g)||[]).length,2);assert.match(source,/summary\?\.holding_quantity/);}
 process.stdout.write('PASS actual rendering distinguishes asset balance from native trading positions\nPASS missing note stays absent; unknown balance stays unknown, real zero stays zero\nPASS both result views include overview and positions disclosures\n');
})().catch(error=>{console.error(error);process.exitCode=1;});
