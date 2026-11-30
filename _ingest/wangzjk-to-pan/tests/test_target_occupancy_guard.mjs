// Synthetic business observations only; never a production UI completeness claim.
import test from 'node:test';
import assert from 'node:assert/strict';
import {createTargetOccupancyGuard} from '../target-occupancy-guard.mjs';
const guard=createTargetOccupancyGuard(),dest='/apps/教育分析学习/wangzjk.com/01_SYNTHETIC';
const roots=[{name:'ai广告挂机'}],now=Date.now();
const row=(name='unrelated',target_id='SYNTHETIC-TARGET')=>({name,target_id,is_dir:true,size:0});
const fixture=(changes={})=>({schema:'wangzjk-target-occupancy.v1',complete:true,includes_files:true,
  evidence_class:'normal_ui_dom',page_url:'https://pan.baidu.com/disk/main',
  account_ref:'pan-current-authorized-account',destination:dest,observed_at:new Date(now).toISOString(),
  total_children:1,children:[row()],...changes});
test('complete synthetic inventory supports a noncolliding root',()=>assert.equal(guard.check(fixture(),dest,roots,now).allow,true));
for(const name of ['AI广告挂机','ａｉ广告挂机','ai广告挂机'])test('collision key rejects '+name,()=>assert.equal(guard.check(fixture({children:[row(name)]}),dest,roots,now).allow,false));
for(const [label,changes]of [['missing complete',{complete:undefined}],['partial',{complete:false}],['folders only',{includes_files:false}],['missing children',{children:undefined}],['count mismatch',{total_children:2}],['wrong destination',{destination:dest+'other'}],['wrong account',{account_ref:'other'}],['wrong page',{page_url:'https://pan.baidu.com/s/1SYNTHETIC'}],['stale',{observed_at:new Date(now-30001).toISOString()}],['future',{observed_at:new Date(now+1).toISOString()}],['duplicate target IDs',{total_children:2,children:[row('one'),row('two')]}],['missing identity',{children:[row('name','')]}]])test('rejects '+label,()=>assert.equal(guard.check(fixture(changes),dest,roots,now).allow,false));
test('ordinary files reserve the same root name',()=>assert.equal(guard.check(fixture({children:[{...row('AI广告挂机'),is_dir:false,size:8}]}),dest,roots,now).allow,false));
test('one selection cannot contain case variants',()=>assert.equal(guard.check(fixture(),dest,[{name:'AI'},{name:'ai'}],now).allow,false));
test('unimplemented Unicode case mappings fail closed',()=>assert.equal(guard.check(fixture({children:[row('Straße')]}),dest,roots,now).allow,false));
test('comparison never mutates source or observed names',()=>{const i=fixture({children:[row('ＡＩ广告挂机')]});guard.check(i,dest,roots,now);assert.equal(i.children[0].name,'ＡＩ广告挂机');assert.equal(roots[0].name,'ai广告挂机');});
test('explicit complete empty inventory is distinct from missing data',()=>{assert.equal(guard.check(fixture({total_children:0,children:[]}),dest,roots,now).allow,true);assert.equal(guard.check(undefined,dest,roots,now).allow,false);});
