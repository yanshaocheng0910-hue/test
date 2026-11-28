"""Application-owned HMAC user-stream compatibility for pinned Nautilus 1.231.0.

Upstream source/site-packages remain untouched. Orders, events, reconciliation and
transport stay in the official adapter. Only Spot TESTNET HMAC subscription differs.
An API-key signature subscription is not an Ed25519 authenticated WS session.
"""
from importlib.metadata import version
from nautilus_trader.adapters.binance.common.enums import BinanceAccountType, BinanceEnvironment, BinanceKeyType
from nautilus_trader.adapters.binance.factories import BinanceLiveExecClientFactory
from nautilus_trader.adapters.binance.websocket.user import BinanceUserDataWebSocketClient


class SpotTestnetHmacStream(BinanceUserDataWebSocketClient):
    async def session_logon(self):
        # Official execution client calls this before subscribe. HMAC does not
        # perform session.logon; only a successful signed subscription proves auth.
        if self._base_url != 'wss://ws-api.testnet.binance.vision/ws-api/v3' or self._is_futures or self._ed25519_key is not None:
            raise ValueError('Unsupported stream compatibility scope')
        return {}  # no network request and _is_authenticated remains false

    async def subscribe_user_data_stream(self, pre_dispatch_hook=None):
        self._dispatch_paused = True
        try:
            params = {'apiKey': self._api_key, 'timestamp': self._clock.timestamp_ms()}
            payload = '&'.join(f'{key}={params[key]}' for key in sorted(params))
            params['signature'] = self._get_sign(payload)
            response = await self._send_request('userDataStream.subscribe.signature', params)
            subscription_id = response.get('result', {}).get('subscriptionId')
            if not isinstance(subscription_id, int) or subscription_id < 0:
                raise RuntimeError('Missing signed stream subscription acknowledgement')
            self._subscription_id = str(subscription_id)
            self._is_authenticated = True
            if pre_dispatch_hook is not None:
                await self._safe_pre_dispatch_hook(pre_dispatch_hook)
            return self._subscription_id
        except Exception:
            self._is_authenticated = False
            raise
        finally:
            self._resume_dispatch()


def validate_config(config):
    if version('nautilus_trader') != '1.231.0':
        raise ValueError('Pinned adapter version required')
    if (config.environment != BinanceEnvironment.TESTNET or config.account_type != BinanceAccountType.SPOT
            or config.key_type != BinanceKeyType.HMAC or config.proxy_url or config.us
            or config.base_url_http != 'https://testnet.binance.vision'
            or config.base_url_ws != 'wss://ws-api.testnet.binance.vision/ws-api/v3'
            or not config.api_key or not config.api_secret
            or config.max_retries is not None):
        raise ValueError('Only explicit Spot Testnet HMAC without retries is supported')


class SpotTestnetHmacExecFactory(BinanceLiveExecClientFactory):
    @staticmethod
    def create(loop, name, config, msgbus, cache, clock):
        validate_config(config)
        client = BinanceLiveExecClientFactory.create(loop, name, config, msgbus, cache, clock)
        # Replace unconnected stream only, keeping upstream order submission,
        # native event parser, account updates and recovery hook unchanged.
        client._ws_client = SpotTestnetHmacStream(
            clock=clock, base_url=config.base_url_ws,
            handler=client._handle_user_ws_message, api_key=config.api_key,
            api_secret=config.api_secret, loop=loop, is_futures=False,
            is_ed25519=False, on_resubscribe=client._reconcile_after_resubscribe,
        )
        original_connect = client._connect
        async def monitored_connect():
            try:
                await original_connect()
            except Exception as exc:
                # Keep only whitelisted categories; transport exceptions may contain auth.
                text = str(exc).lower()
                categories = [word for word in ('timeout', 'timed out', 'certificate', 'handshake', 'timestamp', 'signature', 'api-key', 'rate limit', 'unauthorized', 'connection reset') if word in text]
                client._quant1_connect_failure = {'type':type(exc).__name__, 'categories':categories}
                raise
        client._connect = monitored_connect
        return client
