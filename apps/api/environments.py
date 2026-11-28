"""Independent environment instances and owned workers, not a replacement trading engine."""
from __future__ import annotations

import csv
import hashlib
import io
import json
import math
import os
from pathlib import Path
import subprocess
import sys
import threading
import time
from typing import Literal
from uuid import UUID, uuid4
import zipfile

from pydantic import BaseModel, ConfigDict, Field, model_validator

from .common import ROOT, VERSION, RunRequest, atomic_json, now, select_frame

Mode = Literal['fast_backtest', 'event_replay', 'paper', 'testnet', 'small_live', 'live']
SIM_MODES = {'fast_backtest', 'event_replay', 'paper'}
LABELS = {'fast_backtest': '快速 K 线回测', 'event_replay': '高精度事件回放', 'paper': 'Paper 指定回放',
          'testnet': 'Testnet / Demo', 'small_live': '小资金实盘', 'live': '正常实盘'}
AUTH_FILE = ROOT / 'config' / 'venue_authorizations.json'
ENV_DIR = ROOT / 'data' / 'environments'
SAFE_ENV = {'SYSTEMROOT','WINDIR','COMSPEC','PATH','PATHEXT','TEMP','TMP','USERPROFILE',
            'HOMEDRIVE','HOMEPATH','LOCALAPPDATA','APPDATA','NUMBER_OF_PROCESSORS'}

class EnvironmentConfig(BaseModel):
    model_config = ConfigDict(extra='forbid', allow_inf_nan=False)
    name: str = Field(min_length=1, max_length=80)
    mode: Mode
    run: RunRequest = Field(default_factory=RunRequest)
    event_dataset_id: str | None = Field(default=None, max_length=100)
    playback_delay_ms: int = Field(default=0, ge=0, le=1000, strict=True)
    venue_profile_id: str | None = Field(default=None, max_length=100)
    skip_validation: bool = False

    @model_validator(mode='after')
    def validate_scope(self):
        self.name = self.name.strip()
        if not self.name or any(ord(c) < 32 for c in self.name):
            raise ValueError('环境名称为空或含控制字符')
        if self.mode in {'event_replay','paper'} and not self.event_dataset_id:
            raise ValueError('事件回放和 Paper 必须明确选定事件版本')
        if self.mode in SIM_MODES and self.venue_profile_id is not None:
            raise ValueError('模拟环境不能绑定测试网或实盘场所凭证配置')
        if self.mode not in SIM_MODES and not self.venue_profile_id:
            raise ValueError('测试网/实盘必须选定独立场所配置')
        return self

class StartRequest(BaseModel):
    model_config = ConfigDict(extra='forbid')
    confirmation: str | None = None

class CompareRequest(BaseModel):
    model_config = ConfigDict(extra='forbid')
    ids: list[str] = Field(min_length=2, max_length=6)

def read(path: Path) -> dict:
    if path.is_symlink() or path.is_junction() or path.stat().st_size > 80 * 1024 * 1024:
        raise ValueError('记录文件异常')
    return json.loads(path.read_text(encoding='utf-8'))

def authorizations() -> dict:
    if not AUTH_FILE.exists():
        return {}
    value = read(AUTH_FILE)
    # Only profile authorizations/limits and environment variable NAMES belong here.
    if set(value) != {'profiles'} or not isinstance(value['profiles'], dict):
        raise ValueError('本机授权文件格式无效；仅接受 profiles 对象')
    allowed={'enabled','dedicated_account_confirmed','account_ref','authorized_modes','instrument_ids','approved_instruments','limits'}
    limit_fields={'capital_cap','max_order_notional','max_position_notional','max_drawdown_limit_pct','daily_loss_limit'}
    for identifier, record in value['profiles'].items():
        if not isinstance(identifier,str) or not isinstance(record,dict) or set(record)-allowed:
            raise ValueError('授权配置只能包含账户绑定、启用、标的批准和风险元数据；禁止放入凭证或任意字段。')
        if not isinstance(record.get('limits',{}),dict) or set(record.get('limits',{}))-limit_fields:
            raise ValueError('授权风险字段无效')
        if 'account_ref' in record and (not isinstance(record['account_ref'],str) or not 1<=len(record['account_ref'])<=120 or any(ord(c)<32 for c in record['account_ref'])):
            raise ValueError('账户引用格式无效')
        for key in ('authorized_modes','instrument_ids','approved_instruments'):
            items=record.get(key,[])
            if not isinstance(items,list) or len(items)>20 or any(not isinstance(x,str) or len(x)>100 for x in items):
                raise ValueError('授权模式或标的列表格式无效')
    return value['profiles']

