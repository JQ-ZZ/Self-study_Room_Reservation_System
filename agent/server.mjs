import { createServer } from 'node:http';
import { chat } from './runtime.mjs';

let active = 0;
const maximum = Number(process.env.ASSISTANT_MAX_CONCURRENCY || 4);
const respond = (res, status, value) => {
  res.writeHead(status, { 'Content-Type': 'application/json; charset=utf-8', 'Cache-Control': 'no-store' });
  res.end(JSON.stringify(value));
};
const server = createServer(async (req, res) => {
  if (req.method === 'GET' && req.url === '/health') {
    return respond(res, 200, { status: 'ok', module: 'assistant', git_sha: process.env.GIT_SHA || 'dev',
      provider_configured: Boolean(process.env.DEEPSEEK_API_KEY), runtime: 'official-dsh-0.0.1-rc.5' });
  }
  if (req.method !== 'POST' || req.url !== '/chat') return respond(res, 404, { detail: '不存在' });
  const credential = req.headers.authorization?.match(/^Bearer (\S+)$/i)?.[1];
  if (!credential) return respond(res, 401, { detail: '需要登录' });
  if (!process.env.DEEPSEEK_API_KEY) return respond(res, 503, { detail: '尚未配置模型密钥' });
  if (active >= maximum) return respond(res, 429, { detail: '助手繁忙，请稍后再试' });
  active++;
  try {
    const chunks = [];
    let size = 0;
    for await (const chunk of req) {
      size += chunk.length;
      if (size > 524288) return respond(res, 413, { detail: '消息过长' });
      chunks.push(chunk);
    }
    const input = JSON.parse(Buffer.concat(chunks).toString('utf8'));
    if (typeof input.message !== 'string' || input.message.length > 4000 || !Array.isArray(input.history)) {
      return respond(res, 422, { detail: '消息格式不正确' });
    }
    const result = await chat(input, { baseUrl: process.env.QIXUE_API_URL || 'http://m3:8001',
      token: credential, apiKey: process.env.DEEPSEEK_API_KEY,
      model: process.env.DEEPSEEK_MODEL || 'deepseek-flash' });
    respond(res, 200, result);
  } catch {
    respond(res, 503, { detail: '助手会话或业务服务暂不可用' });
  } finally {
    active--;
  }
});
server.requestTimeout = 160000;
server.listen(Number(process.env.PORT || 8090), process.env.HOST || '127.0.0.1');
