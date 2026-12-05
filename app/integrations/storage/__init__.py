"""StorageProvider factory and interface exports."""

from functools import lru_cache

from app.core.config import get_settings
from app.integrations.storage.base import StorageProvider
from app.integrations.storage.local import LocalStorageProvider


@lru_cache
def get_storage_provider() -> StorageProvider:
    """Return configured storage provider singleton."""
    settings = get_settings()
    if settings.STORAGE_PROVIDER == "local":
        return LocalStorageProvider(base_path=settings.LOCAL_STORAGE_PATH)
    # Future Azure / S3 providers can be added here
    return LocalStorageProvider(base_path=settings.LOCAL_STORAGE_PATH)


__all__ = ["StorageProvider", "LocalStorageProvider", "get_storage_provider"]
