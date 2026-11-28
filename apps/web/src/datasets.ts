import type {Dataset} from './types';

export function sourceLabel(data?:Pick<Dataset,'source_status'|'source_kind'>):string {
 if(!data)return '未选择数据版本';
 if(data.source_status==='official_archive_checksum_verified')return '官方归档 · 校验和通过';
 if(data.source_kind==='user_csv')return '本地 CSV · 来源未核验';
 if(data.source_kind==='legacy_unknown')return '旧样本 · 来源未登记';
 if(data.source_status==='unverified')return '来源未核验';
 return '来源状态待确认';
}

export function datasetLimits(data?:Dataset){
 if(!data)return {start:'',end:''};
 const hour=3600000,day=24*hour;
 const first=Date.parse(data.start)+(data.warmup_bars??0)*hour,last=Date.parse(data.end);
 return {start:data.backtest_start_min?.slice(0,10)||(Number.isFinite(first)?new Date(Math.ceil(first/day)*day).toISOString().slice(0,10):''),end:data.backtest_end_max?.slice(0,10)||(Number.isFinite(last)?new Date(Math.floor(last/day)*day).toISOString().slice(0,10):'')};
}

export function datasetReady(data:Dataset){
 const limits=datasetLimits(data);
 return data.validation_status!=='invalid'&&!!limits.start&&!!limits.end&&limits.start<limits.end;
}

export function sourceCaution(data?:Dataset){
 if(!data)return '请选择一个固定版本，来源和许可随版本分别记录。';
 if(data.source_status==='official_archive_checksum_verified')return '只确认来自官方归档且文件校验和一致，不代表行情绝对真实或完整。';
 return data.source_note||'原始行情来源未核验，不当作已验证交易所数据。';
}

export function licenseLabel(data?:Dataset){return data?.license?.name||data?.license?.id||'许可未登记';}
