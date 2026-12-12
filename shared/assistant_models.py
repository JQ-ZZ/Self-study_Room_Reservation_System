"""公共层助手状态；不持久化模型密钥或登录令牌。"""
from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from shared.db import Base


class Conversation(Base):
    __tablename__ = 'c_assistant_conversations'
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    user_id: Mapped[str] = mapped_column(ForeignKey('c_users.id'), index=True)
    title: Mapped[str] = mapped_column(String(80))
    created: Mapped[datetime] = mapped_column(DateTime)
    lease_until: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    lease_token: Mapped[str | None] = mapped_column(String(36), nullable=True)


class Message(Base):
    __tablename__ = 'c_assistant_messages'
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    conversation_id: Mapped[str] = mapped_column(ForeignKey('c_assistant_conversations.id'), index=True)
    role: Mapped[str] = mapped_column(String(16))
    content: Mapped[str] = mapped_column(Text)
    created: Mapped[datetime] = mapped_column(DateTime)


class Intent(Base):
    __tablename__ = 'c_assistant_intents'
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    user_id: Mapped[str] = mapped_column(ForeignKey('c_users.id'), index=True)
    session_hash: Mapped[str] = mapped_column(String(64))
    conversation_id: Mapped[str | None] = mapped_column(ForeignKey('c_assistant_conversations.id'), nullable=True)
    action: Mapped[str] = mapped_column(String(80))
    arguments: Mapped[str] = mapped_column(Text)
    preview: Mapped[str] = mapped_column(Text, default='{}')
    state: Mapped[str] = mapped_column(String(20))
    result: Mapped[str] = mapped_column(Text, default='')
    created: Mapped[datetime] = mapped_column(DateTime)
    expires: Mapped[datetime] = mapped_column(DateTime)
