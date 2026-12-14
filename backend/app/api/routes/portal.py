import asyncio
import base64
import binascii
import io
import tempfile
from datetime import datetime, timezone
from typing import Annotated, Any, Optional, List, Dict

from fastapi import APIRouter, BackgroundTasks, Body, Depends, HTTPException, Request
from PIL import Image
from pydantic import BaseModel
from sqlalchemy import or_
from sqlalchemy.orm import Session

from app.api.deps import get_client_ip, get_current_user, get_db
from app.config import settings
from app.models.change_request import ChangeRequest
from app.models.equipment import EquipmentLineItem, EquipmentOrder
from app.models.event import Event, EventDocument
from app.models.exhibitor import Exhibitor
from app.models.faq import FaqItem
from app.models.graphic import GraphicUpload
from app.models.participant import Participant
from app.models.company import CompanyProfile
from app.models.user import User, is_staff
from app.schemas.portal import (
    ChangeRequestBody,
    CompanyProfileUpdate,
    CompanyVideoBody,
    CompleteUploadBody,
    EquipmentOrderCreate,
    GdprConsentRequest,
    GraphicApproveBody,
    ManualAckRequest,
    MultipartCompleteBody,
    MultipartInitBody,
    ParticipantCreate,
    PresignUploadBody,
)
from app.services import storage
from app.services.audit_service import log_event
from app.services.final_stand import final_stand_data, reset_final_signature
from app.services.deadlines import refresh_exhibitor_locks
from app.services.email_service import (
    notify_admin_change_request,
    notify_admin_description_submitted,
    notify_admin_equipment,
    notify_admin_new_upload,
    notify_admin_participants_submitted,
    send_email,
)
from app.services.graphics_validation import (
    ALLOWED_EXTENSIONS,
    MANUAL_REVIEW_EXTENSIONS,
    GraphicsBusyError,
    build_preview_jpeg_from_path,
    heavy_image_slot,
    validate_graphic_from_path,
)
from app.services.recipients import event_recipient_emails
from app.services.sponsorship_catalog import CATALOG, SHOP_DISCOUNT_PERCENT, apply_discount, get_item
from app.services.stand_matrix import slots_for_exhibitor, slot_dict_for_api, get_overlay_zones

router = APIRouter(prefix="/portal", tags=["portal"])


def _dispatch_email(background_tasks: BackgroundTasks, recipients: List[str], subject: str, text: str, html: str) -> None:
    """Schedule a background send of one message to each recipient."""
    if not background_tasks or not recipients:
        return

    def _send() -> None:
        for addr in recipients:
            asyncio.run(send_email(addr, subject, text, html))

    background_tasks.add_task(_send)


def _get_exhibitor(db: Session, exhibitor_id: int, user: User) -> Exhibitor:
    ex = db.query(Exhibitor).filter(Exhibitor.id == exhibitor_id).first()
    if not ex:
        raise HTTPException(404, "Exhibitor not found")
    if not is_staff(user.role) and ex.user_id != user.id:
        raise HTTPException(403, "Forbidden")
    return ex


def _event(db: Session, event_id: int) -> Event:
    ev = db.query(Event).filter(Event.id == event_id).first()
    if not ev:
        raise HTTPException(404, "Event not found")
    return ev


def _resolve_backdrop_key(ev: Event, ex: "Exhibitor") -> "str | None":
    """Return the S3 key for this exhibitor's backdrop.
    Prefers inventory_id-based key; falls back to stand_package for legacy exhibitors.
    """
    keys: dict = ev.backdrop_s3_keys or {}
    if not keys:
        return None
    # Preferred: inventory-item-keyed backdrop
    if ex.stand_inventory_id and ex.stand_inventory_id in keys:
        return keys[ex.stand_inventory_id]
    # Legacy fallback: package-keyed backdrop
    if ex.stand_package in keys:
        return keys[ex.stand_package]
    # Last resort: any available backdrop
    return next(iter(keys.values()), None)


@router.get("/me")
def me(user: Annotated[User, Depends(get_current_user)], db: Session = Depends(get_db)) -> Dict[str, Any]:
    # Managers share the admin panel — report them as "admin" so the frontend
    # routes them to /admin. The actual role is exposed separately for display.
    if is_staff(user.role):
        return {"role": "admin", "actual_role": user.role, "email": user.email}
    rows = db.query(Exhibitor).filter(Exhibitor.user_id == user.id).all()
    return {
        "role": "exhibitor",
        "email": user.email,
        "exhibitors": [{"id": e.id, "event_id": e.event_id, "company_name": e.company_name} for e in rows],
    }


@router.get("/me/exhibitor")
def me_exhibitor(user: Annotated[User, Depends(get_current_user)], db: Session = Depends(get_db)) -> Dict[str, Any]:
    """Convenience endpoint: returns the current user's first exhibitor record + event context."""
    ex = db.query(Exhibitor).filter(Exhibitor.user_id == user.id).order_by(Exhibitor.id).first()
    if not ex:
        raise HTTPException(404, "No exhibitor profile found for this user")
    ev = _event(db, ex.event_id)
    refresh_exhibitor_locks(ex, ev)
    db.commit()
    db.refresh(ex)
    return {
        "id": ex.id,
        "company_name": ex.company_name,
        "event_id": ex.event_id,
        "event_name": ev.name,
        "stand_package": ex.stand_package,
        "stand_configuration": ex.stand_configuration,
        "area_m2": ex.area_m2,
        "booth_type": ex.stand_package,
        "booth_size": ex.area_m2,
        "graphics_status": ex.graphics_status,
        "description_status": ex.company_status,
        "participants_status": ex.participants_status,
        # Optional task — never factors into overall_status/completeness below.
        "company_video_status": ex.company_video_status,
        "company_video_url": ex.company_video_url,
        "fully_locked": ex.fully_locked,
        "overall_status": "complete" if (
            ex.fully_locked or (
                (ex.graphics_status or "").upper() in ("APPROVED", "VALID") and
                (ex.company_status or "").upper() in ("APPROVED", "SUBMITTED") and
                (ex.participants_status or "").upper() in ("APPROVED", "SUBMITTED")
            )
        ) else (
            "in_progress" if any([
                ex.graphics_status not in ("NOT_STARTED", "NOT_UPLOADED", None),
                ex.company_status not in ("NOT_STARTED", None),
                ex.participants_status not in ("NOT_STARTED", "NOT_SUBMITTED", None),
            ]) else "not_started"
        ),
        "deadline_graphics": str(ev.deadline_graphics_initial) if ev.deadline_graphics_initial else None,
        "deadline_company_profile": str(ev.deadline_company_profile) if ev.deadline_company_profile else None,
        "deadline_participants": str(ev.deadline_participants) if ev.deadline_participants else None,
        "deadline_final_graphics": str(ev.deadline_final_graphics) if ev.deadline_final_graphics else None,
        "needs_manual_modal": ex.manual_acknowledged_at is None and not ex.manual_defer_until_next_login,
        "gdpr_ok": ex.gdpr_consent_at is not None,
        "locks": {
            "graphics": ex.section_graphics_locked,
            "company": ex.section_company_locked,
            "participants": ex.section_participants_locked,
        },
        # Description page reads these directly from /me/exhibitor
        "description": (lambda cp: cp.description if cp else "")(
            db.query(CompanyProfile).filter(CompanyProfile.exhibitor_id == ex.id).first()
        ),
        # Participants page reads participants list directly from /me/exhibitor
        "participants": [
            {
                "id": str(p.id),
                "company": p.company,
                "full_name": f"{p.first_name} {p.last_name}".strip(),
                "first_name": p.first_name,
                "last_name": p.last_name,
                "email": p.email,
                "job_title": p.job_title,
                "phone": p.phone or "",
            }
            for p in db.query(Participant).filter(Participant.exhibitor_id == ex.id).all()
        ],
        "tv_location": ex.tv_location,
    }


