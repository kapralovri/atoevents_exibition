from typing import Optional, List, Dict
from pydantic import BaseModel, EmailStr, Field, HttpUrl, field_validator


def _validate_website(v: str) -> str:
    """Allow empty string or safe http(s) URL. Reject javascript:, data:, etc."""
    if v is None:
        return ""
    s = str(v).strip()
    if s == "":
        return ""
    low = s.lower()
    # Explicitly reject dangerous schemes
    if low.startswith(("javascript:", "data:", "vbscript:", "file:")):
        raise ValueError("Unsafe URL scheme")
    # Require http/https prefix for anything non-empty
    if not low.startswith(("http://", "https://")):
        raise ValueError("Website must start with http:// or https://")
    if len(s) > 2048:
        raise ValueError("URL too long")
    return s


class ManualAckRequest(BaseModel):
    acknowledged: bool = True


class GdprConsentRequest(BaseModel):
    consent: bool = True


class CompanyProfileUpdate(BaseModel):
    company_name: str = Field(..., max_length=512)
    website: str = ""
    description: str = Field(..., max_length=1000)
    logo_s3_key: Optional[str] = None

    @field_validator("website", mode="before")
    @classmethod
    def _website_safe(cls, v):
        return _validate_website(v)


class CompanyVideoBody(BaseModel):
    url: str = Field(..., min_length=1)

    @field_validator("url")
    @classmethod
    def _url_safe(cls, v):
        safe = _validate_website(v)
        if not safe:
            raise ValueError("URL is required")
        return safe


class ParticipantCreate(BaseModel):
    company: str = ""
    first_name: str
    last_name: str
    job_title: str
    email: EmailStr
    phone: Optional[str] = None


class EquipmentLineIn(BaseModel):
    sku: str
    name: str
    quantity: int = 1
    unit_price: Optional[float] = None


class EquipmentOrderCreate(BaseModel):
    items: List[EquipmentLineIn]
    notes: Optional[str] = None


class PresignUploadBody(BaseModel):
    exhibitor_id: int
    slot_key: str
    filename: str
    content_type: str = "image/tiff"
    file_size: int


class CompleteUploadBody(BaseModel):
    exhibitor_id: int
    slot_key: str
    s3_key: str
    original_filename: str


class MultipartInitBody(BaseModel):
    exhibitor_id: int
    slot_key: str
    filename: str
    content_type: str = "image/tiff"


class MultipartCompleteBody(BaseModel):
    exhibitor_id: int
    slot_key: str
    s3_key: str
    upload_id: str
    parts: List[Dict]  # {PartNumber, ETag}
    original_filename: str


class GraphicApproveBody(BaseModel):
    signature_accepted: bool = True
    signature_name: str = Field(min_length=2, max_length=256)
    signature_data_url: str = Field(min_length=32, max_length=3_000_000)


class ChangeRequestBody(BaseModel):
    section: str
    message: Optional[str] = None


class AdminStatusBody(BaseModel):
    graphics_status: Optional[str] = None
    company_status: Optional[str] = None
    participants_status: Optional[str] = None
    comment: Optional[str] = None
