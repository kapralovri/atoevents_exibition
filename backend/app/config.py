from typing import Optional, List
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    database_url: str = "postgresql+psycopg://exhibitor:exhibitor_secret@localhost:5432/exhibitor_portal"
    secret_key: str = "change-me"
    jwt_algorithm: str = "HS256"
    access_token_expire_minutes: int = 60
    refresh_token_expire_days: int = 7

    s3_endpoint_url: str = "http://localhost:9000"
    s3_public_endpoint_url: Optional[str] = None
    s3_bucket: str = "exhibitor-uploads"
    s3_access_key: str = "minioadmin"
    s3_secret_key: str = "minioadmin_secret"
    s3_region: str = "us-east-1"

    cors_origins: str = "http://localhost:3000"
    frontend_url: str = "http://localhost:3000"

    smtp_host: str = ""
    smtp_port: int = 587
    smtp_user: str = ""
    smtp_password: str = ""
    smtp_from: str = "noreply@atocomm.eu"
    admin_notify_email: str = "admin@atocomm.eu"

    max_upload_bytes: int = 2000 * 1024 * 1024
    preview_max_bytes: int = 1024 * 1024
    # Graphics processing memory guards (see services/graphics_validation.py)
    preview_max_side_px: int = 4096           # long side of generated previews
    graphics_max_pixels: int = 300_000_000    # hard cap on decoded raster size
    graphics_lock_timeout_seconds: float = 120.0  # wait for the processing slot

    # Rate limiting (in-memory, per worker process)
    rate_limit_enabled: bool = True
    rate_limit_per_minute: int = 300          # global, per client IP
    login_rate_limit_per_minute: int = 10     # POST /auth/login, per client IP
    login_max_failures: int = 5               # per email, then lockout
    login_failure_window_minutes: int = 15
    login_lockout_minutes: int = 15

    @property
    def cors_origins_list(self) -> List[str]:
        return [o.strip() for o in self.cors_origins.split(",") if o.strip()]


settings = Settings()
