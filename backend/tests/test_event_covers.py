"""事件封面通过事件编号读取；图片根目录可配置且不可越界。"""

import json

from fastapi import HTTPException
from fastapi.testclient import TestClient
import pytest

from backend.app.database import get_db
from backend.app.main import app
from backend.app.routers import events


class FakeCoverDb:
    image_path: str | None = None
    found = True

    def execute(self, _statement):
        return self

    def first(self):
        return (self.image_path,) if self.found else None


def test_event_cover_serves_configured_image_and_rejects_unsafe_paths(tmp_path, monkeypatch):
    images = tmp_path / "images"
    images.mkdir()
    cover = images / "cover.jpg"
    cover.write_bytes(b"\xff\xd8\xff\xd9")
    monkeypatch.setenv("NEWS_IMAGE_ROOT", str(tmp_path))
    db = FakeCoverDb()
    app.dependency_overrides[get_db] = lambda: db
    try:
        with TestClient(app) as client:
            db.image_path = "images/cover.jpg"
            response = client.get("/events/evt_001/cover")
            assert response.status_code == 200
            assert response.content == cover.read_bytes()
            assert response.headers["content-type"] == "image/jpeg"
            assert response.headers["cache-control"] == "public, max-age=3600"

            for image_path in (None, "images/missing.jpg", "images/../secret.jpg", str(cover)):
                db.image_path = image_path
                assert client.get("/events/evt_001/cover").status_code == 404
    finally:
        app.dependency_overrides.pop(get_db, None)


def test_default_cover_uses_project_manifest_even_without_legacy_db_image_path(tmp_path, monkeypatch):
    project = tmp_path / "checkout"
    cover_root = project / "data" / "news_covers"
    (cover_root / "images").mkdir(parents=True)
    original = cover_root / "images" / "evt_076.webp"
    original.write_bytes(b"original news illustration")
    (cover_root / "manifest.json").write_text(json.dumps({"events": {
        "evt_076": {"status": "available", "image_path": "images/evt_076.webp"}
    }}), encoding="utf-8")
    monkeypatch.delenv("NEWS_IMAGE_ROOT", raising=False)
    monkeypatch.setattr(events, "PROJECT_ROOT", project)
    db = FakeCoverDb()
    db.image_path = None
    app.dependency_overrides[get_db] = lambda: db
    try:
        with TestClient(app) as client:
            response = client.get("/events/evt_076/cover")
            assert response.status_code == 200
            assert response.content == original.read_bytes()
            assert response.headers["content-type"] == "image/webp"
            db.found = False
            assert client.get("/events/evt_076/cover").status_code == 404
    finally:
        app.dependency_overrides.pop(get_db, None)


def test_explicit_cover_root_does_not_fall_back_to_project_assets(tmp_path, monkeypatch):
    project = tmp_path / "checkout"
    archived_images = project / "data" / "news_covers" / "images"
    archived_images.mkdir(parents=True)
    (archived_images / "original.jpg").write_bytes(b"archived illustration")
    monkeypatch.setattr(events, "PROJECT_ROOT", project)
    monkeypatch.setenv("NEWS_IMAGE_ROOT", str(tmp_path / "explicit-root"))
    with pytest.raises(HTTPException) as error:
        events._event_cover_file("images/original.jpg")
    assert error.value.status_code == 404


@pytest.mark.parametrize("image_path", ["../outside.jpg", "images/../outside.jpg", "/outside.jpg", "images/no.svg", None, 123])
def test_manifest_cannot_select_unsafe_paths(tmp_path, monkeypatch, image_path):
    (tmp_path / "manifest.json").write_text(json.dumps({"events": {
        "evt_001": {"status": "available", "image_path": image_path}
    }}), encoding="utf-8")
    monkeypatch.setenv("NEWS_IMAGE_ROOT", str(tmp_path))
    with pytest.raises(HTTPException) as error:
        events._event_cover_file(None, event_id="evt_001")
    assert error.value.status_code == 404


def test_broken_manifest_reports_configuration_error(tmp_path, monkeypatch):
    (tmp_path / "manifest.json").write_text("broken JSON", encoding="utf-8")
    monkeypatch.setenv("NEWS_IMAGE_ROOT", str(tmp_path))
    with pytest.raises(HTTPException) as error:
        events._event_cover_file(None, event_id="evt_001")
    assert error.value.status_code == 500
