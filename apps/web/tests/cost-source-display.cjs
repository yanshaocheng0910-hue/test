// Actual display helpers only; no metadata mutation or accounting changes.
const fs=require('node:fs'),path=require('node:path'),vm=require('node:vm'),assert=require('node:assert/strict'),ts=require('typescript');
function load(name){const exports={};vm.runInNewContext(ts.transpileModule(fs.readFileSync(path.resolve(__dirname,'../src/'+name+'.ts'),'utf8'),{compilerOptions:{target:ts.ScriptTarget.ES2022,module:ts.ModuleKind.CommonJS}}).outputText,{exports,require:dependency=>load(dependency.replace('./',''))});return exports;}
const cost=load('cost-display'),source=load('source-display');
assert.deepEqual(Array.from(cost.costColumns.slice(0,7),c=>c.key),['kind','event_time','position_quantity','rate','mark_price','amount','account_delta']);
assert.equal(cost.costCell('2025-07-01T08:00:00.007Z','exacttime'),'2025-07-01 08:00:00.007 UTC');
assert.equal(cost.costCell(0.00000123,'cost'),'0.00000123');assert.equal(cost.costCell(0.0001,'rate'),'0.00010000');assert.equal(cost.costCell(null,'cost'),'—');assert.equal(cost.costCell(0,'cost'),'0.00000000');
const evidence={limitations:[
 'Only this fixed 60-second top-5/trade window; no full-depth or day coverage claim.',
 'Downloaded gzip prefixes have no final gzip CRC; stored prefix SHA verifies local bytes, not the full daily archive.',
 'Vendor local_timestamp models historical receipt; it is not our own historical live availability evidence.',
 'No Funding settlement inside the supplied short trace; no Gas; cost coverage is not asserted complete.',
 'Provider public access is not an open redistribution or commercial-use license.',
]};const frozen=JSON.stringify(evidence);const translated=evidence.limitations.map(source.sourceLimitationText);assert.ok(translated.every(t=>/[\u4e00-\u9fff]/.test(t)));assert.equal(JSON.stringify(evidence),frozen);assert.equal(source.sourceLimitationText('未收录的新来源限制'),'未收录的新来源限制');
process.stdout.write('PASS cost table prioritizes amount and preserves millisecond settlement time/small values\nPASS five historical limits translate only for display; originals remain unchanged\n');
