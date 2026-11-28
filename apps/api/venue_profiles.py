"""Pinned official venue configurations; no environment lookup or network operation.

These are configuration capabilities, NOT evidence of account connectivity or fills.
Only a separately authorized worker may resolve the listed server environment names,
provide credentials, build clients, and start a node. Never serialize NativeNodeBundle.
"""
from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
import importlib
import importlib.util
from typing import Any, Mapping, Sequence

ENGINE_VERSION = "1.231.0"
SOURCE_COMMIT = "27a8e54e7ac3c57d6cbf8891f0283dfbaee97317"
_EXTERNAL_MODES = frozenset({"testnet", "small_live", "live"})


class VenueConfigurationError(ValueError):
    """A rejected profile, missing optional dependency, or invalid local binding."""


def _binance_endpoints(product: str, native_environment: str) -> dict[str, str]:
    from nautilus_trader.adapters.binance.common.enums import BinanceAccountType, BinanceEnvironment
    from nautilus_trader.adapters.binance.common.urls import (
        get_http_base_url, get_ws_api_base_url, get_ws_base_url, get_ws_private_base_url,
    )
    account = BinanceAccountType.SPOT if product == "spot" else BinanceAccountType.USDT_FUTURES
    env = BinanceEnvironment[native_environment]
    return {
        "http": get_http_base_url(account, env, False),
        "data_ws": get_ws_base_url(account, env, False),
        "execution_ws": get_ws_api_base_url(account, env, False),
        "execution_stream_ws": get_ws_private_base_url(account, env, False),
    }


