// Display-only translations. Frozen source metadata and exported originals are unchanged.
const limitations:Record<string,string>={
 'Only this fixed 60-second top-5/trade window; no full-depth or day coverage claim.':'仅覆盖这段固定 60 秒的前五档盘口与成交，不代表完整深度或整日行情。',
 'Downloaded gzip prefixes have no final gzip CRC; stored prefix SHA verifies local bytes, not the full daily archive.':'下载的是 gzip 前缀片段，没有完整文件末尾 CRC；片段 SHA 只核验已保存字节，不核验整个日归档。',
 'Vendor local_timestamp models historical receipt; it is not our own historical live availability evidence.':'供应商 local_timestamp 用于表示其历史接收时刻，不是本机当时实时可得的证据。',
 'No Funding settlement inside the supplied short trace; no Gas; cost coverage is not asserted complete.':'这段已提供的短轨迹内没有 Funding 结算，也没有 Gas 事件；不据此声称费用覆盖完整。',
 'Provider public access is not an open redistribution or commercial-use license.':'供应商允许公开访问，不等于授予开放再分发或商业使用许可。',
};
export function sourceLimitationText(value:string){return limitations[value]??value;}
