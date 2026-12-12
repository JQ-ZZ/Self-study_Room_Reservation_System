"""助手工具白名单。参数仅描述公开 HTTP 契约，不复制模块业务逻辑。"""
from dataclasses import dataclass
from datetime import datetime
import re

from fastapi import HTTPException
from pydantic import ConfigDict, Field, ValidationError, create_model

from shared.security import PERMISSIONS


@dataclass(frozen=True)
class Action:
    name: str
    title: str
    module: str
    method: str
    path: str
    permission: str
    fields: dict
    link: str

    @property
    def model(self):
        return create_model(self.name, __config__=ConfigDict(extra='forbid', strict=True), **self.fields)

    def validate(self, args):
        try:
            values = self.model.model_validate(args).model_dump(exclude_none=True)
        except ValidationError as exc:
            raise HTTPException(422, '操作参数不完整或格式不正确：' + ', '.join(
                '.'.join(map(str, e['loc'])) for e in exc.errors())) from exc
        for key in ('start', 'end', 'start_time', 'end_time'):
            if key in values:
                try:
                    if datetime.fromisoformat(values[key]).tzinfo is None:
                        raise ValueError('missing timezone')
                except ValueError as exc:
                    raise HTTPException(422, '请明确日期、时间和时区后再生成确认操作') from exc
        return values


def string(description, maximum=2000, minimum=1):
    return (str, Field(description=description, min_length=minimum, max_length=maximum))


def integer(description):
    return (int, Field(description=description, gt=0))


ID = string('记录的完整 ID，必须来自查询结果，不能猜测', 80)
TIME = string('明确的 ISO 8601 日期时间，必须包含时区，例如 2030-01-02T14:00:00+08:00', 40)
ROOM = {'name': string('教室名称', 60), 'area': string('区域', 30),
        'opens': (int, Field(ge=0, le=23)), 'closes': (int, Field(ge=1, le=24)),
        'active': (bool, ...)}
SEAT = {'room_id': integer('教室 ID'), 'label': string('座位编号', 12),
        'outlet': (bool, ...), 'active': (bool, ...)}
ACTIONS = {}


def add(name, title, module, method, path, permission, fields=None):
    ACTIONS[name] = Action(name, title, module, method, path, permission, fields or {},
                           {'m1': '/m1/', 'm2': '/m2/demo/', 'm3': '/'}[module])


add('rooms', '查询教室及开放时间', 'm3', 'GET', '/api/m3/rooms', '')
add('seats', '查询时段内座位（返回 available 表示是否可用）', 'm1', 'GET', '/api/seats', 'm1:book',
    {'start': TIME, 'end': TIME, 'room_id': (int, 0), 'outlet': (bool, False), 'area': (str, '')})
add('reservations', '查询我的座位预约', 'm1', 'GET', '/api/reservations', 'm1:book')
add('book_seat', '预约座位', 'm1', 'POST', '/api/reservations', 'm1:book',
    {'seat_id': integer('查询到的座位 ID'), 'start': TIME, 'end': TIME})
add('cancel_seat', '取消我的座位预约', 'm1', 'POST', '/api/reservations/{id}/cancel', 'm1:book', {'id': integer('预约 ID')})
add('checkin', '使用用户提供的现场签到码签到', 'm1', 'POST', '/api/reservations/{id}/checkin', 'm1:book',
    {'id': integer('预约 ID'), 'code': string('用户提供的真实现场签到码', 30)})
add('overview', '查询空间使用统计、座位及限制', 'm1', 'GET', '/api/admin/overview', 'm1:manage')
for name, path, fields in [('room', 'rooms', ROOM), ('seat', 'seats', SEAT)]:
    add('create_' + name, '新增' + ('教室' if name == 'room' else '座位'), 'm1', 'POST', '/api/admin/' + path, 'm1:manage', fields)
    add('update_' + name, '更新' + ('教室' if name == 'room' else '座位'), 'm1', 'PUT', '/api/admin/' + path + '/{id}', 'm1:manage', {'id': integer('资源 ID'), **fields})
