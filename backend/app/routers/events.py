import os
import re
import json
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import FileResponse
from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from backend.app.database import PROJECT_ROOT, get_db
from backend.app.models import Event, News
from backend.app.schemas import EventResponse, EventNewsResponse

router = APIRouter(prefix="/events", tags=["events"])

_COVER_PATH = re.compile(r"images/[A-Za-z0-9_-]+\.(?:jpg|jpeg|png|avif|webp|gif)\Z", re.IGNORECASE)
_COVER_MIME = {".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png", ".avif": "image/avif", ".webp": "image/webp", ".gif": "image/gif"}


def _event_cover_file(image_path: str | None, *, event_id: str | None = None) -> Path:
    configured_root = os.getenv("NEWS_IMAGE_ROOT")
    root = (Path(configured_root).expanduser() if configured_root else PROJECT_ROOT / "data" / "news_covers").resolve()
    manifest_path = root / "manifest.json"
    if event_id and manifest_path.is_file():
        try:
            entry = json.loads(manifest_path.read_text(encoding="utf-8"))["events"].get(event_id, {})
            if entry.get("status") == "available":
                image_path = entry.get("image_path")
        except (OSError, ValueError, KeyError, TypeError, AttributeError) as error:
            raise HTTPException(status_code=500, detail="事件配图索引不可用") from error
    if not isinstance(image_path, str) or not _COVER_PATH.fullmatch(image_path):
        raise HTTPException(status_code=404, detail="事件配图不存在")
    image = (root / image_path).resolve()
    if image.is_relative_to(root) and image.is_file():
        return image
    raise HTTPException(status_code=404, detail="事件配图不存在")


@router.get("", response_model=list[EventResponse])
def get_events(db: Session = Depends(get_db)):
    # Reporting dates determine list order, not an inferred occurrence time.
    return db.scalars(select(Event).order_by(Event.publish_date_min.asc().nulls_last(), Event.event_id)).all()


@router.get("/{event_id}/cover", response_class=FileResponse)
def get_event_cover(event_id: str, db: Session = Depends(get_db)):
    event = db.execute(select(Event.image_path).where(Event.event_id == event_id)).first()
    if event is None:
        raise HTTPException(status_code=404, detail="事件不存在")
    image = _event_cover_file(event[0], event_id=event_id)
    return FileResponse(
        image,
        media_type=_COVER_MIME[image.suffix.lower()],
        headers={"Cache-Control": "public, max-age=3600"},
    )


@router.get("/{event_id}/news", response_model=list[EventNewsResponse])
def get_event_news(event_id: str, db: Session = Depends(get_db)):
    event = db.scalar(select(Event).where(Event.event_id == event_id))
    if event is None:
        raise HTTPException(status_code=404, detail="事件不存在")
    # A single original may be cited by several vessel-focused events without duplicating it.
    return db.scalars(select(News).where(or_(News.event_id == event.id, News.story_id.in_(event.story_ids or [])))
                      .order_by(News.publish_date, News.story_id)).all()
