export type ExportPackage={filename:string;content_type:'application/zip';encoding:'base64';sha256:string;data:string};

// JSON transport avoids binary-response interception by local download extensions.
// Integrity is verified before any object URL or browser download is created.
export async function verifyExportPackage(value:unknown):Promise<{filename:string;blob:Blob}>{
 if(!value||typeof value!=='object')throw Error('实验包回执不是有效对象，未下载。');
 const item=value as Partial<ExportPackage>;
 if(item.content_type!=='application/zip'||item.encoding!=='base64'||typeof item.filename!=='string'||!item.filename.endsWith('.zip')||/[\\/<>:"|?*\x00-\x1f]/.test(item.filename))throw Error('实验包文件名、类型或编码不符，未下载。');
 if(typeof item.sha256!=='string'||! /^[a-f0-9]{64}$/i.test(item.sha256)||typeof item.data!=='string'||!item.data.length)throw Error('实验包内容或 SHA-256 缺失，未下载。');
 const firstPadding=item.data.indexOf('='),padding=firstPadding<0?0:item.data.length-firstPadding;
 // Avoid repeated-group regexes: large exports can exceed the JS regex stack.
 if(item.data.length%4!==0||/[^A-Za-z0-9+/=]/.test(item.data)||padding>2||(padding>0&&item.data.slice(firstPadding)!=='='.repeat(padding)))throw Error('实验包 Base64 编码无效，未下载。');
 let binary:string;try{binary=atob(item.data);}catch{throw Error('实验包 Base64 解码失败，未下载。');}
 const bytes=new Uint8Array(binary.length);for(let i=0;i<binary.length;i++)bytes[i]=binary.charCodeAt(i);
 if(bytes.length<4||bytes[0]!==0x50||bytes[1]!==0x4b)throw Error('实验包不是可识别的 ZIP 内容，未下载。');
 if(!globalThis.crypto?.subtle)throw Error('浏览器 SHA-256 校验不可用，未跳过校验或下载。');
 const hash=Array.from(new Uint8Array(await crypto.subtle.digest('SHA-256',bytes)),byte=>byte.toString(16).padStart(2,'0')).join('');
 if(hash!==item.sha256.toLowerCase())throw Error('实验包 SHA-256 校验不符，内容可能不完整，未下载。');
 return {filename:item.filename,blob:new Blob([bytes],{type:'application/zip'})};
}