def native_profiles() -> list[dict]:
    from .venue_profiles import list_profiles
    return list_profiles()

def profile_id(profile: dict):
    return profile.get('id') or profile.get('profile_id')

def profile_by_id(identifier: str) -> dict:
    for item in native_profiles():
        if profile_id(item) == identifier:
            return item
    raise ValueError('场所配置不存在')

def required_credentials(profile):
    names = profile.get('credential_env_names', {})
    return {field:names[field] for field in profile.get('required_credential_fields', names)}


def positive_number(value):
    return not isinstance(value, bool) and isinstance(value, (int, float)) and math.isfinite(value) and value > 0


def safe_profiles() -> list[dict]:
    try:
        auth = authorizations()
    except (ValueError, OSError):
        auth = {}
    result = []
    for p in native_profiles():
        pid = profile_id(p)
        a = auth.get(pid, {})
        names = required_credentials(p)
        result.append({'id': pid, 'label': p.get('label') or p.get('name') or pid,
                       'mode': p.get('mode'), 'venue': p.get('venue'), 'product': p.get('product'),
                       'notes': p.get('differences', []), 'configured': bool(a),
                       'authorized': a.get('enabled') is True,
                       'credentials_present': bool(names) and all(bool(os.environ.get(n)) for n in names.values()),
                       'external_validation': 'not_performed', 'profile': p})
    return result

def capabilities():
    from .event_data import list_event_sources
    from .funding_data import list_funding_sources
    from .testnet_evidence import read_evidence
    try:
        testnet_verified = read_evidence().get('passed', False)
    except (ValueError, OSError):
        testnet_verified = False
    return {'engine': {'name':'NautilusTrader', 'version':VERSION},
            'modes': [
                {'id':'fast_backtest','label':LABELS['fast_backtest'],'execution':'native_simulated',
                 'availability':'implemented','verification':'原生历史 K 线运行、初仓/滑点与账户核对已实测；非收益承诺','notes':['历史 OHLC 与明确成交假设；不是盘口回放']},
                {'id':'event_replay','label':LABELS['event_replay'],'execution':'native_simulated',
                 'availability':'implemented','verification':'原生 L2、分笔成交、拒单/拒撤、延迟、研究事件因果性及适用 Funding/Gas 记账已模拟实测','notes':['现货、SIM永续Funding、L2链上成本场景；不还原真实队列/强平/AMM。合成夹具不是历史实盘数据，外部事件可自行导入。']},
                {'id':'paper','label':LABELS['paper'],'execution':'native_simulated_replay',
                 'availability':'implemented','verification':'指定事件回放与安全停止已隔离实测；不是实时行情已接通','notes':['指定事件回放，不向交易所发单；不是已接实时行情的模拟盘']},
                *[{'id':m,'label':LABELS[m],'execution':'venue_test' if m=='testnet' else 'venue_real',
                   'availability':'conditional','verification':('BTCUSDT 受控原生挂单、撤单、成交与对账已验收（含恢复）；非 SMA 持续运行验收' if m=='testnet' and testnet_verified else '仅本地原生配置/授权与隔离测试；未联机、未下单验收'),'notes':(['详见测试网只读验收回执；不代表其他场所通过，也不授予常驻策略/实盘权限'] if m=='testnet' and testnet_verified else ['需本机独立账户授权和产品能力预检；尚未进行真实账户端到端验收'])} for m in ['testnet','small_live','live']]],
            'event_sources':list_event_sources(), 'funding_sources':list_funding_sources(), 'venue_profiles':safe_profiles(),
            'config_defaults':RunRequest().model_dump(mode='json'),
            'scope':'完整 6.2 的实施与缺口按能力矩阵逐项记录；配置构建不冒充账户联通。Gemini AI 方案未纳入。',
            'live_confirmation_template':'启动真实交易:{environment_id}',
            'server_authorization_file':str(AUTH_FILE)}

