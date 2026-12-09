import asyncio
from datetime import datetime, timezone
from typing import Annotated, Any, Dict, List

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import and_, func, or_
from sqlalchemy.orm import Session

from app.api.deps import get_current_user, get_db
from app.config import settings
from app.models.event import Event
from app.models.exhibitor import Exhibitor
from app.models.message import Message
from app.models.message_read import MessageRead
from app.models.user import User, is_staff
from app.services import storage
from app.services.email_service import render_new_message_notification, send_email
from app.services.recipients import event_recipient_emails

router = APIRouter(prefix="/portal", tags=["messages"])
MAX_ATTACHMENT_BYTES = 25 * 1024 * 1024


class MessagePresignBody(BaseModel):
    filename: str = Field(min_length=1, max_length=512)
    content_type: str = Field(default="application/octet-stream", max_length=128)
    file_size: int = Field(gt=0, le=MAX_ATTACHMENT_BYTES)


class MessageCreateBody(BaseModel):
    body: str | None = Field(default=None, max_length=5000)
    attachment_s3_key: str | None = Field(default=None, max_length=1024)
    attachment_filename: str | None = Field(default=None, max_length=512)


def _exhibitor(db: Session, eid: int, user: User) -> Exhibitor:
    ex = db.query(Exhibitor).filter(Exhibitor.id == eid).first()
    if not ex:
        raise HTTPException(404, "Exhibitor not found")
    if not is_staff(user.role) and ex.user_id != user.id:
        raise HTTPException(403, "Access denied")
    return ex


def _serialize(message: Message, sender: User | None) -> Dict[str, Any]:
    return {
        "id": message.id,
        "body": message.body,
        "sender_role": "admin" if sender and is_staff(sender.role) else "exhibitor",
        "sender_email": sender.email if sender else "",
        "created_at": message.created_at.isoformat() if message.created_at else None,
        "attachment_filename": message.attachment_filename,
        "attachment_size_bytes": message.attachment_size_bytes,
        "attachment_url": (
            storage.presign_download(message.attachment_s3_key, message.attachment_filename or "attachment")
            if message.attachment_s3_key
            else None
        ),
    }


def _mark_read(db: Session, eid: int, user: User) -> None:
    now = datetime.now(timezone.utc)
    read = db.query(MessageRead).filter(
        MessageRead.user_id == user.id,
        MessageRead.exhibitor_id == eid,
    ).first()
    if read:
        read.last_read_at = now
    else:
        db.add(MessageRead(user_id=user.id, exhibitor_id=eid, last_read_at=now))
    db.commit()


@router.get("/conversations")
def list_conversations(
    user: Annotated[User, Depends(get_current_user)],
    db: Session = Depends(get_db),
) -> List[Dict[str, Any]]:
    if not is_staff(user.role):
        raise HTTPException(403, "Staff only")
    exhibitor_rows = (
        db.query(Exhibitor, Event)
        .outerjoin(Event, Event.id == Exhibitor.event_id)
        .order_by(Exhibitor.company_name)
        .all()
    )
    ranked_messages = db.query(
        Message.id.label("id"),
        func.row_number().over(
            partition_by=Message.exhibitor_id,
            order_by=(Message.created_at.desc(), Message.id.desc()),
        ).label("position"),
    ).subquery()
    latest_rows = (
        db.query(Message, User)
        .join(
            ranked_messages,
            and_(Message.id == ranked_messages.c.id, ranked_messages.c.position == 1),
        )
        .join(User, User.id == Message.sender_id)
        .all()
    )
    latest_by_exhibitor = {
        message.exhibitor_id: (message, sender)
        for message, sender in latest_rows
    }
    unread_counts = dict(
        db.query(Message.exhibitor_id, func.count(Message.id))
        .join(
            Exhibitor,
            and_(
                Exhibitor.id == Message.exhibitor_id,
                Exhibitor.user_id == Message.sender_id,
            ),
        )
        .outerjoin(
            MessageRead,
            and_(
                MessageRead.exhibitor_id == Message.exhibitor_id,
                MessageRead.user_id == user.id,
            ),
        )
        .filter(or_(MessageRead.id.is_(None), Message.created_at > MessageRead.last_read_at))
        .group_by(Message.exhibitor_id)
        .all()
    )

    conversations = []
    for ex, ev in exhibitor_rows:
        latest = latest_by_exhibitor.get(ex.id)
        latest_message = latest[0] if latest else None
        sender = latest[1] if latest else None
        conversations.append({
            "id": ex.id,
            "company_name": ex.company_name,
            "event_id": ex.event_id,
            "event_name": ev.name if ev else "",
            "stand_package": ex.stand_package,
            "stand_configuration": ex.stand_configuration,
            "area_m2": ex.area_m2,
            "last_message": (
                latest_message.body
                if latest_message and latest_message.body
                else ("Attachment" if latest_message and latest_message.attachment_s3_key else None)
            ),
            "last_sender_role": "admin" if sender and is_staff(sender.role) else "exhibitor",
            "last_message_at": latest_message.created_at.isoformat() if latest_message and latest_message.created_at else None,
            "unread_count": unread_counts.get(ex.id, 0),
        })
    conversations.sort(key=lambda item: item["last_message_at"] or "", reverse=True)
    return conversations


