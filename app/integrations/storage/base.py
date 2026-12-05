"""Abstract StorageProvider interface."""

from abc import ABC, abstractmethod


class StorageProvider(ABC):
    """Abstract file storage provider interface."""

    @abstractmethod
    def save(self, content: bytes, destination_path: str, mime_type: str) -> str:
        """Save file bytes to storage and return the relative path / key."""
        pass

    @abstractmethod
    def get(self, file_path: str) -> bytes:
        """Retrieve file bytes by file_path / key."""
        pass

    @abstractmethod
    def delete(self, file_path: str) -> bool:
        """Delete file from storage."""
        pass

    @abstractmethod
    def exists(self, file_path: str) -> bool:
        """Check if file exists in storage."""
        pass
