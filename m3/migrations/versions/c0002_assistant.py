"""持久化助手会话与一次性操作确认。"""
from alembic import op
import sqlalchemy as sa

revision = 'c0002'
down_revision = 'c0001'
branch_labels = None
depends_on = None


def upgrade():
    op.create_table('c_assistant_conversations',
        sa.Column('id', sa.String(36), primary_key=True),
        sa.Column('user_id', sa.String(36), sa.ForeignKey('c_users.id'), nullable=False),
        sa.Column('title', sa.String(80), nullable=False),
        sa.Column('created', sa.DateTime(), nullable=False),
        sa.Column('lease_until', sa.DateTime()), sa.Column('lease_token', sa.String(36)))
    op.create_index('ix_c_assistant_conversations_user_id', 'c_assistant_conversations', ['user_id'])
    op.create_table('c_assistant_messages',
        sa.Column('id', sa.Integer(), primary_key=True),
        sa.Column('conversation_id', sa.String(36), sa.ForeignKey('c_assistant_conversations.id'), nullable=False),
        sa.Column('role', sa.String(16), nullable=False), sa.Column('content', sa.Text(), nullable=False),
        sa.Column('created', sa.DateTime(), nullable=False))
    op.create_index('ix_c_assistant_messages_conversation_id', 'c_assistant_messages', ['conversation_id'])
    op.create_table('c_assistant_intents',
        sa.Column('id', sa.String(36), primary_key=True),
        sa.Column('user_id', sa.String(36), sa.ForeignKey('c_users.id'), nullable=False),
        sa.Column('session_hash', sa.String(64), nullable=False),
        sa.Column('conversation_id', sa.String(36), sa.ForeignKey('c_assistant_conversations.id')),
        sa.Column('action', sa.String(80), nullable=False), sa.Column('arguments', sa.Text(), nullable=False),
        sa.Column('preview', sa.Text(), nullable=False),
        sa.Column('state', sa.String(20), nullable=False), sa.Column('result', sa.Text(), nullable=False),
        sa.Column('created', sa.DateTime(), nullable=False), sa.Column('expires', sa.DateTime(), nullable=False))
    op.create_index('ix_c_assistant_intents_user_id', 'c_assistant_intents', ['user_id'])


def downgrade():
    raise RuntimeError('助手迁移只前进；回滚代码不得删除用户会话与确认记录')
