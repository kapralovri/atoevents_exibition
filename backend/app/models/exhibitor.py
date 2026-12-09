from datetime import datetime
from typing import Optional, List

from sqlalchemy import Boolean, DateTime, Float, ForeignKey, String, Text, func
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.models.base import Base


class Exhibitor(Base):
    __tablename__ = "exhibitors"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    event_id: Mapped[int] = mapped_column(ForeignKey("events.id", ondelete="CASCADE"))
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))

    company_name: Mapped[str] = mapped_column(String(512))
    stand_package: Mapped[str] = mapped_column(String(32))  # SHELL_ONLY, SYSTEM, BESPOKE
    stand_configuration: Mapped[str] = mapped_column(String(32))  # LINEAR, ANGULAR, PENINSULA, ISLAND
    area_m2: Mapped[float] = mapped_column(Float)
    # References an item id in events.stand_inventory; null for legacy exhibitors
    stand_inventory_id: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)

    glass_panel_notes: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    tv_location: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)

    manual_acknowledged_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    manual_defer_until_next_login: Mapped[bool] = mapped_column(Boolean, default=False)
    gdpr_consent_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)

    graphics_status: Mapped[str] = mapped_column(String(32), default="NOT_UPLOADED")
    company_status: Mapped[str] = mapped_column(String(32), default="DRAFT")
    participants_status: Mapped[str] = mapped_column(String(32), default="NOT_SUBMITTED")

    # Optional task: exhibitor may link a company video, or dismiss it as not required.
    # NOT_STARTED | SUBMITTED | NOT_REQUIRED — never blocks overall completion.
    company_video_status: Mapped[str] = mapped_column(String(32), default="NOT_STARTED")
    company_video_url: Mapped[Optional[str]] = mapped_column(String(1024), nullable=True)

    graphics_admin_comment: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    company_admin_comment: Mapped[Optional[str]] = mapped_column(Text, nullable=True)

    # Final stand visualization PDF attached by admin after graphics review.
    # The exhibitor sees this document inline before digitally signing.
    final_stand_pdf_s3_key: Mapped[Optional[str]] = mapped_column(String(512), nullable=True)
    final_stand_pdf_filename: Mapped[Optional[str]] = mapped_column(String(512), nullable=True)
    final_stand_pdf_uploaded_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    final_stand_signature_s3_key: Mapped[Optional[str]] = mapped_column(String(512), nullable=True)
    final_stand_signature_name: Mapped[Optional[str]] = mapped_column(String(256), nullable=True)
    final_stand_signed_by_user_id: Mapped[Optional[int]] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    final_stand_signed_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    final_stand_signed_pdf_s3_key: Mapped[Optional[str]] = mapped_column(String(512), nullable=True)

    section_graphics_locked: Mapped[bool] = mapped_column(Boolean, default=False)
    section_company_locked: Mapped[bool] = mapped_column(Boolean, default=False)
    section_participants_locked: Mapped[bool] = mapped_column(Boolean, default=False)
    fully_locked: Mapped[bool] = mapped_column(Boolean, default=False)

    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    event: Mapped["Event"] = relationship("Event", back_populates="exhibitors")
    user: Mapped["User"] = relationship("User", back_populates="exhibitor_profiles", foreign_keys=[user_id])
    graphic_uploads: Mapped[List["GraphicUpload"]] = relationship(
        "GraphicUpload", back_populates="exhibitor", cascade="all, delete-orphan"
    )
    company_profile: Mapped[Optional["CompanyProfile"]] = relationship(
        "CompanyProfile", back_populates="exhibitor", uselist=False, cascade="all, delete-orphan"
    )
    participants: Mapped[List["Participant"]] = relationship(
        "Participant", back_populates="exhibitor", cascade="all, delete-orphan"
    )
    equipment_orders: Mapped[List["EquipmentOrder"]] = relationship(
        "EquipmentOrder", back_populates="exhibitor", cascade="all, delete-orphan"
    )
