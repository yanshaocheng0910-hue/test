# 来源与适配记录

- 原生引擎：安装包 `nautilus_trader==1.231.0`，本地上游源码固定提交 `27a8e54e7ac3c57d6cbf8891f0283dfbaee97317`。原许可证保存在 `D:\quant1\nautilus_trader\LICENSE`，不修改上游代码。
- 公开 API 使用：`BacktestEngine`、`Strategy`、`StrategyConfig`、`Bar`、`FillModel`、`CurrencyPair`、`MakerTakerFeeModel`（引擎默认）、原生订单／成交／持仓／账户缓存与报告。
- 规格参考：上游 `nautilus_trader/test_kit/providers.py` 的 `btcusdt_binance`。只沿用固定测试规格和数量／价格精度，将场所改为 SIM 并配置费用；不是历史交易所规则证明。
- 业务规则来源：`D:\quant\runtime\user_data\strategies\ResearchBaselines.py` 的 C01 上下穿条件。本轮重新写 Nautilus 事件适配并将 EMA 明确改为 SMA；未复制 Freqtrade 引擎或虚构兼容结果。旧项目的 FreqUI／Freqtrade 许可继续由其原项目保存。
- 固定数据：旧目录 `D:\quant\data\research-datasets\cb31363bf0c19d35af2695aba05858bff28009d4c684bc9f7ccb6bba6cf8be49`。
- Feather SHA256：`8bcec97919590bd3f44df0bcb8c3f4be4654b9146d99b620558829fcb046cb35`。该文件为旧项目历史文件，来源未登记／未核验；数据形状、连续性、字节完整性通过不等于外部来源真实可信。
- 适配细节：pandas 3 的只读 `.values` 不被固定 v1 的 Cython `BarDataWrangler` 接受，故用公开 `Bar` 构造器逐行转换，不修改安装包或上游源文件。
- 模型重要限制：上游 `backtest/engine.pyx` 的 `_process_trade_ticks_from_bar` 按 OHLC 分段量模拟；市价订单耗尽模拟量后的余量使用一个 tick 不利续成。代码没有抹去原生分次成交和价差。

本目录新增的是本机接口、任务隔离、数据校验与结果映射层，不把这些代码称为官方 NautilusTrader UI。


## 数据中心扩展来源

- 复用规则来源：`D:\quant\runtime\market_data.py` 的显式 UTC、有限值、OHLC、原文 SHA、预览确认绑定、coverage 设计；`research_datasets.py` 的不可变版本指纹、拒绝路径链接与不回退原则。新适配不依赖 Freqtrade 的 Feather 发布器，不合并覆盖旧数据。
- 官方公开归档固定为 data.binance.vision 的 spot/monthly/klines/BTCUSDT/1h；每次真实 URL、获取 UTC、ZIP/CHECKSUM/解包 CSV SHA 写进 source_artifacts。
- 2025-01 起官方 Spot 归档以微秒解析，早期档案显式毫秒；不靠位数猜测。CSV由用户明确选择 ISO/ms/us。
- 许可证据：`D:\quant1\references\binance-public-data\TERMS_AND_CONDITIONS.md`，SHA256 `99c4921dbe023cd68c1a447775707d621453cc78aec6ac0bfe2e6c06a5114ee0`，获取于 2026-11-27T06:40:59.377834+00:00；下载的每个新官方版本内复制同一已审快照并验哈希，不自动宣称之后条款没有变化。
- 官方条款为 CC BY-NC-SA 4.0，限非商业研究，商业另许可；官方下载脚本的 MIT 许可不得冒充数据许可。来源核验、字节校验、行情真实性与许可是不同维度。
