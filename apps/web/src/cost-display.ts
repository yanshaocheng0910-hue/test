import {number} from './format';
export const costColumns:{key:string;label:string;kind?:string}[]=[
 {key:'kind',label:'类型',kind:'costkind'},{key:'event_time',label:'结算时间 UTC（毫秒）',kind:'exacttime'},
 {key:'position_quantity',label:'仓位 BTC',kind:'qty'},{key:'rate',label:'费率（小数）',kind:'rate'},
 {key:'mark_price',label:'计价价格 USDT',kind:'money'},{key:'amount',label:'净成本 USDT',kind:'cost'},
 {key:'account_delta',label:'账户变动 USDT',kind:'cost'},{key:'balance_before',label:'结算前余额 USDT',kind:'cost'},
 {key:'balance_after',label:'结算后余额 USDT',kind:'cost'},{key:'reference',label:'来源引用'},
 {key:'native_account_adjusted',label:'原生账户记账',kind:'nativebool'},
 {key:'available_at',label:'事件可用时间 UTC',kind:'exacttime'},{key:'id',label:'成本事件 ID'},
];
export function costCell(value:unknown,kind?:string):string|null{
 if(kind==='exacttime')return typeof value==='string'?value.replace('T',' ').replace(/Z$/,' UTC'):'—';
 if(kind==='cost'||kind==='rate')return number(value,8);
 if(kind==='nativebool')return value===true?'已记账':value===false?'未记账':'—';
 if(kind==='costkind')return value==='funding'?'资金费':value==='gas'?'Gas':value==null?'—':String(value);
 return null;
}
