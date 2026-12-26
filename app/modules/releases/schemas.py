"""Pydantic schemas for App Releases / What's New."""

import json
from datetime import date, datetime

from pydantic import BaseModel, ConfigDict, Field


class AppReleaseResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    version: str
    title: str
    release_date: date
    release_type: str
    summary: str
    highlights: list[str] = Field(default_factory=list)
    target_audience: str
    is_published: bool
    apk_download_url: str | None = None
    created_at: datetime
    updated_at: datetime

    @classmethod
    def from_orm_model(cls, record) -> "AppReleaseResponse":
        highlights = []
        if record.highlights_json:
            try:
                parsed = json.loads(record.highlights_json)
                if isinstance(parsed, list):
                    highlights = parsed
            except Exception:
                highlights = [record.highlights_json]

        return cls(
            id=record.id,
            version=record.version,
            title=record.title,
            release_date=record.release_date,
            release_type=record.release_type,
            summary=record.summary,
            highlights=highlights,
            target_audience=record.target_audience,
            is_published=record.is_published,
            apk_download_url=record.apk_download_url,
            created_at=record.created_at,
            updated_at=record.updated_at,
        )


class AppReleaseListResponse(BaseModel):
    items: list[AppReleaseResponse]
    total: int
    page: int
    page_size: int
    total_pages: int