add('applications', '查询我的教室申请', 'm2', 'GET', '/applications/mine', 'm2:apply')
add('pending_applications', '查询我可审批的教室申请', 'm2', 'GET', '/applications/pending', 'm2:approve')
add('application', '查询教室申请详情', 'm2', 'GET', '/applications/{id}', '', {'id': ID})
add('approvals', '查询申请的审批记录', 'm2', 'GET', '/applications/{id}/approvals', '', {'id': ID})
add('apply_room', '提交教室申请', 'm2', 'POST', '/applications', 'm2:apply',
    {'room_id': string('教室 ID', 32), 'purpose': string('使用用途', 200, 2), 'start_time': TIME, 'end_time': TIME})
for operation, title in [('approve', '通过本级审批'), ('reject', '驳回申请')]:
    add(operation + '_application', title, 'm2', 'POST', '/applications/{id}/' + operation,
        'm2:approve', {'id': ID, 'comment': string('审批意见', 500)})
add('cancel_application', '撤销我的教室申请', 'm2', 'POST', '/applications/{id}/cancel', 'm2:apply',
    {'id': ID, 'reason': string('撤销原因', 200)})
add('tickets', '查询我可查看的报修工单', 'm3', 'GET', '/api/m3/tickets', '',
    {'offset': (int, Field(default=0, ge=0)), 'limit': (int, Field(default=20, ge=1, le=100))})
add('ticket', '查询工单详情与处理轨迹', 'm3', 'GET', '/api/m3/tickets/{id}', '', {'id': ID})
add('report_fault', '提交报修', 'm3', 'POST', '/api/m3/tickets', 'tickets:create',
    {'room_id': integer('教室 ID'), 'description': string('具体故障描述', 2000, 5)})
add('cancel_ticket', '取消本人尚未派单的工单', 'm3', 'POST', '/api/m3/tickets/{id}/cancel', '', {'id': ID})
add('assign_ticket', '派单或转派维修人员', 'm3', 'POST', '/api/m3/tickets/{id}/assign', 'tickets:assign',
    {'id': ID, 'assignee_id': string('查询得到的启用维修人员 ID', 36)})
add('complete_ticket', '提交本人维修任务的完工结果', 'm3', 'POST', '/api/m3/tickets/{id}/complete', 'tickets:repair',
    {'id': ID, 'note': string('维修处理结果', 2000, 2)})
add('accept_ticket', '验收维修结果', 'm3', 'POST', '/api/m3/tickets/{id}/accept', 'tickets:accept',
    {'id': ID, 'approved': (bool, ...), 'note': string('验收说明', 2000, 2)})
add('review_ticket', '评价本人已关闭的工单', 'm3', 'POST', '/api/m3/tickets/{id}/review', '',
    {'id': ID, 'rating': (int, Field(ge=1, le=5)), 'comment': (str, Field(default='', max_length=1000))})
add('retry_ticket', '重试工单的失败同步', 'm3', 'POST', '/api/m3/tickets/{id}/retry', 'tickets:retry', {'id': ID})
add('users', '查询账号和维修人员', 'm3', 'GET', '/api/users', 'users:manage')
add('notifications', '查询我的通知', 'm3', 'GET', '/api/notifications', 'notifications:own')
add('read_notification', '将通知标为已读', 'm3', 'POST', '/api/notifications/{id}/read', 'notifications:own', {'id': integer('通知 ID')})
add('audit', '查询最近的操作审计', 'm3', 'GET', '/api/audit', 'audit:read')


def allowed(action, user):
    return not action.permission or action.permission in PERMISSIONS[user.role]


def resolve(name, args, user):
    action = ACTIONS.get(name)
    if not action or not allowed(action, user):
        raise HTTPException(403, '当前账号无权调用该工具')
    values = action.validate(args)
    if 'id' in values and not re.fullmatch(r'[a-zA-Z0-9_-]+', str(values['id'])):
        raise HTTPException(422, '记录 ID 格式不正确')
    return action, values
