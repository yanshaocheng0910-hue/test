// Presentation aliases for known demo records only. Frozen records and exports stay untouched.
// Match both ID and original name: future user edits or new records are never renamed.
const aliases: Record<string, {original:string;display:string}> = {
  "70c7aa3d-3e13-49d4-b284-28f1a66f5f99": {
    "original": "CSV 版本验收 · SMA 20/60",
    "display": "BTCUSDT 现货 · CSV 数据回测"
  },
  "870cfaec-76c2-49fe-8356-a85044d2f455": {
    "original": "浏览器验收 A · SMA 20/60",
    "display": "BTCUSDT 现货 · SMA 20/60"
  },
  "dbb6e82b-d1c5-43e8-b130-c1bfaafbdf3c": {
    "original": "浏览器验收 B · SMA 10/40",
    "display": "BTCUSDT 现货 · SMA 10/40"
  },
  "f2b4f035-e856-4c51-9244-6f2036e5da6a": {
    "original": "公开归档验收 · SMA 20/60",
    "display": "BTCUSDT 现货 · 历史归档回测"
  },
  "fa3e9da0-2660-404c-adec-a1bc562d8e9b": {
    "original": "6.2 补齐 · 实验室永续回归",
    "display": "BTCUSDT 永续 · SMA 回测"
  },
  "008fdacd-f57c-4508-b2c7-88cd558d6ec1": {
    "original": "6.2 正常实盘 · 未接入未授权",
    "display": "BTCUSDT 现货实盘 · 配置草稿"
  },
  "058fd2df-35a8-4199-97d2-457d3dcdd8b5": {
    "original": "6.2 事件回放 · L2与研究事件",
    "display": "盘口与研究事件 · 合成场景"
  },
  "255f6549-b45c-4737-a283-2f84ddac1196": {
    "original": "6.2 补齐 · 真实历史盘口与逐笔",
    "display": "BTCUSDT 永续 · 盘口与逐笔回放"
  },
  "3649aa27-0e7b-48b5-9f22-9774fb47a2f9": {
    "original": "6.2 Paper · 独立回放与停止",
    "display": "Paper · 指定数据回放"
  },
  "711adc7d-4410-4ef8-981f-e6b73e8a521a": {
    "original": "6.2 链上成本场景 · Gas记账",
    "display": "Gas 成本 · 合成场景"
  },
  "86804460-5d4c-4edb-85e2-113135eee047": {
    "original": "6.2 测试网 · 暂无账号",
    "display": "BTCUSDT 现货测试网 · 配置草稿"
  },
  "bbbbd6a0-6afe-4899-b301-5cdb63a45f04": {
    "original": "6.2 补齐 · 永续K线与真实Funding",
    "display": "BTCUSDT 永续 · 含资金费率"
  },
  "c677912c-8827-4724-810d-f054b1fc6058": {
    "original": "6.2 永续事件 · Funding记账",
    "display": "永续资金费率 · 合成场景"
  },
  "c912825c-59fc-40af-859a-1c5f31c99aac": {
    "original": "6.2 快速回测 · 滑点与初仓",
    "display": "BTCUSDT 现货 · 含滑点与初始持仓"
  },
  "fa75a5b3-1880-497e-8922-30220e16c1f2": {
    "original": "6.2 小资金实盘 · 未接入未授权",
    "display": "BTCUSDT 小资金实盘 · 配置草稿"
  }
};
export function recordName(record: {id:string;name?:string}|null|undefined): string {
 if (!record) return '';
 const alias=aliases[record.id];
 return alias && record.name===alias.original ? alias.display : record.name||record.id;
}
