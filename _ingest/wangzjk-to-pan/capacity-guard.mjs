/** Strict normal-UI quota facts only. No file, network, credential or browser IO. */
export const MIN_FREE_BYTES=100_000_000_000;
const FIELDS=['schema','evidence_class','account_matches','used_bytes','total_bytes','observed_at','capacity_region_confirmed','source_url'];
const object=v=>v!==null&&typeof v==='object'&&!Array.isArray(v);
const integer=v=>Number.isSafeInteger(v)&&v>=0;
const result=(allow,reason,minimum,remaining=null,at=null)=>({allow,reason,remaining_bytes:remaining,minimum_free_bytes:minimum,observed_at:at});
function option(o,k,fallback){const d=Object.getOwnPropertyDescriptor(o,k);if(!d){if(k in o)throw Error();return fallback}if(!Object.hasOwn(d,'value'))throw Error();return d.value===undefined?fallback:d.value}
function minimum(o){try{const v=object(o)?option(o,'minimumFreeBytes',MIN_FREE_BYTES):null;return integer(v)?v:MIN_FREE_BYTES}catch{return MIN_FREE_BYTES}}
function time(v){
 if(typeof v!=='string')return null;
 const m=/^(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2}):(\d{2})(?:\.(\d{1,3}))?(Z|[+-]\d{2}:\d{2})$/.exec(v);if(!m)return null;
 const [y,mo,d,h,mi,s]=m.slice(1,7).map(Number),leap=y%4===0&&(y%100!==0||y%400===0),days=[31,leap?29:28,31,30,31,30,31,31,30,31,30,31];
 if(mo<1||mo>12||d<1||d>days[mo-1]||h>23||mi>59||s>59||(m[8]!=='Z'&&(Number(m[8].slice(1,3))>23||Number(m[8].slice(4,6))>59)))return null;
 const at=Date.parse(v);return Number.isSafeInteger(at)?at:null;
}
export function evaluateCapacity(observation,options={}){
 let floor=MIN_FREE_BYTES,now;
 try{if(!object(options))return result(false,'CAPACITY_OPTIONS_INVALID',floor);const f=option(options,'minimumFreeBytes',floor);if(!integer(f))return result(false,'CAPACITY_OPTIONS_INVALID',floor);floor=f;const clock=option(options,'now',Date.now);now=typeof clock==='function'?clock():clock;if(!integer(now))return result(false,'CAPACITY_OPTIONS_INVALID',floor)}catch{return result(false,'CAPACITY_OPTIONS_INVALID',floor)}
 try{
  if(!object(observation))return result(false,'CAPACITY_OBSERVATION_UNAVAILABLE',floor);const f=Object.create(null);
  for(const k of FIELDS){const d=Object.getOwnPropertyDescriptor(observation,k);if(!d||!Object.hasOwn(d,'value'))return result(false,'CAPACITY_OBSERVATION_UNAVAILABLE',floor);f[k]=d.value}
  if(f.schema!=='wangzjk-capacity-ui.v1'||f.evidence_class!=='normal_ui_dom')return result(false,'CAPACITY_EVIDENCE_INVALID',floor);
  if(f.account_matches!==true)return result(false,'CAPACITY_ACCOUNT_MISMATCH',floor);
  if(f.capacity_region_confirmed!==true)return result(false,'CAPACITY_REGION_UNCONFIRMED',floor);
  let sourceOK=false;try{if(typeof f.source_url==='string'&&f.source_url.length<=2048&&!/[\u0000-\u0020\u007f]/.test(f.source_url)){const u=new URL(f.source_url);sourceOK=u.origin==='https://pan.baidu.com'&&u.pathname==='/disk/main'&&!u.username&&!u.password}}catch{}
  if(!sourceOK)return result(false,'CAPACITY_SOURCE_INVALID',floor);
  if(!integer(f.used_bytes)||!Number.isSafeInteger(f.total_bytes)||f.total_bytes<=0||f.used_bytes>f.total_bytes)return result(false,'CAPACITY_BYTES_INVALID',floor);
  const at=time(f.observed_at);if(at===null)return result(false,'CAPACITY_TIME_INVALID',floor);
  if(at>now)return result(false,'CAPACITY_OBSERVATION_FUTURE',floor);
  if(now-at>30000)return result(false,'CAPACITY_OBSERVATION_STALE',floor);
  const remaining=f.total_bytes-f.used_bytes;
  return result(remaining>floor,remaining>floor?'CAPACITY_OK':'CAPACITY_AT_OR_BELOW_MINIMUM',floor,remaining,new Date(at).toISOString());
 }catch{return result(false,'CAPACITY_OBSERVATION_UNAVAILABLE',floor)}
}
export async function readCapacityGuard(inspector,context={}){
 if(typeof inspector!=='function')return result(false,'CAPACITY_INSPECTOR_UNAVAILABLE',minimum(context));
 let observation;try{observation=await inspector(context)}catch{return result(false,'CAPACITY_INSPECTION_FAILED',minimum(context))}
 return evaluateCapacity(observation,context);
}
