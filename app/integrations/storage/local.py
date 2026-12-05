"""Local filesystem storage provider implementation."""

from pathlib import Path

from app.core.logging import get_logger
from app.integrations.storage.base import StorageProvider

logger = get_logger(__name__)


class LocalStorageProvider(StorageProvider):
    """Stores files on the local filesystem."""

    def __init__(self, base_path: str = "./storage") -> None:
        self.base_dir = Path(base_path).resolve()
        self.base_dir.mkdir(parents=True, exist_ok=True)

    def save(self, content: bytes, destination_path: str, mime_type: str) -> str:
        """Save file bytes to local directory and return normalized relative path."""
        # Sanitize path to avoid traversal attacks
        clean_rel_path = destination_path.strip().lstrip("/\\")
        target_path = (self.base_dir / clean_rel_path).resolve()

        # Prevent directory traversal outside base_dir
        if not str(target_path).startswith(str(self.base_dir)):
            raise ValueError("Target path must be within base storage directory")

        target_path.parent.mkdir(parents=True, exist_ok=True)
        target_path.write_bytes(content)
        logger.info("Saved file locally at %s", target_path)
        return clean_rel_path.replace("\\", "/")

    def get(self, file_path: str) -> bytes:
        """Read file bytes from local disk."""
        clean_rel_path = file_path.strip().lstrip("/\\")
        target_path = (self.base_dir / clean_rel_path).resolve()

        if not str(target_path).startswith(str(self.base_dir)) or not target_path.exists():
            raise FileNotFoundError(f"File not found: {file_path}")

        return target_path.read_bytes()

    def delete(self, file_path: str) -> bool:
        """Delete local file if it exists."""
        clean_rel_path = file_path.strip().lstrip("/\\")
        target_path = (self.base_dir / clean_rel_path).resolve()

        if str(target_path).startswith(str(self.base_dir)) and target_path.exists():
            target_path.unlink()
            logger.info("Deleted local file %s", target_path)
            return True
        return False

    def exists(self, file_path: str) -> bool:
        """Check if local file exists."""
        clean_rel_path = file_path.strip().lstrip("/\\")
        target_path = (self.base_dir / clean_rel_path).resolve()
        return str(target_path).startswith(str(self.base_dir)) and target_path.is_file()
