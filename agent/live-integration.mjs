// 显式启用的真实模型联调；只能由隔离数据库集成脚本提供业务地址及测试会话。
import assert from 'node:assert/strict';
import { chat } from './runtime.mjs';

const baseUrl = process.env.QIXUE_API_URL;
assert(['localhost', '127.0.0.1'].includes(new URL(baseUrl).hostname));
const options = { baseUrl, token: process.env.QIXUE_SESSION_TOKEN,
  apiKey: process.env.DEEPSEEK_API_KEY, model: process.env.DEEPSEEK_MODEL || 'deepseek-flash' };
options.modelFetch = async (url, init) => {
  try {
    const response = await fetch(url, init);
    console.log(`模型 HTTP 状态：${response.status}`);
    if (!response.ok) {
      const error = await response.clone().json();
      console.log(JSON.stringify({ code: error.error?.code }));
    }
    return response;
  } catch (error) {
    console.log(`模型连接失败：${error.cause?.code || error.name}`);
    throw error;
  }
};
assert(options.apiKey);
async function api(path, body) {
  const response = await fetch(baseUrl + path, {
    method: body === undefined ? 'GET' : 'POST',
    headers: { Authorization: `Bearer ${options.token}`, 'Content-Type': 'application/json' },
    ...(body === undefined ? {} : { body: JSON.stringify(body) }),
  });
  return { status: response.status, data: await response.json() };
}
const ask = message => chat({ message, now: new Date().toISOString(), history: [] }, options);
const query = await ask('请查询当前系统的教室列表，告诉我真实教室名称。');
assert(query.cards.some(card => card.kind === 'result'), '真实查询没有返回业务卡片');
console.log('通过：真实模型调用教室查询工具');
const ambiguous = await ask('帮我预约一个座位');
assert(!ambiguous.cards.some(card => card.kind === 'confirmation'), '缺少预约信息时不应生成写提案');
assert(ambiguous.text.length > 5);
console.log('通过：缺少预约信息时没有执行写操作');
const before = await api('/api/m3/tickets');
assert.equal(before.status, 200);
const rooms = await api('/api/assistant/tools/call', { action: 'rooms', arguments: {} });
const room = rooms.data.data.find(item => item.active);
assert(room);
const proposed = await ask(`请为教室 ${room.name}（ID ${room.id}）提交报修：真实模型隔离联调，教室灯具损坏。请生成待确认提案。`);
const card = proposed.cards.find(item => item.kind === 'confirmation');
assert(card, '模型没有生成待确认提案');
assert.deepEqual((await api('/api/m3/tickets')).data, before.data, '确认前产生了工单');
const path = `/api/assistant/intents/${card.intent.id}/confirm`;
const confirmed = await api(path, {});
assert.equal(confirmed.data.state, 'succeeded');
const repeated = await api(path, {});
assert(repeated.status === 409 || repeated.data.state === 'succeeded');
const after = await api('/api/m3/tickets');
assert.equal(after.data.total, before.data.total + 1);
const cancelled = await api(`/api/m3/tickets/${confirmed.data.result.id}/cancel`, {});
assert.equal(cancelled.status, 200);
console.log('通过：确认前无写入，确认后仅一条工单，重复确认无重复写入，测试工单已取消');
