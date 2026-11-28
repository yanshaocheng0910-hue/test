"""Credential-free native simulation worker, one native engine per process."""
import argparse
import json
from pathlib import Path
from .common import atomic_json
from .environments import EnvironmentConfig, SIM_MODES, preflight

def execute(envelope):
    config=EnvironmentConfig.model_validate(envelope['config'])
    if config.mode not in SIM_MODES:raise ValueError('模拟执行器拒绝真实/测试场所模式')
    inspection=preflight(config)
    if not inspection['ready'] or inspection['dataset_snapshot']!=envelope['dataset_snapshot']:
        raise ValueError('执行前数据/配置再次核对未通过')
    from .native_runner import run
    result=run(config.run.model_dump(mode='json'),progress_path=Path(envelope['progress_path']),
               stop_path=Path(envelope['stop_path']),environment_id=envelope['environment_id'],mode=config.mode,
               event_dataset_id=config.event_dataset_id,playback_delay_ms=config.playback_delay_ms)
    result.setdefault('provenance',{}).update(environment_id=envelope['environment_id'],environment_mode=config.mode,
                                             prior_validation_skipped=config.skip_validation)
    return result

if __name__=='__main__':
    parser=argparse.ArgumentParser();parser.add_argument('--request',required=True);parser.add_argument('--output',required=True)
    args=parser.parse_args();envelope=json.loads(Path(args.request).read_text(encoding='utf-8'))
    atomic_json(Path(args.output),execute(envelope))
