import asyncio
from typing import Annotated, Any, Dict, List

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.api.deps import get_current_user, get_db
from app.config import settings
from app.models.event import Event
from app.models.exhibitor import Exhibitor
from app.models.message import Message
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