@router.get("/me/exhibitors")
def me_exhibitors(user: Annotated[User, Depends(get_current_user)], db: Session = Depends(get_db)) -> List[Dict[str, Any]]:
    """Return all exhibitor records for the current user (one per event)."""
    rows = db.query(Exhibitor).filter(Exhibitor.user_id == user.id).all()
    result = []
    for ex in rows:
        ev = db.query(Event).filter(Event.id == ex.event_id).first()
        if not ev:
            continue
        refresh_exhibitor_locks(ex, ev)
        db.add(ex)
        result.append({
            "id": ex.id,
            "company_name": ex.company_name,
            "event_id": ex.event_id,
            "event_name": ev.name,
            "stand_package": ex.stand_package,
            "area_m2": ex.area_m2,
            "booth_type": ex.stand_package,
            "booth_size": ex.area_m2,
            "graphics_status": ex.graphics_status,
            "description_status": ex.company_status,
            "participants_status": ex.participants_status,
            "company_video_status": ex.company_video_status,
            "company_video_url": ex.company_video_url,
            "fully_locked": ex.fully_locked,
            "overall_status": "complete" if (
                ex.fully_locked or (
                    (ex.graphics_status or "").upper() in ("APPROVED", "VALID") and
                    (ex.company_status or "").upper() in ("APPROVED", "SUBMITTED") and
                    (ex.participants_status or "").upper() in ("APPROVED", "SUBMITTED")
                )
            ) else (
                "in_progress" if any([
                    ex.graphics_status not in ("NOT_STARTED", "NOT_UPLOADED", None),
                    ex.company_status not in ("NOT_STARTED", None),
                    ex.participants_status not in ("NOT_STARTED", "NOT_SUBMITTED", None),
                ]) else "not_started"
            ),
            "deadline_graphics": str(ev.deadline_graphics_initial) if ev.deadline_graphics_initial else None,
            "deadline_company_profile": str(ev.deadline_company_profile) if ev.deadline_company_profile else None,
            "deadline_participants": str(ev.deadline_participants) if ev.deadline_participants else None,
            "deadline_final_graphics": str(ev.deadline_final_graphics) if ev.deadline_final_graphics else None,
            "locks": {
                "graphics": ex.section_graphics_locked,
                "company": ex.section_company_locked,
                "participants": ex.section_participants_locked,
            },
        })
    db.commit()
    return result


def _graphic_status(raw: Optional[str]) -> str:
    """Normalize DB/validation status to lowercase frontend tokens."""
    if not raw:
        return "not_uploaded"
    mapping = {
        "PENDING": "not_uploaded",
        "NOT_UPLOADED": "not_uploaded",
        "UPLOADED": "under_review",
        "UNDER_REVIEW": "under_review",
        "VALID": "approved",
        "APPROVED": "approved",
        "INVALID": "revision",
        "REVISION_NEEDED": "revision",
        "NEEDS_REVISION": "revision",
    }
    return mapping.get(raw.upper(), raw.lower())


@router.get("/me/exhibitor/graphics")
def me_exhibitor_graphics(user: Annotated[User, Depends(get_current_user)], db: Session = Depends(get_db)) -> List[Dict[str, Any]]:
    """Convenience endpoint: returns graphic slots for the current user's exhibitor."""
    ex = db.query(Exhibitor).filter(Exhibitor.user_id == user.id).order_by(Exhibitor.id).first()
    if not ex:
        raise HTTPException(404, "No exhibitor profile found for this user")
    slots = slots_for_exhibitor(ex.stand_package, ex.stand_configuration, ex.area_m2)
    uploads = {
        u.slot_key: u
        for u in db.query(GraphicUpload).filter(GraphicUpload.exhibitor_id == ex.id).all()
    }
    result = []
    for slot in slots:
        upload = uploads.get(slot.key)
        result.append({
            "id": slot.key,
            "name": slot.key,
            "label": slot.label,
            "required": slot.required,
            "status": _graphic_status(upload.validation_status if upload else None),
            "file_name": upload.original_filename if upload else None,
            "file_size": upload.size_bytes if upload else None,
            "uploaded_at": upload.created_at.isoformat() if upload else None,
            "version_number": None,
            "admin_comment": (upload.validation_message or ex.graphics_admin_comment) if upload else None,
            "preview_url": storage.presign_get(upload.preview_s3_key) if (upload and upload.preview_s3_key) else None,
        })
    return result


class _MeCompanyUpdate(BaseModel):
    company_description: Optional[str] = None
    company_name: Optional[str] = None
    website: Optional[str] = None
    logo_s3_key: Optional[str] = None
    tv_location: Optional[str] = None


class _MeParticipantsBulk(BaseModel):
    participants: List[Dict[str, Any]]


@router.patch("/me/exhibitor/company")
def me_patch_company(
    body: _MeCompanyUpdate,
    user: Annotated[User, Depends(get_current_user)],
    db: Session = Depends(get_db),
) -> Dict[str, str]:
    """Convenience: update company profile for current user's exhibitor."""
    ex = db.query(Exhibitor).filter(Exhibitor.user_id == user.id).order_by(Exhibitor.id).first()
    if not ex:
        raise HTTPException(404, "No exhibitor profile found")
    if ex.section_company_locked or ex.company_status == "APPROVED":
        raise HTTPException(403, "Locked")
    cp = db.query(CompanyProfile).filter(CompanyProfile.exhibitor_id == ex.id).first()
    if not cp:
        cp = CompanyProfile(exhibitor_id=ex.id, company_name=ex.company_name, website="", description="")
        db.add(cp)
    if body.company_name is not None:
        cp.company_name = body.company_name
    if body.website is not None:
        cp.website = body.website
    if body.company_description is not None:
        cp.description = body.company_description
    if body.logo_s3_key is not None:
        cp.logo_s3_key = body.logo_s3_key
    if body.tv_location is not None:
        location = body.tv_location.strip()
        if location:
            if ex.stand_package != "SYSTEM":
                raise HTTPException(403, "The TV option is available for Pro stands only")
            if location not in ("On counter", "On wall"):
                raise HTTPException(400, "TV location must be On counter or On wall")
        ex.tv_location = location or None
    # Only reset review status when actual company-profile content is being changed
    if any([body.company_name, body.website, body.company_description, body.logo_s3_key]):
        ex.company_status = "DRAFT"
    db.commit()
    return {"status": "ok"}


