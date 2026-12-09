from datetime import datetime
from typing import Optional

from sqlalchemy import BigInteger, DateTime, ForeignKey, String, Text, func
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base


class Message(Base):
    __tablename__ = "messages"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    exhibitor_id: Mapped[int] = mapped_column(ForeignKey("exhibitors.id", ondelete="CASCADE"), index=True)
    sender_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    body: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    attachment_s3_key: Mapped[Optional[str]] = mapped_column(String(1024), nullable=True)
    attachment_filename: Mapped[Optional[str]] = mapped_column(String(512), nullable=True)
    attachment_content_type: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
    attachment_size_bytes: Mapped[Optional[int]] = mapped_column(BigInteger, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), index=True)
