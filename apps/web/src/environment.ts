import type {EnvironmentMode,EnvironmentRecord,Preflight,VenueProfile} from './environment-types';
export const modeLabels:Record<EnvironmentMode,string>={fast_backtest:'快速 K 线回测',event_replay:'高精度事件回放',paper:'Paper',testnet:'Testnet / Demo',small_live:'小资金实盘',live:'正常实盘'};
export const environmentStatus=(status:string)=>({draft:'已保存草稿',prechecking:'预检中',running:'运行中',stopping:'停止中',stopped:'已停止',completed:'已完成',failed:'失败',interrupted:'已中断',blocked:'预检阻断'} as Record<string,string>)[status]||status;
export const isLive=(mode:EnvironmentMode)=>mode==='small_live'||mode==='live';
export const isExternal=(mode:EnvironmentMode)=>isLive(mode)||mode==='testnet';
export const usesEvents=(mode:EnvironmentMode)=>mode==='event_replay'||mode==='paper';
export const activeEnvironment=(record:EnvironmentRecord)=>['prechecking','running','stopping'].includes(record.status);
export function canStartEnvironment(record:EnvironmentRecord|null,preflight:Preflight|null,profile?:VenueProfile){
 if(!record||!['draft','completed','stopped','failed','interrupted','blocked'].includes(record.status)||!preflight||!preflight.ready||preflight.checks.some(c=>c.status==='blocked')||activeEnvironment(record))return false;
 if(preflight.environment_id&&preflight.environment_id!==record.id)return false;
 if(isLive(record.mode))return profile?.authorized===true&&profile.configured===true&&profile.credentials_present===true&&preflight.checks.some(c=>c.id==='local_authorization'&&c.status==='pass');
 return true;
}
export function displayEvidence(value:unknown):string{if(value===null||value===undefined||value==='')return '未提供';return Array.isArray(value)?value.map(String).join('；'):typeof value==='object'?JSON.stringify(value):String(value);}

export function eventSourceLabel(source:{is_fixture?:boolean;source_kind?:string;source_status?:string}):string{
 if(source.is_fixture||source.source_kind==='fixture')return '合成夹具 · 非真实历史';
 if(source.source_kind==='public_historical_trace')return source.source_status==='source_artifact_verified'?'公开历史片段 · 源文件已核验':'公开历史片段 · 校验状态另核';
 if(source.source_status==='source_artifact_verified')return '源文件已核验 · 覆盖另核';
 if(source.source_status==='official_archive_checksum_verified')return '官方归档 · 校验和通过（非完整性担保）';
 if(source.source_kind==='user_import_unverified'||source.source_status==='unverified')return '用户来源 · 未核验';
 return '来源与覆盖待确认';
}