def preflight(config: EnvironmentConfig) -> dict:
    checks = []
    snapshot = None
    def add(identifier, label, passed, detail, warning=False):
        checks.append({'id':identifier,'label':label,'status':'warning' if warning else 'pass' if passed else 'blocked','detail':detail})
    add('configuration','配置校验',True,'版本化策略、费用、模拟资金与风险配置已冻结；本预检不发单。')
    if config.mode == 'fast_backtest':
        r=config.run
        valid=r.product in {'spot','perpetual'} and not (r.reject_order_every or r.reject_cancel_every or r.cancel_after_events or r.order_type!='MARKET' or r.post_only or r.limit_offset_bps or r.research_min_score is not None)
        add('mode_parameters','K线执行参数',valid,'快速 K 线仅市价单；事件故障、撤单及研究事件参数请在事件回放或 Paper 中使用。')
        try:
            _, frame = select_frame(config.run)
            data = frame.attrs['dataset']
            snapshot = {'id':data['id'],'sha256':data['sha256'],'kind':data['source_kind']}
            add('product_binding','行情产品绑定',data.get('product','spot')==r.product,'现货与永续必须使用各自冻结行情，禁止混用。')
            if r.product=='perpetual':
                from .funding_data import select_funding_events
                funding_events, funding = select_funding_events(r,data)
                snapshot['funding']={'id':funding['id'],'sha256':funding['sha256']}
                add('funding_coverage','Funding 完整结算覆盖',True,f"{len(funding_events)} 个实际时间结算事件；来源 {funding['id'][:12]}")
                add('funding_basis','标记价格与结算口径',True,funding['mark_price_basis'],True)
            else:
                add('funding_binding','现货不绑定 Funding',not r.funding_dataset_id,'现货不允许套用永续资金费率。')
            add('dataset','固定 K 线数据与预热',True,f"{len(frame)} 根收益区间；数据 {data['id'][:12]}")
        except Exception as exc:
            add('dataset','固定 K 线数据与预热',False,str(exc))
    elif config.mode in {'event_replay','paper'}:
        add('funding_binding','事件内嵌成本',not config.run.funding_dataset_id,'事件回放/Paper 只用冻结事件内的成本，不接受额外 BAR Funding 版本。')
        add('mode_parameters','盘口执行参数',config.run.slippage_bps == 0,'盘口回放使用原生多档深度冲击，不叠加 BAR 固定 bps 滑点；该字段必须为 0。')
        try:
            from .event_data import load_event_dataset
            _, data = load_event_dataset(config.event_dataset_id)
            add('product_binding','产品与成本模型绑定',config.run.product==data['product'],'配置产品必须与冻结事件源一致；Funding/Gas不得套用到不适用产品。')
            snapshot = {'id':data['id'],'sha256':data['sha256'],'kind':data['source_kind']}
            add('event_dataset','固定事件数据',True,f"{data['events_count']} 个事件；按源版本完整时间范围回放，不使用 K 线表单日期裁剪。")
            if data.get('is_fixture'):
                add('fixture','合成夹具披露',True,'这是模拟盘口/链上/社交/预测事件，用于机制验收，不代表真实历史或策略业绩。',True)
            for i, note in enumerate(data.get('limitations', [])):
                add(f'event_limit_{i}','事件模型边界',True,str(note),True)
        except Exception as exc:
            add('event_dataset','固定事件数据',False,str(exc))
    else:
        try:
            from .venue_profiles import preflight_profile
            r=config.run
            valid=r.product=='spot' and not (r.order_type!='MARKET' or r.post_only or r.limit_offset_bps or r.research_min_score is not None or r.reject_order_every or r.reject_cancel_every or r.cancel_after_events or r.order_latency_ms or r.cancel_latency_ms or r.slippage_bps or r.initial_btc or r.funding_dataset_id or r.initial_position_mode!='none')
            add('mode_parameters','场所执行参数',valid,'真实/测试场所只接受已实现的市价策略；禁止模拟初仓、延迟、故障及模拟滑点参数，实际余额与成本以场所为准。')
            p = profile_by_id(config.venue_profile_id)
            native = preflight_profile(config.venue_profile_id,config.mode)
            add('adapter_dependency','原生适配器配置与依赖',native.get('ready') is True,
                '; '.join(str(x) for x in native.get('errors', [])) or str(native.get('detail') or '配置构建仅代表本地类型有效，不代表交易所已联通。'))
            auth = authorizations().get(config.venue_profile_id,{})
            add('local_authorization','本机账户与资金授权',auth.get('enabled') is True and config.mode in auth.get('authorized_modes',[]),
                '须由用户在服务器配置文件显式启用此 profile 和模式；不从网页或聊天接收密钥。')
            account_ref = auth.get('account_ref')
            add('account_binding','独立账户绑定',isinstance(account_ref,str) and bool(account_ref.strip()),
                '授权文件必须绑定 account_ref；同一账户在不同 profile 下也不能并发，名称仍须由用户核对真实账户身份。')
            add('dedicated_account','专用账户确认',auth.get('dedicated_account_confirmed') is True,
                '须确认独立测试/交易账户；不将其他策略或人工交易混入本环境账本。')
            instruments = auth.get('instrument_ids',[])
            add('instrument_approval','具体标的批准',isinstance(instruments,list) and instruments == ['BTCUSDT.BINANCE'] and all(i in auth.get('approved_instruments',[]) for i in instruments),
                '本版统一策略仅 BTCUSDT.BINANCE；该精确标的须列入本机 approved_instruments。')
            names = required_credentials(p)
            add('credential_presence','独立凭证变量',bool(names) and all(os.environ.get(n) for n in names.values()),
                '只检查本机环境变量是否存在，不返回内容。未配置账号不能真实启动。')
            # The shared implemented strategy currently has cash spot accounting semantics.
            product = str(p.get('product') or p.get('account_product_scope') or '').lower()
            add('strategy_product','统一策略与产品资金模型',p.get('venue') in {'BINANCE','binance'} and 'spot' in product,
                '当前用户运行入口已实现 Binance spot SMA 现金账户模型；其他产品不能因工厂存在就冒可交易。')
            limits = auth.get('limits',{})
            required = ['max_order_notional','max_position_notional','max_drawdown_limit_pct','daily_loss_limit']
            valid = all(positive_number(limits.get(k)) for k in required)
            valid = valid and all(getattr(config.run,k) <= limits[k] for k in required)
            if config.mode == 'small_live':
                valid = valid and positive_number(limits.get('capital_cap')) and 0 < config.run.capital <= limits['capital_cap']
            add('real_limits','独立资金与风险上限',valid,'运行请求不得超过该账户配置的上限；小资金模式另外要求 capital_cap。')
            add('external_verification','外部接入验收',True,'本机尚未登记场所端到端验收；配置预检不代表账户连通、下单或成交验证，必须另行核对。',True)
        except Exception as exc:
            add('venue_profile','场所配置',False,str(exc))
    if config.mode in SIM_MODES:
        add('credential_isolation','模拟执行隔离',True,'worker 只继承操作系统白名单环境变量；不导入 live adapter，不带真实发单凭证。')
    add('prior_validation','先行验证不是强制门槛',True,
        '用户选择跳过先行回测/Paper/Testnet，将保留选择，不豁免账户、标的和风险授权。' if config.skip_validation else '尚未先行验证只作提示，不因缺少回测/Paper/Testnet记录阻止已获授权的运行。',True)
    return {'ready':not any(c['status']=='blocked' for c in checks),'checks':checks,
            'warnings':[c['detail'] for c in checks if c['status']=='warning'], 'dataset_snapshot':snapshot,
            'mode':config.mode, 'checked_at':now(), 'real_authorized':config.mode not in SIM_MODES and not any(c['status']=='blocked' for c in checks)}

