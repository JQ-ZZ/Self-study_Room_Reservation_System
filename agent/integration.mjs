// CI 集成入口：加载官方插件，经真实 HTTP 查询教室并生成一条待确认报修。
import { createRuntime } from './runtime.mjs';
const ctx = await createRuntime({baseUrl: process.env.QIXUE_API_URL, token: process.env.QIXUE_SESSION_TOKEN});
try {
  const run = (name, args) => ctx.tools.execute({callId: name, name, arguments: args, signal: AbortSignal.timeout(30000)});
  const rooms = await run('rooms', {});
  if (rooms.isError) throw new Error('插件查询真实教室失败');
  const room = JSON.parse(rooms.value).data.find(r => r.active);
  if (!room) throw new Error('没有测试教室');
  const proposal = await run('report_fault', {room_id: room.id, description: 'DSH 插件真实接口联调，尚未派单可取消'});
  if (proposal.isError) throw new Error('插件生成报修提案失败');
  const result = JSON.parse(proposal.value);
  if (result.kind !== 'confirmation') throw new Error('写操作未进入人工确认');
  console.log(JSON.stringify({intent: result.intent.id, room: room.id}));
} finally { await ctx.fiber.dispose(); }