def _catalog() -> list[dict[str, Any]]:
    rows = []
    for venue, products in (("binance", ("spot", "usdt_futures")),
                            ("hyperliquid", ("spot", "perp")),
                            ("polymarket", ("outcome",))):
        variants = ["testnet", "small_live", "live"]
        if venue == "binance":
            variants.insert(1, "demo")
        if venue == "polymarket":
            variants = ["small_live", "live"]
        for product in products:
            for variant in variants:
                profile_id = f"{venue}_{product}_{variant}"
                native_env = "TESTNET" if variant == "testnet" else (
                    "DEMO" if variant == "demo" else "LIVE" if venue == "binance" else "MAINNET")
                mode = "testnet" if variant == "demo" else variant
                if venue == "binance":
                    required, optional = ["api_key", "api_secret"], []
                    endpoints = _binance_endpoints(product, native_env)
                    fallback = ["BINANCE_API_KEY", "BINANCE_API_SECRET", "BINANCE_TESTNET_API_KEY",
                                "BINANCE_TESTNET_API_SECRET", "BINANCE_FUTURES_TESTNET_API_KEY",
                                "BINANCE_FUTURES_TESTNET_API_SECRET", "BINANCE_DEMO_API_KEY", "BINANCE_DEMO_API_SECRET"]
                    differences = ["测试网/Demo 使用独立测试资产与凭证；接口、流动性、成交及重置机制不能代表主网。",
                                   "USD-M TESTNET 与 DEMO 的部分 HTTP/WS 端点在固定原生版本中相同；不据 URL 相同推断账户相同。"]
                elif venue == "hyperliquid":
                    required, optional = ["private_key"], ["account_address", "vault_address"]
                    host = "api.hyperliquid-testnet.xyz" if variant == "testnet" else "api.hyperliquid.xyz"
                    endpoints = {"info_http": f"https://{host}/info", "execution_http": f"https://{host}/exchange",
                                 "data_ws": f"wss://{host}/ws", "execution_ws": f"wss://{host}/ws"}
                    fallback = ["HYPERLIQUID_PK", "HYPERLIQUID_TESTNET_PK", "HYPERLIQUID_VAULT",
                                "HYPERLIQUID_TESTNET_VAULT", "HYPERLIQUID_ACCOUNT_ADDRESS"]
                    differences = ["固定适配器仅 MAINNET/TESTNET；不把 Paper 或 Mock 改名为 Demo。",
                                   "spot/perp 显式限制产品；主账户、代理钱包和 vault 需用户另行绑定核验。"]
                else:
                    required = ["private_key", "funder", "api_key", "api_secret", "passphrase"]
                    optional = []
                    endpoints = {"http": "https://clob.polymarket.com",
                                 "data_api": "https://data-api.polymarket.com",
                                 "data_ws": "wss://ws-subscriptions-clob.polymarket.com/ws/",
                                 "execution_ws": "wss://ws-subscriptions-clob.polymarket.com/ws/"}
                    fallback = ["POLYMARKET_PK", "POLYMARKET_FUNDER", "POLYMARKET_API_KEY",
                                "POLYMARKET_API_SECRET", "POLYMARKET_PASSPHRASE", "GAMMA_API_URL"]
                    differences = ["固定官方适配器是 Polygon 主网，没有 testnet/demo 配置；未支持组合明确拒绝。",
                                   "原生 data factory 也构造认证客户端，不是无凭证公共行情入口。",
                                   "此最小配置只支持 signature_type=0 EOA；代理钱包签名模式未纳入当前封装。"]
                fields = required + optional
                rows.append({
                    "id": profile_id, "profile_id": profile_id, "venue": venue, "product": product,
                    "variant": variant, "mode": mode, "native_environment": native_env,
                    "real_funds": mode in {"small_live", "live"}, "endpoints": endpoints,
                    "account_product_scope": f"{venue}:{native_env}:{product}:{variant}",
                    "credential_env_names": {name: f"QUANT1_{profile_id.upper()}_{name.upper()}" for name in fields},
                    "required_credential_fields": required, "optional_credential_fields": optional,
                    "native_fallback_env_names": fallback,
                    "native_factory": f"nautilus_trader.adapters.{venue}.factories",
                    "engine_version": ENGINE_VERSION, "source_commit": SOURCE_COMMIT,
                    "source_files": [f"nautilus_trader/adapters/{venue}/config.py", f"nautilus_trader/adapters/{venue}/factories.py"],
                    "external_validation": "not_performed", "account_verified": False,
                    "strategy_runtime_scope": "BTCUSDT spot only; other products are configuration capabilities, not end-to-end trading validation",
                    "differences": differences + [
                        "小资金和正常实盘使用同一主网；独立变量名/配置不是独立账户证明，必须核验账户身份、权限及资金限额。",
                        "没有测试账户或主网授权时不得以本地构造通过冒称真实连接、下单或成交已验收。",
                    ],
                })
    return rows


def list_profiles() -> list[dict[str, Any]]:
    """Public metadata only; never checks or returns an environment value."""
    return deepcopy(_catalog())


def get_profile(profile: str | Mapping[str, Any]) -> dict[str, Any]:
    identifier = profile if isinstance(profile, str) else profile.get("profile_id", profile.get("id"))
    for item in _catalog():
        if item["id"] == identifier:
            # Client-supplied endpoint/credential/name overrides are never consulted.
            return deepcopy(item)
    raise VenueConfigurationError("不支持的场所/产品/环境组合；不会回退主网、Paper 或 Mock")


def preflight_profile(profile_id: str, mode: str) -> dict[str, Any]:
    profile = get_profile(profile_id)
    if mode not in _EXTERNAL_MODES or mode != profile["mode"]:
        raise VenueConfigurationError("运行模式与固定场所 profile 不匹配；模拟模式不能装配真实执行适配器")
    from importlib.metadata import version
    pinned = version("nautilus_trader") == ENGINE_VERSION
    dependency = profile["venue"] != "polymarket" or importlib.util.find_spec("py_clob_client_v2") is not None
    checks = [
        {"name": "pinned_native_version", "passed": pinned, "detail": ENGINE_VERSION},
        {"name": "optional_dependency", "passed": dependency,
         "detail": "py-clob-client-v2 >=1.0.2,<2.0.0" if not dependency else "available"},
    ]
    return {"profile_id": profile_id, "mode": mode, "ready": pinned and dependency,
            "ready_scope": "local_native_configuration_only", "operational_ready": False,
            "credential_status": "not_inspected", "external_validation": "not_performed",
            "checks": checks, "differences": profile["differences"],
            "credential_env_names": profile["credential_env_names"],
            "required_external_conditions": ["用户独立账户与凭证", "首次新币批准", "真实资金授权及风险上限", "真实连通/回报及账本核对"],
            "historical_validation_policy": "缺少或跳过历史/Paper/Testnet 仅提示留痕，不单独拒绝实盘；账户、授权、准入、风险仍需验证"}