class EnvironmentManager:
    def __init__(self,directory:Path=ENV_DIR):
        self.directory=directory;directory.mkdir(parents=True,exist_ok=True)
        self.lock=threading.RLock();self.stopping=threading.Event();self.workers={};self.processes={}
        for path in directory.glob('*/record.json'):
            record=read(path)
            if record['status'] in {'prechecking','running','stopping'}:
                record.update(status='interrupted',finished_at=now(),error='服务重启；不自动恢复账户或重发订单。请核对后重新启动。')
                atomic_json(path,record)

    def path(self,identifier):
        if str(UUID(identifier))!=identifier:raise ValueError('环境 ID 无效')
        path=self.directory/identifier/'record.json'
        if not path.is_file():raise ValueError('环境不存在')
        return path

    def get(self,identifier):
        with self.lock:
            record=read(self.path(identifier))
            if record['status'] in {'running','stopping'} and record.get('attempt_id'):
                p=self.directory/identifier/'attempts'/record['attempt_id']/'progress.json'
                try:
                    progress=read(p)
                    record['progress']={k:v for k,v in progress.items() if k!='result'}
                    if progress.get('result'):record['result']=progress['result']
                except (OSError,ValueError):pass
            return record

    def list(self):
        with self.lock:
            result=[]
            for path in self.directory.glob('*/record.json'):
                record=self.get(path.parent.name)
                value=record.get('result')
                record['result']=None if not value else {'summary':value.get('summary'),'provenance':value.get('provenance'),'execution_status':value.get('execution_status')}
                result.append(record)
            return sorted(result,key=lambda r:r['created_at'],reverse=True)

    def update(self,identifier,**changes):
        with self.lock:
            path=self.path(identifier);record=read(path);record.update(changes);atomic_json(path,record);return record

    def create(self,config):
        identifier=str(uuid4())
        record={'id':identifier,'name':config.name,'mode':config.mode,'status':'draft','config':config.model_dump(mode='json'),
                'created_at':now(),'started_at':None,'finished_at':None,'attempts':[],'attempt_id':None,'result':None,
                'error':None,'progress':None,'preflight':None}
        with self.lock:atomic_json(self.directory/identifier/'record.json',record)
        return record

    def start(self,identifier,confirmation=None):
        with self.lock:
            if self.stopping.is_set():raise ValueError('服务正在退出')
            record=self.get(identifier)
            if identifier in self.workers and self.workers[identifier].is_alive():raise ValueError('此环境已有运行任务')
            if sum(t.is_alive() for t in self.workers.values())>=3:raise ValueError('最多同时运行3个独立环境')
            config=EnvironmentConfig.model_validate(record['config']);inspection=preflight(config)
            if not inspection['ready']:
                return self.update(identifier,status='blocked',error='预检未通过，未启动执行器。',preflight=inspection)
            if config.mode in {'small_live','live'} and confirmation!='启动真实交易:'+identifier:
                raise ValueError('真实交易必须由用户在本机明确二次确认指定环境，不能自动确认。')
            if config.mode not in SIM_MODES:
                auth = authorizations()
                account_ref = auth[config.venue_profile_id]['account_ref']
                for active_id,t in self.workers.items():
                    active = self.get(active_id)
                    active_ref = active.get('account_ref')
                    if t.is_alive() and active_ref == account_ref:
                        raise ValueError('该实际账户已有运行实例；当前不支持同账户跨 profile 并行混跑')
            attempt=str(uuid4());base=self.directory/identifier/'attempts'/attempt;base.mkdir(parents=True)
            attempts=record['attempts']+[{'id':attempt,'created_at':now()}]
            updated=self.update(identifier,status='running',started_at=now(),finished_at=None,attempt_id=attempt,attempts=attempts,
                                error=None,result=None,progress=None,preflight=inspection,
                                account_ref=account_ref if config.mode not in SIM_MODES else None)
            thread=threading.Thread(target=self.work,args=(identifier,attempt,config,inspection),daemon=True,name='environment-'+identifier[:8])
            self.workers[identifier]=thread;thread.start();return updated

    def stop(self,identifier):
        with self.lock:
            record=self.get(identifier)
            if record['status'] not in {'running','stopping'}:return record
            base=self.directory/identifier/'attempts'/record['attempt_id']
            atomic_json(base/'stop.json',{'requested_at':now(),'reason':'user_requested_stop','environment_id':identifier})
            return self.update(identifier,status='stopping')

    def work(self,identifier,attempt,config,inspection):
        base=self.directory/identifier/'attempts'/attempt;process=None
        try:
            envelope={'environment_id':identifier,'config':config.model_dump(mode='json'),'dataset_snapshot':inspection['dataset_snapshot'],
                      'progress_path':str(base/'progress.json'),'stop_path':str(base/'stop.json')}
            if config.mode not in SIM_MODES:
                authorization=authorizations().get(config.venue_profile_id,{})
                if authorization.get('account_ref') != self.get(identifier).get('account_ref'):
                    raise ValueError('启动期间账户绑定发生变更；拒绝连接')
                envelope['authorization_snapshot']=authorization
                envelope['account_ref']=authorization.get('account_ref')
            atomic_json(base/'request.json',envelope)
            env={k:v for k,v in os.environ.items() if k.upper() in SAFE_ENV}
            env.update(PYTHONUTF8='1',PYTHONIOENCODING='utf-8',PYTHONDONTWRITEBYTECODE='1',PYTHONNOUSERSITE='1')
            module='apps.api.environment_worker' if config.mode in SIM_MODES else 'apps.api.venue_worker'
            if config.mode not in SIM_MODES:
                # Only this chosen profile's named credentials; never pass the parent environment wholesale.
                for name in profile_by_id(config.venue_profile_id)['credential_env_names'].values():
                    if name in os.environ:env[name]=os.environ[name]
                env['QUANT1_USER_CONFIRMED_ENVIRONMENT']=identifier
            command=[sys.executable,'-B','-m',module,'--request',str(base/'request.json'),'--output',str(base/'result.json')]
            with (base/'worker.log').open('wb') as log:
                process=subprocess.Popen(command,cwd=ROOT,env=env,stdin=subprocess.DEVNULL,stdout=log,stderr=subprocess.STDOUT,
                                         creationflags=subprocess.CREATE_NO_WINDOW if os.name=='nt' else 0)
                with self.lock:self.processes[identifier]=process
                deadline=time.monotonic()+max(300,config.playback_delay_ms*20000/1000+120) if config.mode in SIM_MODES else None
                stop_seen=None
                while process.poll() is None:
                    if (base/'stop.json').exists():
                        stop_seen=stop_seen or time.monotonic()
                        if time.monotonic()-stop_seen>25:
                            process.terminate();process.wait(timeout=10)
                            raise RuntimeError('执行器未在停止窗口内退出；已终止本环境进程，状态未完成，账户须核对。')
                    if deadline is not None and time.monotonic()>deadline:
                        process.terminate();process.wait(timeout=10);raise RuntimeError('模拟环境超时；未伪造成功结果')
                    time.sleep(.15)
            if process.returncode!=0:raise RuntimeError('原生环境进程失败，详见该次运行 worker.log；没有发布成功结果。')
            result=read(base/'result.json')
            if config.mode in SIM_MODES:
                if result.get('provenance',{}).get('account_reconciled') is not True:raise RuntimeError('原生结果没有通过账户核对')
                expected=inspection['dataset_snapshot']
                if result['provenance'].get('data_sha256')!=expected['sha256']:raise RuntimeError('实际执行数据与预检冻结指纹不一致')
                if expected.get('funding') and (result['provenance'].get('funding_dataset_id')!=expected['funding']['id'] or result['provenance'].get('funding_data_sha256')!=expected['funding']['sha256']):
                    raise RuntimeError('实际 Funding 版本与预检冻结指纹不一致')
            status=result.get('execution_status','completed')
            if status not in {'completed','stopped'}:raise RuntimeError('无效执行终态')
            self.update(identifier,status=status,finished_at=now(),result=result,error=None,
                        progress={'status':status,'partial':status=='stopped'})
        except Exception as exc:
            self.update(identifier,status='interrupted' if self.stopping.is_set() else 'failed',finished_at=now(),error=str(exc)[:500])
        finally:
            with self.lock:self.processes.pop(identifier,None)

    def close(self):
        self.stopping.set()
        for identifier,thread in list(self.workers.items()):
            if thread.is_alive():self.stop(identifier)
        end=time.monotonic()+30
        for thread in list(self.workers.values()):thread.join(timeout=max(0,end-time.monotonic()))
        for process in list(self.processes.values()):
            if process.poll() is None:process.terminate()

    def compare(self,ids):
        if len(set(ids))!=len(ids):raise ValueError('请选择不同的环境')
        rows=[self.get(i) for i in ids];issues=[]
        if any(not r.get('result') or r['status']!='completed' for r in rows):issues.append('含未完成或部分结果，不能作为同口径完整业绩比较。')
        sampling={signal_sampling(r) for r in rows}
        if 'unknown' in sampling or len(sampling)!=1:
            issues.append('SMA 采样粒度不同或未确认：1h K线的周期数表示小时收盘价根数，逐笔源表示成交笔数；相同20/60参数不代表同一时间周期策略，不能直接横比收益。')
        provenances=[(r.get('result') or {}).get('provenance',{}) for r in rows]
        for field in ['data_sha256','engine_version','adapter_sha256','execution_model']:
            values=[p.get(field) for p in provenances]
            if not all(v is not None for v in values) or len(set(map(str,values)))!=1:issues.append(field+' 不一致或缺失。')
        for field in ['fast_period','slow_period','capital','initial_btc','initial_position_mode','funding_dataset_id','start','end','product','sim_leverage','funding_mode','gas_mode','fee_bps','slippage_bps','seed','allocation_pct',
                      'max_order_notional','max_position_notional','max_drawdown_limit_pct','daily_loss_limit',
                      'order_latency_ms','cancel_latency_ms','reject_order_every','reject_cancel_every',
                      'cancel_after_events','order_type','limit_offset_bps','post_only','research_min_score']:
            if len(set(str(r['config']['run'].get(field)) for r in rows))!=1:issues.append(field+' 条件不同。')
        if len(set(r['mode'] for r in rows))!=1:issues.append('不同运行环境的行情、延迟、流动性和成交机制不等价，不能直接归因为策略差异。')
        return {'comparable':not issues,'issues':issues,'environments':rows}

