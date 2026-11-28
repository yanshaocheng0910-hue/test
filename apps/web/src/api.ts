// Adapted from D:/quant/apps/workbench/src/composables/workbench.ts:
// frozen request bodies, same-origin fetch, explicit HTTP/JSON errors; GPL-3.0.
export async function api<T>(path:string,body?:unknown):Promise<T>{
 let response:Response;try{response=await fetch(`/api${path}`,{method:body===undefined?'GET':'POST',credentials:'same-origin',headers:body===undefined?{}:{'Content-Type':'application/json'},body:body===undefined?undefined:JSON.stringify(body),signal:AbortSignal.timeout(body===undefined?15000:30000)});}catch(error){throw Error(error instanceof DOMException&&error.name==='TimeoutError'?'连接本机服务超时，请确认服务状态后重试。':'无法连接本机服务，请检查服务是否仍在运行。');}
 const text=await response.text();let value:unknown;
 try{value=JSON.parse(text);}catch{throw Error('本机服务返回非 JSON 内容；请检查服务是否已启动。');}
 if(!response.ok){const err=value as {detail?:unknown;error?:unknown;message?:string};throw Error(typeof err.detail==='string'?err.detail:err.message|| (typeof err.error==='string'?err.error:JSON.stringify(err.detail||err.error||`请求失败 ${response.status}`)));}
 return value as T;
}