@router.post("/me/exhibitor/description/submit")
def me_submit_description(
    background_tasks: BackgroundTasks,
    user: Annotated[User, Depends(get_current_user)],
    db: Session = Depends(get_db),
) -> Dict[str, str]:
    """Convenience: submit company description for review."""
    ex = db.query(Exhibitor).filter(Exhibitor.user_id == user.id).order_by(Exhibitor.id).first()
    if not ex:
        raise HTTPException(404, "No exhibitor profile found")
    if ex.section_company_locked:
        raise HTTPException(403, "Locked")
    ex.company_status = "UNDER_REVIEW"
    db.commit()
    ev = db.query(Event).filter(Event.id == ex.event_id).first()
    recipients = event_recipient_emails(db, ev)
    sub, text, html = notify_admin_description_submitted(ex.company_name, ev.name if ev else "")
    _dispatch_email(background_tasks, recipients, sub, text, html)
    return {"status": "ok"}


@router.post("/me/exhibitor/video/submit")
def me_submit_company_video(
    body: CompanyVideoBody,
    user: Annotated[User, Depends(get_current_user)],
    db: Session = Depends(get_db),
) -> Dict[str, str]:
    """Optional task: link a company video. No admin review — exhibitor-controlled."""
    ex = db.query(Exhibitor).filter(Exhibitor.user_id == user.id).order_by(Exhibitor.id).first()
    if not ex:
        raise HTTPException(404, "No exhibitor profile found")
    if ex.fully_locked:
        raise HTTPException(403, "Locked")
    ex.company_video_url = body.url
    ex.company_video_status = "SUBMITTED"
    db.commit()
    return {"status": "ok"}


@router.post("/me/exhibitor/video/not-required")
def me_dismiss_company_video(
    user: Annotated[User, Depends(get_current_user)],
    db: Session = Depends(get_db),
) -> Dict[str, str]:
    """Optional task: exhibitor declares a company video is not needed."""
    ex = db.query(Exhibitor).filter(Exhibitor.user_id == user.id).order_by(Exhibitor.id).first()
    if not ex:
        raise HTTPException(404, "No exhibitor profile found")
    if ex.fully_locked:
        raise HTTPException(403, "Locked")
    ex.company_video_url = None
    ex.company_video_status = "NOT_REQUIRED"
    db.commit()
    return {"status": "ok"}


