from typing import Any, Dict

from sqlalchemy.orm import Session

from app.models.exhibitor import Exhibitor
from app.models.user import User
from app.services import storage


def reset_final_signature(ex: Exhibitor) -> None:
    ex.final_stand_signature_s3_key = None
    ex.final_stand_signature_name = None
    ex.final_stand_signed_by_user_id = None
    ex.final_stand_signed_at = None
    ex.final_stand_signed_pdf_s3_key = None


def final_stand_data(db: Session, ex: Exhibitor) -> Dict[str, Any]:
    signer = (
        db.query(User).filter(User.id == ex.final_stand_signed_by_user_id).first()
        if ex.final_stand_signed_by_user_id
        else None
    )
    return {
        "url": storage.presign_get(ex.final_stand_pdf_s3_key) if ex.final_stand_pdf_s3_key else None,
        "filename": ex.final_stand_pdf_filename,
        "uploaded_at": ex.final_stand_pdf_uploaded_at.isoformat() if ex.final_stand_pdf_uploaded_at else None,
        "signature_url": storage.presign_get(ex.final_stand_signature_s3_key) if ex.final_stand_signature_s3_key else None,
        "signature_name": ex.final_stand_signature_name,
        "signed_at": ex.final_stand_signed_at.isoformat() if ex.final_stand_signed_at else None,
        "signed_by_email": signer.email if signer else None,
        "signed_pdf_url": storage.presign_get(ex.final_stand_signed_pdf_s3_key) if ex.final_stand_signed_pdf_s3_key else None,
    }
