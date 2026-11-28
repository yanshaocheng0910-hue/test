import type {Dataset,FundingSource,RunConfig} from './types';
export function datasetProduct(data?:Pick<Dataset,'product'>){return data?.product??'spot';}
export function switchFastProduct(config:RunConfig,product:'spot'|'perpetual'){
 config.product=product;config.funding_dataset_id=null;config.funding_mode=product==='perpetual'?'event_rate':'not_applicable';config.gas_mode='not_applicable';config.sim_leverage=1;config.initial_btc=0;config.initial_position_mode='none';
}
export function fundingMatches(source:FundingSource,data?:Dataset){return !!data&&source.product==='perpetual'&&datasetProduct(data)==='perpetual'&&source.market_dataset_id===data.id&&source.market_sha256===data.sha256&&source.validation_status==='valid';}
export function fastProductIssue(config:RunConfig,data?:Dataset,sources?:FundingSource[]){
 if(!data||datasetProduct(data)!==(config.product??'spot'))return '所选行情版本与产品不匹配；现货数据不可冒永续行情。';
 if(config.product==='perpetual'&&!config.funding_dataset_id)return '永续快速回测必须明确选择与行情绑定的 Funding 固定版本。';
 if(config.product==='perpetual'&&sources&&!sources.some(source=>source.id===config.funding_dataset_id&&fundingMatches(source,data)))return 'Funding 版本不存在、校验无效，或与所选行情 ID / SHA-256 不匹配。';
 return '';
}