def signal_sampling(record):
    """Infer only from frozen run/source metadata, never from today's registry."""
    if record.get('mode') in {'fast_backtest', 'testnet', 'small_live', 'live'}:
        return 'bar_1h'
    kinds = ((record.get('result') or {}).get('provenance', {}).get('event_source') or {}).get('kinds', [])
    if 'bar' in kinds:
        return 'bar_1h'
    if 'trade' in kinds:
        return 'trade_tick'
    return 'unknown'


def export_zip(record):
    output=io.BytesIO()
    with zipfile.ZipFile(output,'w',compression=zipfile.ZIP_DEFLATED) as archive:
        archive.writestr('environment.json',json.dumps(record,ensure_ascii=False,indent=2))
        result=record.get('result') or {}
        for key in ['series','orders','fills','positions','signals','risk_decisions','events','order_events','research_events','cost_events','costs','native_account_report']:
            rows=result.get(key,[])
            if not rows or not isinstance(rows,list) or not isinstance(rows[0],dict):continue
            columns=list(dict.fromkeys(k for row in rows for k in row))
            text=io.StringIO(newline='');writer=csv.DictWriter(text,fieldnames=columns);writer.writeheader()
            for row in rows:
                cells = {k:json.dumps(v,ensure_ascii=False) if isinstance(v,(dict,list)) else v for k,v in row.items()}
                # Text cells cannot become spreadsheet formulas when opened in Excel.
                writer.writerow({k:("'"+v if isinstance(v,str) and v.startswith(('=','+','-','@','\t','\r')) else v) for k,v in cells.items()})
            archive.writestr(key+'.csv','\ufeff'+text.getvalue())
    return output.getvalue()