@dataclass(frozen=True, repr=False)
class NativeNodeBundle:
    config: Any = field(repr=False)
    data_factories: Mapping[str, type] = field(repr=False)
    exec_factories: Mapping[str, type] = field(repr=False)
    profile_id: str
    credentials_supplied: bool

    def __repr__(self) -> str:
        return f"NativeNodeBundle(profile_id={self.profile_id!r}, credentials_supplied={self.credentials_supplied}, config=<redacted>)"


def build_node_config(
    profile: str | Mapping[str, Any], credentials: Mapping[str, str] | None = None, *,
    instrument_ids: Sequence[str] = (), trader_id: str = "QUANT1-001",
    max_order_notional: Decimal | int | str | None = None,
) -> NativeNodeBundle:
    """Construct real native typed configurations and factory classes, without I/O.

    ``credentials=None`` is a blueprint, NOT permission to build/run clients. Explicit
    credentials come only from the authorized worker. No credential values are read,
    logged, serialized or persisted here. A worker must clear all shared native env
    fallbacks in its isolated process before building clients (especially vault fields).
    """
    selected = get_profile(profile)
    check = preflight_profile(selected["id"], selected["mode"])
    if not check["ready"]:
        failed = [item["name"] for item in check["checks"] if not item["passed"]]
        raise VenueConfigurationError("原生配置前置条件不满足: " + ", ".join(failed))
    fields = selected["required_credential_fields"] + selected["optional_credential_fields"]
    supplied = dict(credentials) if credentials is not None else None
    if supplied is not None:
        if set(supplied) - set(fields):
            raise VenueConfigurationError("凭证包含未知字段；不接受 URL、账户模式或环境覆盖")
        if any(not isinstance(value, str) or not value.strip() for value in supplied.values()):
            raise VenueConfigurationError("凭证字段必须为非空字符串（值不回显）")
        if any(name not in supplied for name in selected["required_credential_fields"]):
            raise VenueConfigurationError("缺少必需凭证字段（值不回显）")
    secret = {name: supplied.get(name) if supplied else None for name in fields}
    from nautilus_trader.config import InstrumentProviderConfig, LiveRiskEngineConfig, TradingNodeConfig
    from nautilus_trader.model.identifiers import InstrumentId
    venue = selected["venue"].upper()
    ids = frozenset(InstrumentId.from_str(value) for value in instrument_ids)
    if any(item.venue.value != venue for item in ids):
        raise VenueConfigurationError("标的场所与 profile 不一致")
    for item in ids:
        symbol = item.symbol.value
        if selected["venue"] == "binance" and (symbol.endswith("-PERP") != (selected["product"] == "usdt_futures")):
            raise VenueConfigurationError("Binance 标的产品与账户产品不一致")
        if selected["venue"] == "hyperliquid" and not symbol.endswith("-SPOT" if selected["product"] == "spot" else "-PERP"):
            raise VenueConfigurationError("Hyperliquid 标的产品与账户产品不一致")
    provider = InstrumentProviderConfig(load_all=False, load_ids=ids)
    module = importlib.import_module(f"nautilus_trader.adapters.{selected['venue']}.config")
    factories = importlib.import_module(selected["native_factory"])
    endpoints = selected["endpoints"]
    if selected["venue"] == "binance":
        from nautilus_trader.adapters.binance.common.enums import BinanceAccountType, BinanceEnvironment
        kwargs = dict(instrument_provider=provider,
                      account_type=BinanceAccountType.SPOT if selected["product"] == "spot" else BinanceAccountType.USDT_FUTURES,
                      environment=BinanceEnvironment[selected["native_environment"]], base_url_http=endpoints["http"])
        # Market data is deliberately public; no execution credentials on data client.
        data = module.BinanceDataClientConfig(**kwargs, base_url_ws=endpoints["data_ws"])
        execution = module.BinanceExecClientConfig(**kwargs, **secret, base_url_ws=endpoints["execution_ws"],
                                                   base_url_ws_stream=endpoints["execution_stream_ws"])
        prefix = "Binance"
    elif selected["venue"] == "hyperliquid":
        from nautilus_trader.adapters.hyperliquid.enums import HyperliquidProductType
        from nautilus_trader.core.nautilus_pyo3 import HyperliquidEnvironment
        kwargs = dict(instrument_provider=provider, environment=getattr(HyperliquidEnvironment, selected["native_environment"]),
                      product_types=(HyperliquidProductType.SPOT if selected["product"] == "spot" else HyperliquidProductType.PERP,),
                      base_url_ws=endpoints["data_ws"])
        data = module.HyperliquidDataClientConfig(**kwargs)
        execution = module.HyperliquidExecClientConfig(**kwargs, **secret, include_builder_attribution=False)
        prefix = "Hyperliquid"
    else:
        kwargs = dict(instrument_provider=provider, **secret, signature_type=0,
                      base_url_http=endpoints["http"], base_url_ws=endpoints["data_ws"])
        data = module.PolymarketDataClientConfig(**kwargs)
        execution = module.PolymarketExecClientConfig(**kwargs, base_url_data_api=endpoints["data_api"])
        prefix = "Polymarket"
    notionals = {}
    if max_order_notional is not None:
        try:
            amount = Decimal(str(max_order_notional))
            if not amount.is_finite() or amount < 1:
                raise ValueError
        except (InvalidOperation, ValueError):
            raise VenueConfigurationError("单笔名义金额上限必须为至少 1 的有限正数") from None
        if not ids:
            raise VenueConfigurationError("设置单笔上限必须绑定明确标的")
        notionals = {str(item): int(amount) for item in ids}  # conservative rounding down
    config = TradingNodeConfig(trader_id=trader_id, data_clients={venue: data}, exec_clients={venue: execution},
                               risk_engine=LiveRiskEngineConfig(bypass=False, max_notional_per_order=notionals))
    execution_factory = getattr(factories, prefix + "LiveExecClientFactory")
    if selected["id"] == "binance_spot_testnet":
        # Pinned official Spot stream only logs on with Ed25519. Keep native order
        # handling, but use Binance's signed subscription for our HMAC test key.
        from .spot_testnet_stream import SpotTestnetHmacExecFactory
        execution_factory = SpotTestnetHmacExecFactory
    return NativeNodeBundle(config, {venue: getattr(factories, prefix + "LiveDataClientFactory")},
                            {venue: execution_factory}, selected["id"], supplied is not None)


def assemble_trading_node(bundle: NativeNodeBundle, *, loop: Any = None) -> Any:
    """Instantiate TradingNode and register official factories; NEVER build/start.

    The returned node has no constructed clients and no connection. Authorized worker
    code must supply isolated credentials, shared strategy/risk and audited consent
    before invoking native build/run. Caller owns disposal and the event loop.
    """
    from nautilus_trader.live.node import TradingNode
    node = TradingNode(config=bundle.config, loop=loop)
    for name, factory in bundle.data_factories.items():
        node.add_data_client_factory(name, factory)
    for name, factory in bundle.exec_factories.items():
        node.add_exec_client_factory(name, factory)
    return node
