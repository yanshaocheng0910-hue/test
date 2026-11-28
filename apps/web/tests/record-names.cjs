const fs=require('node:fs'),path=require('node:path'),vm=require('node:vm'),assert=require('node:assert/strict');
const ts=require('typescript');const result={};
vm.runInNewContext(ts.transpileModule(fs.readFileSync(path.resolve(__dirname,'../src/record-names.ts'),'utf8'),{compilerOptions:{target:ts.ScriptTarget.ES2022,module:ts.ModuleKind.CommonJS}}).outputText,{exports:result});
const {recordName}=result;
const record={id:'870cfaec-76c2-49fe-8356-a85044d2f455',name:'浏览器验收 A · SMA 20/60',status:'completed',summary:{net_pnl:-12.3},config:{name:'frozen'}};
const before=JSON.stringify(record);
assert.equal(recordName(record),'BTCUSDT 现货 · SMA 20/60');assert.equal(JSON.stringify(record),before);
assert.equal(recordName({...record,name:'我重新命名的实验'}),'我重新命名的实验');
assert.equal(recordName({...record,id:'new-user-record'}),record.name);
assert.equal(recordName(null),'');assert.equal(recordName({id:'unnamed'}),'unnamed');
assert.match(recordName({id:'86804460-5d4c-4edb-85e2-113135eee047',name:'6.2 测试网 · 暂无账号'}),/配置草稿$/);
assert.match(recordName({id:'058fd2df-35a8-4199-97d2-457d3dcdd8b5',name:'6.2 事件回放 · L2与研究事件'}),/合成场景$/);
assert.match(recordName({id:'255f6549-b45c-4737-a283-2f84ddac1196',name:'6.2 补齐 · 真实历史盘口与逐笔'}),/永续/);
for(const filename of ['ExperimentLibrary','EnvironmentCenter']) {
 const s=fs.readFileSync(path.resolve(__dirname,'../src/components/'+filename+'.vue'),'utf8');
 assert.match(s,/recordName/);assert.match(s,/:title="(?:run|record)\.name"/);
 assert.match(s,/\$\{recordName\((?:r|record)\)\} \$\{(?:r|record)\.name\}/);
}
console.log('PASS aliases are presentation-only; ID + exact-name guard; original/export data unchanged; draft and synthetic scope retained; search supports both names');
