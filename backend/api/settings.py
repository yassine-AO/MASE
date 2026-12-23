"""Local API configuration."""

import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv


@dataclass(frozen=True)
class Settings:
    database_url: str | None = None
    frontend_url: str = "http://localhost:5173"
    upload_dir: Path = Path("uploads")
    max_upload_bytes: int = 10 * 1024 * 1024

    def __post_init__(self) -> None:
        if self.max_upload_bytes <= 0:
            raise ValueError("MASE_MAX_UPLOAD_BYTES must be positive.")

    @classmethod
    def from_env(cls) -> "Settings":
        load_dotenv()
        return cls(
            database_url=os.getenv("DATABASE_URL") or None,
            frontend_url=os.getenv("FRONTEND_URL", "http://localhost:5173"),
            upload_dir=Path(os.getenv("MASE_UPLOAD_DIR", "uploads")),
            max_upload_bytes=int(os.getenv("MASE_MAX_UPLOAD_BYTES", str(10 * 1024 * 1024))),
        )