@router.put("/me/exhibitor/participants")
def me_put_participants(
    body: _MeParticipantsBulk,
    user: Annotated[User, Depends(get_current_user)],
    db: Session = Depends(get_db),
) -> Dict[str, str]:
    """Convenience: bulk-replace participants list for current user's exhibitor."""
    ex = db.query(Exhibitor).filter(Exhibitor.user_id == user.id).order_by(Exhibitor.id).first()
    if not ex:
        raise HTTPException(404, "No exhibitor profile found")
    if ex.section_participants_locked:
        raise HTTPException(403, "Locked")
    # Delete existing and replace
    db.query(Participant).filter(Participant.exhibitor_id == ex.id).delete()
    quota = max(1, int((ex.area_m2 or 9) // 9))
    complimentary_count = 0
    for p_data in body.participants:
        badge = "COMPLIMENTARY" if complimentary_count < quota else "ADDITIONAL"
        if badge == "COMPLIMENTARY":
            complimentary_count += 1
        # Support both {full_name, ...} and {first_name, last_name, ...} shapes
        full_name = p_data.get("full_name", "")
        first_name = p_data.get("first_name") or (full_name.split(" ")[0] if full_name else "")
        last_name = p_data.get("last_name") or (" ".join(full_name.split(" ")[1:]) if " " in full_name else "")
        p = Participant(
            exhibitor_id=ex.id,
            company=p_data.get("company", ex.company_name),
            first_name=first_name,
            last_name=last_name,
            job_title=p_data.get("job_title", ""),
            email=p_data.get("email", ""),
            phone=p_data.get("phone", ""),
            badge_type=badge,
        )
        db.add(p)
    ex.participants_status = "UNDER_REVIEW"
    db.commit()
    return {"status": "ok"}


@router.post("/me/exhibitor/logo/presign")
def me_logo_presign(
    user: Annotated[User, Depends(get_current_user)],
    db: Session = Depends(get_db),
) -> Dict[str, str]:
    """Return a presigned PUT URL for uploading a company logo image."""
    ex = db.query(Exhibitor).filter(Exhibitor.user_id == user.id).order_by(Exhibitor.id).first()
    if not ex:
        raise HTTPException(404, "No exhibitor profile found")
    if ex.section_company_locked or ex.company_status == "APPROVED":
        raise HTTPException(403, "Company section locked")
    s3_key = f"logos/{ex.id}/logo.png"
    result = storage.presign_put(s3_key, content_type="image/png")
    return {"upload_url": result["url"], "s3_key": s3_key}


_ALLOWED_GRAPHICS_MIME = {
    "image/tiff", "image/x-tiff",
    "image/png",
    "image/jpeg",
    "application/pdf",
    "application/postscript",
    "application/illustrator",
    "application/x-ai",
    "application/zip",
    "application/x-zip-compressed",
    "application/x-zip",
    "application/octet-stream",  # browsers sometimes report this for supported source files
}


class _GraphicsPresignBody(BaseModel):
    content_type: str = "image/tiff"

    @classmethod
    def _normalize(cls, v: str) -> str:
        return (v or "").strip().lower() or "application/octet-stream"


def _graphics_upload_allowed(ex: "Exhibitor") -> None:
    """Raise 403 if the exhibitor is not allowed to upload graphics right now."""
    if ex.section_graphics_locked:
        raise HTTPException(403, "Graphics section locked")
    if ex.graphics_status == "APPROVED":
        raise HTTPException(403, "Graphics have been approved — uploads locked")


@router.post("/me/exhibitor/graphics/{slot_key}/presign")
def me_graphics_presign(
    slot_key: str,
    body: _GraphicsPresignBody,
    user: Annotated[User, Depends(get_current_user)],
    db: Session = Depends(get_db),
) -> Dict[str, str]:
    """Convenience: presign graphic upload for current user's exhibitor."""
    ex = db.query(Exhibitor).filter(Exhibitor.user_id == user.id).order_by(Exhibitor.id).first()
    if not ex:
        raise HTTPException(404, "No exhibitor profile found")
    _graphics_upload_allowed(ex)
    ct = _GraphicsPresignBody._normalize(body.content_type)
    if ct not in _ALLOWED_GRAPHICS_MIME:
        raise HTTPException(400, f"Unsupported content type: {ct}")
    # Key must be unique per upload attempt — _finalize_graphic_upload deletes
    # the *previous* upload's s3_key when a slot is re-uploaded, and a fixed
    # deterministic key here would make that "old" key identical to the file
    # that was just PUT, deleting it right after finalize() validated it.
    _ext_map = {
        "image/jpeg": ".jpg",
        "application/pdf": ".pdf",
        "application/postscript": ".ai",
        "application/illustrator": ".ai",
        "application/x-ai": ".ai",
        "application/zip": ".zip",
        "application/x-zip-compressed": ".zip",
        "application/x-zip": ".zip",
    }
    _ext_suffix = _ext_map.get(ct, ".tif")
    s3_key = storage.new_upload_key(f"graphics/{ex.id}/{slot_key}", f"{slot_key}{_ext_suffix}")
    result = storage.presign_put(s3_key, content_type=ct)
    return {"upload_url": result["url"], "s3_key": s3_key, "content_type": ct}


@router.post("/me/exhibitor/graphics/{slot_key}/finalize")
def me_graphics_finalize(
    slot_key: str,
    body: Dict[str, Any],
    request: Request,
    background_tasks: BackgroundTasks,
    user: Annotated[User, Depends(get_current_user)],
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    """Convenience: finalize graphic upload for current user's exhibitor."""
    ex = db.query(Exhibitor).filter(Exhibitor.user_id == user.id).order_by(Exhibitor.id).first()
    if not ex:
        raise HTTPException(404, "No exhibitor profile found")
    _graphics_upload_allowed(ex)
    s3_key = body.get("s3_key", "")
    original_filename = body.get("original_filename", "file.tif")
    return _finalize_graphic_upload(db, ex, slot_key, s3_key, original_filename, user, request, background_tasks)


@router.post("/exhibitors/{exhibitor_id}/manual")
def manual_ack(
    exhibitor_id: int,
    body: ManualAckRequest,
    request: Request,
    user: Annotated[User, Depends(get_current_user)],
    db: Session = Depends(get_db),
) -> Dict[str, str]:
    ex = _get_exhibitor(db, exhibitor_id, user)
    if body.acknowledged:
        ex.manual_acknowledged_at = datetime.now(timezone.utc)
        ex.manual_defer_until_next_login = False
        log_event(
            db,
            user_id=user.id,
            event_type="manual_ack",
            ip=get_client_ip(request),
            user_agent=request.headers.get("user-agent"),
            payload={"exhibitor_id": exhibitor_id},
        )
    else:
        ex.manual_defer_until_next_login = True
        log_event(
            db,
            user_id=user.id,
            event_type="manual_defer",
            ip=get_client_ip(request),
            user_agent=request.headers.get("user-agent"),
            payload={"exhibitor_id": exhibitor_id},
        )
    db.commit()
    return {"status": "ok"}


@router.post("/exhibitors/{exhibitor_id}/gdpr")
def gdpr_consent(
    exhibitor_id: int,
    body: GdprConsentRequest,
    user: Annotated[User, Depends(get_current_user)],
    db: Session = Depends(get_db),
) -> Dict[str, str]:
    ex = _get_exhibitor(db, exhibitor_id, user)
    if body.consent:
        ex.gdpr_consent_at = datetime.now(timezone.utc)
    db.commit()
    return {"status": "ok"}


@router.get("/exhibitors/{exhibitor_id}/summary")
def exhibitor_summary(
    exhibitor_id: int,
    user: Annotated[User, Depends(get_current_user)],
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    ex = _get_exhibitor(db, exhibitor_id, user)
    ev = _event(db, ex.event_id)
    refresh_exhibitor_locks(ex, ev)
    db.commit()
    db.refresh(ex)
    needs_manual_modal = ex.manual_acknowledged_at is None and not ex.manual_defer_until_next_login
    return {
        "company_name": ex.company_name,
        "event_id": ex.event_id,
        "needs_manual_modal": needs_manual_modal,
        "graphics_status": ex.graphics_status,
        "company_status": ex.company_status,
        "participants_status": ex.participants_status,
        "locks": {
            "graphics": ex.section_graphics_locked,
            "company": ex.section_company_locked,
            "participants": ex.section_participants_locked,
        },
        "gdpr_ok": ex.gdpr_consent_at is not None,
    }


@router.get("/exhibitors/{exhibitor_id}/graphics/slots")
def graphics_slots(
    exhibitor_id: int,
    user: Annotated[User, Depends(get_current_user)],
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    ex = _get_exhibitor(db, exhibitor_id, user)
    slots = slots_for_exhibitor(ex.stand_package, ex.stand_configuration, ex.area_m2)
    uploads = {u.slot_key: u for u in db.query(GraphicUpload).filter(GraphicUpload.exhibitor_id == exhibitor_id).all()}
    return {
        "slots": [slot_dict_for_api(s) for s in slots],
        "uploads": {
            k: {
                "validation_status": v.validation_status,
                "preview_url": storage.presign_get(v.preview_s3_key) if v.preview_s3_key else None,
            }
            for k, v in uploads.items()
        },
        "graphics_status": ex.graphics_status,
        "locked": ex.section_graphics_locked,
        "admin_comment": ex.graphics_admin_comment,
    }


@router.post("/uploads/presign")
def presign_upload(
    body: PresignUploadBody,
    user: Annotated[User, Depends(get_current_user)],
    db: Session = Depends(get_db),
) -> Dict[str, str]:
    ex = _get_exhibitor(db, body.exhibitor_id, user)
    if ex.section_graphics_locked:
        raise HTTPException(403, "Graphics section locked")
    if body.file_size > settings.max_upload_bytes:
        raise HTTPException(400, "File too large")
    keys_allowed = {s.key for s in slots_for_exhibitor(ex.stand_package, ex.stand_configuration, ex.area_m2)}
    if body.slot_key not in keys_allowed:
        raise HTTPException(400, "Invalid slot")
    prefix = f"events/{ex.event_id}/exhibitors/{ex.id}/graphics"
    key = storage.new_upload_key(prefix, body.filename)
    p = storage.presign_put(key, body.content_type)
    return {"upload_url": p["url"], "s3_key": key}


@router.post("/uploads/multipart/init")
def multipart_init(
    body: MultipartInitBody,
    user: Annotated[User, Depends(get_current_user)],
    db: Session = Depends(get_db),
) -> Dict[str, str]:
    ex = _get_exhibitor(db, body.exhibitor_id, user)
    if ex.section_graphics_locked:
        raise HTTPException(403, "Graphics section locked")
    keys_allowed = {s.key for s in slots_for_exhibitor(ex.stand_package, ex.stand_configuration, ex.area_m2)}
    if body.slot_key not in keys_allowed:
        raise HTTPException(400, "Invalid slot")
    prefix = f"events/{ex.event_id}/exhibitors/{ex.id}/graphics"
    key = storage.new_upload_key(prefix, body.filename)
    uid = storage.presign_multipart_create(key, body.content_type)
    return {"s3_key": key, "upload_id": uid}


@router.get("/uploads/multipart/part-url")
def multipart_part_url(
    s3_key: str,
    upload_id: str,
    part_number: int,
    user: Annotated[User, Depends(get_current_user)],
) -> Dict[str, str]:
    url = storage.presign_multipart_part(s3_key, upload_id, part_number)
    return {"upload_url": url}


def _finalize_graphic_upload(
    db: Session,
    ex: Exhibitor,
    slot_key: str,
    s3_key: str,
    original_filename: str,
    user: User,
    request: Optional[Request],
    background_tasks: Optional[BackgroundTasks],
) -> Dict[str, Any]:
    allowed_prefixes = (
        f"graphics/{ex.id}/{slot_key}/",
        f"events/{ex.event_id}/exhibitors/{ex.id}/graphics/",
    )
    if not s3_key.startswith(allowed_prefixes):
        raise HTTPException(400, "Invalid graphics upload")
    try:
        size_bytes = int(storage.head_object(s3_key)["ContentLength"])
    except Exception as exc:
        raise HTTPException(400, "File upload is not complete") from exc
    if size_bytes <= 0 or size_bytes > settings.max_upload_bytes:
        raise HTTPException(400, "File size exceeds the 2000 MB limit")
    slot = next(
        (s for s in slots_for_exhibitor(ex.stand_package, ex.stand_configuration, ex.area_m2) if s.key == slot_key),
        None,
    )
    if not slot:
        storage.delete_object(s3_key)
        raise HTTPException(400, "Invalid slot")

    # Determine the source format for validation and storage
    import os as _os
    src_ext = _os.path.splitext(original_filename)[1].lower()
    if src_ext not in ALLOWED_EXTENSIONS:
        storage.delete_object(s3_key)
        raise HTTPException(400, "Only TIFF, JPG, PDF, AI or ZIP files are accepted")
    if src_ext == ".pdf":
        mime_type = "application/pdf"
    elif src_ext in (".jpg", ".jpeg"):
        mime_type = "image/jpeg"
    elif src_ext == ".ai":
        mime_type = "application/postscript"
    elif src_ext == ".zip":
        mime_type = "application/zip"
    else:
        mime_type = "image/tiff"

    preview_key = None
    msg = ""
    meta = {}
    if src_ext not in MANUAL_REVIEW_EXTENSIONS:
        with tempfile.NamedTemporaryFile(suffix=src_ext, delete=True) as tmp:
            storage.download_to_path(s3_key, tmp.name)
            ok, msg, meta = validate_graphic_from_path(tmp.name, slot)
            if not ok:
                storage.delete_object(s3_key)
                raise HTTPException(400, msg)

            # Decoding print-size graphics is memory-heavy: one job at a time per
            # container (validation above only reads headers).
            try:
                with heavy_image_slot():
                    preview_bytes = build_preview_jpeg_from_path(tmp.name)
            except GraphicsBusyError:
                # Multipart uploads are already completed at this point and cannot
                # be re-confirmed, so drop the object instead of orphaning it.
                storage.delete_object(s3_key)
                raise HTTPException(
                    503,
                    "The server is processing other graphics right now. Please upload the file again in a minute.",
                    headers={"Retry-After": "30"},
                )
            except Exception as e:  # noqa: BLE001 — unreadable pixel data
                storage.delete_object(s3_key)
                raise HTTPException(400, f"Could not read the image data, the file may be corrupted: {e}")
            preview_key = storage.new_upload_key(
                f"events/{ex.event_id}/exhibitors/{ex.id}/previews", f"{slot_key}.jpg"
            )
            storage.upload_bytes(preview_key, preview_bytes, "image/jpeg")

    existing = (
        db.query(GraphicUpload)
        .filter(GraphicUpload.exhibitor_id == ex.id, GraphicUpload.slot_key == slot_key)
        .first()
    )
    if existing:
        if existing.s3_key:
            storage.delete_object(existing.s3_key)
        if existing.preview_s3_key:
            storage.delete_object(existing.preview_s3_key)
        db.delete(existing)
        db.flush()

    gu = GraphicUpload(
        exhibitor_id=ex.id,
        slot_key=slot_key,
        slot_label=slot.label,
        original_filename=original_filename,
        mime_type=mime_type,
        size_bytes=size_bytes,
        s3_key=s3_key,
        preview_s3_key=preview_key,
        width_px=meta.get("width_px"),
        height_px=meta.get("height_px"),
        dpi_x=meta.get("dpi_x"),
        dpi_y=meta.get("dpi_y"),
        validation_status="UNDER_REVIEW",
        validation_message=msg if msg else None,
    )
    db.add(gu)
    reset_final_signature(ex)
    ex.graphics_status = "UNDER_REVIEW"
    db.commit()
    db.refresh(gu)

    log_event(
        db,
        user_id=user.id,
        event_type="graphic_upload_complete",
        ip=get_client_ip(request) if request else None,
        user_agent=request.headers.get("user-agent") if request else None,
        payload={"exhibitor_id": ex.id, "slot_key": slot_key},
    )

    if background_tasks:
        ev = _event(db, ex.event_id)
        recipients = event_recipient_emails(db, ev)
        sub, text, html = notify_admin_new_upload(ex.company_name, ev.name)
        _dispatch_email(background_tasks, recipients, sub, text, html)

    return {"graphic_upload_id": gu.id, "validation_status": "UNDER_REVIEW"}


@router.post("/uploads/complete")
def complete_upload(
    body: CompleteUploadBody,
    request: Request,
    background_tasks: BackgroundTasks,
    user: Annotated[User, Depends(get_current_user)],
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    ex = _get_exhibitor(db, body.exhibitor_id, user)
    if ex.section_graphics_locked:
        raise HTTPException(403, "Graphics section locked")
    return _finalize_graphic_upload(
        db, ex, body.slot_key, body.s3_key, body.original_filename, user, request, background_tasks
    )


@router.post("/uploads/multipart/complete")
def multipart_complete(
    body: MultipartCompleteBody,
    request: Request,
    background_tasks: BackgroundTasks,
    user: Annotated[User, Depends(get_current_user)],
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    ex = _get_exhibitor(db, body.exhibitor_id, user)
    if ex.section_graphics_locked:
        raise HTTPException(403, "Graphics section locked")
    try:
        storage.complete_multipart_upload(body.s3_key, body.upload_id, body.parts)
    except Exception as e:  # noqa: BLE001
        storage.abort_multipart_upload(body.s3_key, body.upload_id)
        raise HTTPException(400, f"Multipart complete failed: {e}") from e
    return _finalize_graphic_upload(
        db, ex, body.slot_key, body.s3_key, body.original_filename, user, request, background_tasks
    )


@router.get("/me/exhibitor/final-pdf")
def me_final_pdf(user: Annotated[User, Depends(get_current_user)], db: Session = Depends(get_db)) -> Dict[str, Any]:
    """Return a presigned GET URL for the final stand visualization PDF,
    attached by the admin after graphics review."""
    ex = db.query(Exhibitor).filter(Exhibitor.user_id == user.id).order_by(Exhibitor.id).first()
    if not ex:
        raise HTTPException(404, "No exhibitor profile found")
    return final_stand_data(db, ex)


@router.get("/exhibitors/{exhibitor_id}/preview")
def preview_assets(
    exhibitor_id: int,
    user: Annotated[User, Depends(get_current_user)],
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    ex = _get_exhibitor(db, exhibitor_id, user)
    ev = _event(db, ex.event_id)
    _bk = _resolve_backdrop_key(ev, ex)
    backdrop = storage.presign_get(_bk) if _bk else None
    zones = get_overlay_zones(ex.stand_package, ex.stand_configuration)
    layers = []
    for u in db.query(GraphicUpload).filter(GraphicUpload.exhibitor_id == exhibitor_id).all():
        if u.preview_s3_key:
            layer: dict[str, Any] = {"slot_key": u.slot_key, "url": storage.presign_get(u.preview_s3_key)}
            zone = zones.get(u.slot_key)
            if zone:
                layer["zone"] = {"x": zone[0], "y": zone[1], "w": zone[2], "h": zone[3]}
            layers.append(layer)
    return {"backdrop_url": backdrop, "layers": layers}


@router.get("/exhibitors/{exhibitor_id}/preview/render")
def render_preview(
    exhibitor_id: int,
    user: Annotated[User, Depends(get_current_user)],
    db: Session = Depends(get_db),
):
    """Generate and return a server-composited stand preview JPEG."""
    from fastapi.responses import Response as FastAPIResponse
    from app.services.stand_composer import build_stand_composite

    ex = _get_exhibitor(db, exhibitor_id, user)
    ev = _event(db, ex.event_id)

    # Find backdrop S3 key — prefers inventory_id key, falls back to stand_package
    backdrop_key: str | None = _resolve_backdrop_key(ev, ex)

    if not backdrop_key:
        raise HTTPException(404, "No backdrop image configured for this stand type. Ask the organiser to upload one.")

    # Collect uploaded graphic previews with zone coordinates
    zones = get_overlay_zones(ex.stand_package, ex.stand_configuration)
    uploads = db.query(GraphicUpload).filter(GraphicUpload.exhibitor_id == exhibitor_id).all()
    layers = []
    for u in uploads:
        if not u.preview_s3_key:
            continue
        zone = zones.get(u.slot_key)
        if zone:
            layers.append({
                "preview_s3_key": u.preview_s3_key,
                "zone": {"x": zone[0], "y": zone[1], "w": zone[2], "h": zone[3]},
            })

    # If no uploaded layers, just return the backdrop itself
    if not layers:
        raw = storage.download_bytes(backdrop_key)
        return FastAPIResponse(content=raw, media_type="image/jpeg")

    jpeg_bytes = build_stand_composite(backdrop_key, layers)
    return FastAPIResponse(
        content=jpeg_bytes,
        media_type="image/jpeg",
        headers={"Cache-Control": "no-cache", "Content-Disposition": "inline; filename=preview.jpg"},
    )


@router.post("/exhibitors/{exhibitor_id}/graphics/approve")
def approve_graphics(
    exhibitor_id: int,
    body: GraphicApproveBody,
    request: Request,
    user: Annotated[User, Depends(get_current_user)],
    db: Session = Depends(get_db),
) -> Dict[str, str]:
    if not body.signature_accepted or is_staff(user.role):
        raise HTTPException(403, "Only the exhibitor can sign the final layout")
    ex = _get_exhibitor(db, exhibitor_id, user)
    if ex.section_graphics_locked or ex.graphics_status == "APPROVED":
        raise HTTPException(400, "Final layout is already signed and locked")
    if not ex.final_stand_pdf_s3_key:
        raise HTTPException(400, "Final stand PDF is not attached")
    if len(body.signature_name.strip()) < 2:
        raise HTTPException(400, "Signer name is required")

    required_slots = [slot for slot in slots_for_exhibitor(ex.stand_package, ex.stand_configuration, ex.area_m2) if slot.required]
    uploads = {
        upload.slot_key: upload
        for upload in db.query(GraphicUpload).filter(GraphicUpload.exhibitor_id == ex.id)
    }
    if any(slot.key not in uploads for slot in required_slots):
        raise HTTPException(400, "Upload all required graphics before signing")
    if any(uploads[slot.key].validation_status in ("INVALID", "REVISION_NEEDED") for slot in required_slots):
        raise HTTPException(400, "Resolve the requested graphics revisions before signing")

    prefix = "data:image/png;base64,"
    if not body.signature_data_url.startswith(prefix):
        raise HTTPException(400, "Signature must be a PNG image")
    try:
        signature = base64.b64decode(body.signature_data_url[len(prefix):], validate=True)
        if len(signature) > 2 * 1024 * 1024:
            raise ValueError("Signature is too large")
        with Image.open(io.BytesIO(signature)) as image:
            if image.format != "PNG":
                raise ValueError("Signature must be a PNG image")
            image.load()
            if image.width < 10 or image.height < 10:
                raise ValueError("Signature image is too small")
            if image.convert("RGBA").getchannel("A").getbbox() is None:
                raise ValueError("Signature is empty")
    except (ValueError, binascii.Error, OSError) as exc:
        raise HTTPException(400, "Invalid signature image") from exc

    signed_at = datetime.now(timezone.utc)
    signature_key = storage.new_upload_key(
        f"exhibitors/{ex.id}/signatures",
        "final_stand.png",
    )
    storage.upload_bytes(signature_key, signature, "image/png")
    ex.final_stand_signature_s3_key = signature_key
    ex.final_stand_signature_name = body.signature_name.strip()
    ex.final_stand_signed_by_user_id = user.id
    ex.final_stand_signed_at = signed_at
    ex.final_stand_signed_pdf_s3_key = ex.final_stand_pdf_s3_key
    ex.graphics_status = "APPROVED"
    ex.section_graphics_locked = True
    db.commit()
    log_event(
        db,
        user_id=user.id,
        event_type="graphic_signature_confirm",
        ip=get_client_ip(request),
        user_agent=request.headers.get("user-agent"),
        payload={
            "exhibitor_id": exhibitor_id,
            "signature_name": ex.final_stand_signature_name,
            "signed_at": signed_at.isoformat(),
            "signed_pdf_s3_key": ex.final_stand_signed_pdf_s3_key,
            "signature_s3_key": signature_key,
        },
    )
    return {"status": "ok", "signed_at": signed_at.isoformat()}


@router.get("/exhibitors/{exhibitor_id}/company")
def get_company(
    exhibitor_id: int,
    user: Annotated[User, Depends(get_current_user)],
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    ex = _get_exhibitor(db, exhibitor_id, user)
    cp = db.query(CompanyProfile).filter(CompanyProfile.exhibitor_id == exhibitor_id).first()
    if not cp:
        raise HTTPException(404, "Profile not found")
    return {
        "company_name": cp.company_name,
        "website": cp.website,
        "description": cp.description,
        "logo_s3_key": cp.logo_s3_key,
        "status": ex.company_status,
        "locked": ex.section_company_locked,
        "admin_comment": ex.company_admin_comment,
    }


@router.patch("/exhibitors/{exhibitor_id}/company")
def patch_company(
    exhibitor_id: int,
    body: CompanyProfileUpdate,
    user: Annotated[User, Depends(get_current_user)],
    db: Session = Depends(get_db),
) -> Dict[str, str]:
    ex = _get_exhibitor(db, exhibitor_id, user)
    if ex.section_company_locked or ex.company_status == "APPROVED":
        raise HTTPException(403, "Locked")
    cp = db.query(CompanyProfile).filter(CompanyProfile.exhibitor_id == exhibitor_id).first()
    if not cp:
        raise HTTPException(404)
    cp.company_name = body.company_name
    cp.website = body.website
    cp.description = body.description
    cp.logo_s3_key = body.logo_s3_key
    ex.company_status = "DRAFT"
    db.commit()
    return {"status": "ok"}


@router.post("/exhibitors/{exhibitor_id}/company/submit")
def submit_company(
    exhibitor_id: int,
    background_tasks: BackgroundTasks,
    user: Annotated[User, Depends(get_current_user)],
    db: Session = Depends(get_db),
) -> Dict[str, str]:
    ex = _get_exhibitor(db, exhibitor_id, user)
    if ex.section_company_locked:
        raise HTTPException(403, "Locked")
    ex.company_status = "UNDER_REVIEW"
    db.commit()
    ev = db.query(Event).filter(Event.id == ex.event_id).first()
    recipients = event_recipient_emails(db, ev)
    sub, text, html = notify_admin_description_submitted(ex.company_name, ev.name if ev else "")
    _dispatch_email(background_tasks, recipients, sub, text, html)
    return {"status": "ok"}


@router.get("/exhibitors/{exhibitor_id}/participants")
def list_participants(
    exhibitor_id: int,
    user: Annotated[User, Depends(get_current_user)],
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    ex = _get_exhibitor(db, exhibitor_id, user)
    quota = max(1, int((ex.area_m2 or 9) // 9))
    rows = db.query(Participant).filter(Participant.exhibitor_id == exhibitor_id).all()
    complimentary = sum(1 for r in rows if r.badge_type == "COMPLIMENTARY")
    additional = sum(1 for r in rows if r.badge_type == "ADDITIONAL")
    return {
        "quota_complimentary": quota,
        "participants": [
            {
                "id": p.id,
                "first_name": p.first_name,
                "last_name": p.last_name,
                "job_title": p.job_title,
                "email": p.email,
                "phone": p.phone,
                "badge_type": p.badge_type,
            }
            for p in rows
        ],
        "status": ex.participants_status,
        "locked": ex.section_participants_locked,
    }


@router.post("/exhibitors/{exhibitor_id}/participants")
def add_participant(
    exhibitor_id: int,
    body: ParticipantCreate,
    user: Annotated[User, Depends(get_current_user)],
    db: Session = Depends(get_db),
) -> dict[str, int]:
    ex = _get_exhibitor(db, exhibitor_id, user)
    if ex.section_participants_locked:
        raise HTTPException(403, "Locked")
    quota = max(1, int((ex.area_m2 or 9) // 9))
    current = db.query(Participant).filter(Participant.exhibitor_id == exhibitor_id).all()
    complimentary_count = sum(1 for r in current if r.badge_type == "COMPLIMENTARY")
    badge = "COMPLIMENTARY" if complimentary_count < quota else "ADDITIONAL"
    p = Participant(
        exhibitor_id=exhibitor_id,
        first_name=body.first_name,
        last_name=body.last_name,
        job_title=body.job_title,
        email=str(body.email),
        phone=body.phone,
        badge_type=badge,
    )
    db.add(p)
    db.commit()
    db.refresh(p)
    return {"id": p.id}


@router.delete("/participants/{participant_id}")
def delete_participant(
    participant_id: int,
    user: Annotated[User, Depends(get_current_user)],
    db: Session = Depends(get_db),
) -> Dict[str, str]:
    p = db.query(Participant).filter(Participant.id == participant_id).first()
    if not p:
        raise HTTPException(404)
    ex = _get_exhibitor(db, p.exhibitor_id, user)
    if ex.section_participants_locked:
        raise HTTPException(403, "Locked")
    db.delete(p)
    db.commit()
    return {"status": "ok"}


@router.post("/exhibitors/{exhibitor_id}/participants/submit")
def submit_participants(
    exhibitor_id: int,
    background_tasks: BackgroundTasks,
    user: Annotated[User, Depends(get_current_user)],
    db: Session = Depends(get_db),
) -> Dict[str, str]:
    ex = _get_exhibitor(db, exhibitor_id, user)
    if ex.section_participants_locked:
        raise HTTPException(403, "Locked")
    ex.participants_status = "SUBMITTED"
    db.commit()
    ev = db.query(Event).filter(Event.id == ex.event_id).first()
    recipients = event_recipient_emails(db, ev)
    if recipients:
        count = db.query(Participant).filter(Participant.exhibitor_id == exhibitor_id).count()
        sub, text, html = notify_admin_participants_submitted(ex.company_name, ev.name if ev else "", count)
        _dispatch_email(background_tasks, recipients, sub, text, html)
    return {"status": "ok"}


@router.get("/shop/catalog")
def shop_catalog(
    user: Annotated[User, Depends(get_current_user)],
) -> Dict[str, Any]:
    return {"discount_percent": SHOP_DISCOUNT_PERCENT, "categories": CATALOG}


@router.post("/exhibitors/{exhibitor_id}/equipment")
def submit_equipment(
    exhibitor_id: int,
    body: EquipmentOrderCreate,
    background_tasks: BackgroundTasks,
    user: Annotated[User, Depends(get_current_user)],
    db: Session = Depends(get_db),
) -> dict[str, int]:
    ex = _get_exhibitor(db, exhibitor_id, user)
    ev = _event(db, ex.event_id)
    if not body.items:
        raise HTTPException(400, "Order is empty")
    order = EquipmentOrder(exhibitor_id=exhibitor_id, notes=body.notes)
    db.add(order)
    db.flush()
    for it in body.items:
        # Name and price come from the server-side catalog, never from the client.
        cat_item = get_item(it.sku)
        if cat_item is None:
            raise HTTPException(400, f"Unknown catalog item: {it.sku}")
        if it.quantity < 1 or it.quantity > 999:
            raise HTTPException(400, "Quantity must be between 1 and 999")
        db.add(
            EquipmentLineItem(
                order_id=order.id,
                sku=it.sku,
                name=cat_item["name"],
                quantity=it.quantity,
                unit_price=cat_item["price"],
            )
        )
    db.commit()
    db.refresh(order)

    lines = []
    discounted_total = 0.0
    has_quote_only = False
    for it in body.items:
        cat_item = get_item(it.sku)
        unit_price = cat_item["price"]
        discounted_unit_price = apply_discount(unit_price)
        if discounted_unit_price is None:
            has_quote_only = True
            line_total = None
        else:
            line_total = round(discounted_unit_price * it.quantity, 2)
            discounted_total += line_total
        lines.append({
            "name": cat_item["name"],
            "quantity": it.quantity,
            "unit_price": unit_price,
            "discounted_unit_price": discounted_unit_price,
            "line_total": line_total,
        })
    recipients = event_recipient_emails(db, ev)
    sub, text, html = notify_admin_equipment(
        ex.company_name, ev.name, lines, SHOP_DISCOUNT_PERCENT, discounted_total, has_quote_only,
    )
    _dispatch_email(background_tasks, recipients, sub, text, html)
    return {"order_id": order.id}


@router.get("/exhibitors/{exhibitor_id}/equipment-orders")
def list_my_equipment_orders(
    exhibitor_id: int,
    user: Annotated[User, Depends(get_current_user)],
    db: Session = Depends(get_db),
) -> List[Dict[str, Any]]:
    """Order history for the current exhibitor — status stays in sync with the
    admin Orders view since both read the same EquipmentOrder.status column."""
    ex = _get_exhibitor(db, exhibitor_id, user)
    orders = (
        db.query(EquipmentOrder)
        .filter(EquipmentOrder.exhibitor_id == exhibitor_id)
        .order_by(EquipmentOrder.created_at.desc())
        .all()
    )
    result = []
    for order in orders:
        items = []
        discounted_total = 0.0
        has_quote_only = False
        for li in order.line_items:
            discounted_unit_price = apply_discount(li.unit_price)
            line_total = None
            if discounted_unit_price is None:
                has_quote_only = True
            else:
                line_total = round(discounted_unit_price * li.quantity, 2)
                discounted_total += line_total
            items.append({
                "sku": li.sku,
                "name": li.name,
                "quantity": li.quantity,
                "unit_price": li.unit_price,
                "discounted_unit_price": discounted_unit_price,
                "line_total": line_total,
            })
        result.append({
            "id": order.id,
            "status": order.status,
            "notes": order.notes,
            "created_at": order.created_at.isoformat(),
            "items": items,
            "discounted_total": discounted_total,
            "has_quote_only": has_quote_only,
        })
    return result


@router.post("/exhibitors/{exhibitor_id}/change-request")
def change_request(
    exhibitor_id: int,
    body: ChangeRequestBody,
    background_tasks: BackgroundTasks,
    user: Annotated[User, Depends(get_current_user)],
    db: Session = Depends(get_db),
) -> dict[str, int]:
    ex = _get_exhibitor(db, exhibitor_id, user)
    cr = ChangeRequest(exhibitor_id=exhibitor_id, section=body.section, message=body.message)
    db.add(cr)
    db.commit()
    db.refresh(cr)

    ev = db.query(Event).filter(Event.id == ex.event_id).first()
    recipients = event_recipient_emails(db, ev)
    sub, text, html = notify_admin_change_request(ex.company_name, body.section, body.message or "")
    _dispatch_email(background_tasks, recipients, sub, text, html)
    return {"id": cr.id}


def _stand_inventory_ids(ex: Exhibitor, ev: Event) -> set[str]:
    if ex.stand_inventory_id:
        return {ex.stand_inventory_id}
    return {
        str(item.get("id"))
        for item in ev.stand_inventory or []
        if item.get("package") == ex.stand_package
        and item.get("configuration") == ex.stand_configuration
        and float(item.get("area_m2", 0)) == float(ex.area_m2)
    }


@router.get("/me/exhibitor/technical-requirements")
def current_technical_requirements(
    user: Annotated[User, Depends(get_current_user)],
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    ex = db.query(Exhibitor).filter(Exhibitor.user_id == user.id).order_by(Exhibitor.id).first()
    if not ex:
        raise HTTPException(404, "No exhibitor profile found")
    ev = _event(db, ex.event_id)
    inventory_ids = _stand_inventory_ids(ex, ev)
    documents = db.query(EventDocument).filter(
        EventDocument.event_id == ex.event_id,
        EventDocument.doc_type == "technical_requirements",
    ).order_by(EventDocument.created_at.desc(), EventDocument.id.desc()).all()
    document = next((d for d in documents if d.stand_inventory_id in inventory_ids), None)
    if not document:
        document = next((d for d in documents if d.stand_inventory_id is None), None)
    return {
        "title": document.title if document else None,
        "filename": document.original_filename if document else None,
        "download_url": storage.presign_get(document.s3_key) if document else None,
    }


@router.get("/events/{event_id}/documents")
def list_documents(
    event_id: int,
    user: Annotated[User, Depends(get_current_user)],
    db: Session = Depends(get_db),
) -> List[Dict[str, Any]]:
    ex_rows = db.query(Exhibitor).filter(Exhibitor.user_id == user.id, Exhibitor.event_id == event_id).all()
    if not is_staff(user.role) and not ex_rows:
        raise HTTPException(403, "Forbidden")
    allowed_inventory_ids: set[str] = set()
    if not is_staff(user.role):
        ev = _event(db, event_id)
        for profile in ex_rows:
            allowed_inventory_ids.update(_stand_inventory_ids(profile, ev))
    docs = db.query(EventDocument).filter(EventDocument.event_id == event_id).order_by(EventDocument.created_at, EventDocument.id).all()
    return [
        {
            "id": d.id,
            "doc_type": d.doc_type,
            "title": d.title,
            "s3_key": d.s3_key,
            "original_filename": d.original_filename,
            "stand_inventory_id": d.stand_inventory_id,
            "version_label": d.version_label,
            "download_url": storage.presign_get(d.s3_key),
        }
        for d in docs
        if is_staff(user.role)
        or d.doc_type != "technical_requirements"
        or d.stand_inventory_id is None
        or d.stand_inventory_id in allowed_inventory_ids
    ]


@router.get("/faq")
def list_faq(event_id: Optional[int] = None, db: Session = Depends(get_db)) -> List[Dict[str, Any]]:
    q = db.query(FaqItem)
    if event_id is not None:
        q = q.filter(or_(FaqItem.event_id == event_id, FaqItem.event_id.is_(None)))
    return [
        {"id": f.id, "question": f.question, "answer": f.answer}
        for f in q.order_by(FaqItem.sort_order).all()
    ]