@router.get("/exhibitors/{eid}/messages")
def list_messages(
    eid: int,
    user: Annotated[User, Depends(get_current_user)],
    db: Session = Depends(get_db),
) -> List[Dict[str, Any]]:
    _exhibitor(db, eid, user)
    rows = (
        db.query(Message, User)
        .join(User, User.id == Message.sender_id)
        .filter(Message.exhibitor_id == eid)
        .order_by(Message.created_at.desc(), Message.id.desc())
        .limit(1000)
        .all()
    )
    _mark_read(db, eid, user)
    return [_serialize(message, sender) for message, sender in reversed(rows)]


@router.post("/exhibitors/{eid}/messages/presign")
def presign_attachment(
    eid: int,
    body: MessagePresignBody,
    user: Annotated[User, Depends(get_current_user)],
    db: Session = Depends(get_db),
) -> Dict[str, str]:
    ex = _exhibitor(db, eid, user)
    key = storage.new_upload_key(
        f"events/{ex.event_id}/exhibitors/{ex.id}/messages",
        body.filename,
    )
    upload = storage.presign_put(key, body.content_type)
    return {"upload_url": upload["url"], "s3_key": key, "content_type": body.content_type}


@router.post("/exhibitors/{eid}/messages")
def create_message(
    eid: int,
    body: MessageCreateBody,
    background_tasks: BackgroundTasks,
    user: Annotated[User, Depends(get_current_user)],
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    ex = _exhibitor(db, eid, user)
    ev = db.query(Event).filter(Event.id == ex.event_id).first()
    text = (body.body or "").strip()
    if not text and not body.attachment_s3_key:
        raise HTTPException(400, "Write a message or attach a file")

    attachment_size = None
    attachment_content_type = None
    if body.attachment_s3_key:
        prefix = f"events/{ex.event_id}/exhibitors/{ex.id}/messages/"
        if not body.attachment_filename or not body.attachment_s3_key.startswith(prefix):
            raise HTTPException(400, "Invalid attachment")
        try:
            metadata = storage.head_object(body.attachment_s3_key)
            attachment_size = int(metadata["ContentLength"])
            attachment_content_type = metadata.get("ContentType", "application/octet-stream")
        except Exception as exc:
            raise HTTPException(400, "Attachment upload is not complete") from exc
        if attachment_size <= 0 or attachment_size > MAX_ATTACHMENT_BYTES:
            raise HTTPException(400, "Attachment must be no larger than 25 MB")

    message = Message(
        exhibitor_id=ex.id,
        sender_id=user.id,
        body=text or None,
        attachment_s3_key=body.attachment_s3_key,
        attachment_filename=body.attachment_filename,
        attachment_content_type=attachment_content_type,
        attachment_size_bytes=attachment_size,
    )
    db.add(message)
    db.commit()
    db.refresh(message)
    _mark_read(db, eid, user)

    if is_staff(user.role):
        recipients = [row.email for row in db.query(User).filter(User.id == ex.user_id, User.is_active.is_(True))]
        login_url = f"{settings.frontend_url.rstrip('/')}/messages"
    else:
        recipients = event_recipient_emails(db, ev)
        login_url = f"{settings.frontend_url.rstrip('/')}/admin/exhibitors/{ex.id}#messages"
    recipients = list(dict.fromkeys(recipients))
    subject, txt, html = render_new_message_notification(
        login_url,
        ev.name if ev else "the exhibition",
        ex.company_name,
    )

    def _notify() -> None:
        for recipient in recipients:
            asyncio.run(send_email(recipient, subject, txt, html))

    if recipients:
        background_tasks.add_task(_notify)
    return _serialize(message, user)
