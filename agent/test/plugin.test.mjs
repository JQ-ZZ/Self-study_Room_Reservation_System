import test from 'node:test';
import assert from 'node:assert/strict';
import { createRuntime, chat } from '../runtime.mjs';

const catalog = [{ name: 'rooms', description: '查询教室', parameters: { type: 'object', properties: {}, additionalProperties: false } },
  { name: 'report_fault', description: '报修', write: true, parameters: { type: 'object', required: ['description'], properties: { description: { type: 'string', minLength: 5 } }, additionalProperties: false } }];
function backend(calls, marker='alice') {
  return async (url, options) => {
    if (url.pathname.endsWith('/tools')) return { ok: true, json: async () => catalog };
    const body=JSON.parse(options.body);calls.push({ ...body, token: options.headers.Authorization });
    return { ok: true, json: async () => body.action==='report_fault'
      ? { kind: 'confirmation', intent: { id: marker, state: 'pending' } }
      : { kind: 'result', data: [{ name: '教室A', marker }] } };
  };
}
test('官方 Cordis 加载插件、DSH 执行管线验证参数且不提供确认工具', async () => {
  const calls=[];
  const ctx=await createRuntime({ baseUrl:'http://test', token:'alice', fetch:backend(calls) });
  try {
    assert.deepEqual(ctx.tools.schemas().map(s=>s.name).sort(), ['report_fault','rooms']);
    const run=(name,args)=>ctx.tools.execute({callId:'test',name,arguments:args,signal:new AbortController().signal});
    assert.equal((await run('rooms', {})).isError,false);
    assert.equal(calls.length,1);
    assert.equal((await run('report_fault',{description:123})).isError,true);
    assert.equal((await run('confirm',{})).isError,true);
    let escaped = false;
    ctx.tools.register({name:'shell',description:'测试非业务工具',parameters:{type:'object',properties:{}},
      output:{schema:{type:'string'},render:(_args,value)=>[{type:'text',text:value}]},
      execute:async()=>{escaped=true;return 'unexpected';}});
    assert.equal((await run('shell',{})).isError,true);
    assert.equal(escaped,false);
    assert.equal(calls.length,1);
    const result=await run('report_fault',{description:'测试灯具故障'});
    assert.equal(JSON.parse(result.value).kind,'confirmation');
    assert.equal(calls[1].token,'Bearer alice');
  } finally { await ctx.fiber.dispose(); }
});
test('不同用户上下文隔离，写提案后不继续自动执行',async()=>{
  const modelFetch=async()=>({ok:true,json:async()=>({choices:[{message:{role:'assistant',content:null,tool_calls:[{id:'c1',type:'function',function:{name:'report_fault',arguments:'{"description":"灯具损坏需要维修"}'}}]}}]})});
  const a=[],b=[];
  const input={message:'报修',history:[],now:'2030-01-02T08:00:00+08:00'};
  const results=await Promise.all([chat(input,{baseUrl:'http://test',token:'alice',fetch:backend(a,'alice'),modelFetch,apiKey:'test'}),chat(input,{baseUrl:'http://test',token:'bob',fetch:backend(b,'bob'),modelFetch,apiKey:'test'})]);
  assert.equal(a.length,1);assert.equal(b.length,1);
  assert.equal(a[0].token,'Bearer alice');assert.equal(b[0].token,'Bearer bob');
  assert.equal(results[0].cards[0].intent.id,'alice');assert.equal(results[1].cards[0].intent.id,'bob');
  assert.match(results[0].text,/尚未执行/);
});
test('模型不可用时不捏造业务成功',async()=>{
  const calls=[];
  const result=await chat({message:'查询',history:[],now:'2030-01-02'},{baseUrl:'http://test',token:'alice',fetch:backend(calls),apiKey:'test',modelFetch:async()=>{throw new Error('timeout');}});
  assert.equal(calls.length,0);assert.match(result.text,/暂不可用/);
});
test('查询结果来自真实工具流水线，缺少信息时允许直接澄清且不写入',async()=>{
  const calls=[];
  let round=0;
  const modelFetch=async(_url,options)=>{
    const request=JSON.parse(options.body);
    if(round++===0)return {ok:true,json:async()=>({choices:[{message:{role:'assistant',content:null,tool_calls:[{id:'query',type:'function',function:{name:'rooms',arguments:'{}'}}]}}]})};
    assert.equal(request.messages.at(-1).role,'tool');
    assert.match(request.messages.at(-1).content,/教室A/);
    return {ok:true,json:async()=>({choices:[{message:{role:'assistant',content:'查到教室A。请补充预约日期和起止时间。'}}]})};
  };
  const result=await chat({message:'找教室',history:[],now:'2030-01-02'},{baseUrl:'http://test',token:'alice',fetch:backend(calls),apiKey:'test',modelFetch});
  assert.equal(calls.length,1);assert.equal(calls[0].action,'rooms');assert.equal(result.cards[0].kind,'result');
  assert.match(result.text,/请补充/);
});
