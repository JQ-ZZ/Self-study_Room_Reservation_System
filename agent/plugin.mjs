import { validateJsonSchemaValue } from '@deepseek-ai/dsh-tools';

export const name = 'qixue-business';
export const inject = ['tools'];

/** 官方 DSH 插件：只注册业务白名单，写工具仅生成提案，不包含确认工具。 */
export async function apply(ctx, config = {}) {
  const base = config.baseUrl ?? process.env.QIXUE_API_URL;
  const credential = config.token ?? process.env.QIXUE_SESSION_TOKEN;
  if (!base || !credential) throw new Error('请配置业务服务地址和当前用户会话，不能使用管理员共享凭据');
  const baseUrl = new URL(base);
  if (!['http:', 'https:'].includes(baseUrl.protocol) || baseUrl.username || baseUrl.password) {
    throw new Error('业务服务地址无效');
  }
  const request = config.fetch ?? fetch;
  const headers = { Authorization: `Bearer ${credential}`, 'Content-Type': 'application/json' };
  const response = await request(new URL('/api/assistant/tools', baseUrl), {
    headers, redirect: 'error', signal: AbortSignal.timeout(15000),
  });
  if (!response.ok) throw new Error('业务会话无效或工具目录不可用');
  const catalog = await response.json();
  const allowedNames = new Set(catalog.map(item => item.name));
  // 独立官方 DSH 同样收窄为业务助手，防止模型借终端或网页工具绕过人工确认。
  ctx.tools.guard(exec => allowedNames.has(exec.name) ? undefined : '栖学业务会话只允许业务白名单工具');
  for (const item of catalog) {
    ctx.tools.register({
      name: item.name,
      description: `${item.description}${item.write ? '。此工具仅生成待确认操作，不代表执行成功；请让用户点击网页确认卡。' : ''}`,
      parameters: item.parameters,
      output: { schema: { type: 'string' }, render: (_args, value) => [{ type: 'text', text: value }] },
      async execute(args, exec) {
        const errors = validateJsonSchemaValue(item.parameters, args);
        if (errors.length) throw new Error('参数不符合业务接口：' + errors.join('; '));
        const result = await request(new URL('/api/assistant/tools/call', baseUrl), {
          method: 'POST', headers, redirect: 'error',
          signal: AbortSignal.any([exec.signal, AbortSignal.timeout(25000)]),
          body: JSON.stringify({ action: item.name, arguments: args, conversation_id: config.conversationId ?? null }),
        });
        if (!result.ok) {
          const data = await result.json().catch(() => ({}));
          throw new Error(typeof data.detail === 'string' ? data.detail : `业务接口拒绝操作（${result.status}）`);
        }
        const value = await result.json();
        config.onResult?.(value);
        return JSON.stringify(value);
      },
    });
  }
}
