"""Restore article illustrations from a read-only inventory; never writes the database.

Run with a local Python that already provides requests and Pillow. Downloads keep
their original bytes; the decoded image format determines the filename suffix.
"""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
import hashlib
import html
from html.parser import HTMLParser
import io
import json
from pathlib import Path
import re
from urllib.parse import urljoin, urlparse

from PIL import Image
import requests

ROOT = Path(__file__).resolve().parents[1]
ARCHIVE = ROOT / "_analysis_chinanews/chinanews_霍尔木兹_20260223-20260303"
FORMATS = {"JPEG": ("jpg", "image/jpeg"), "PNG": ("png", "image/png"),
           "WEBP": ("webp", "image/webp"), "AVIF": ("avif", "image/avif"),
           "GIF": ("gif", "image/gif")}
HEADERS = {"User-Agent": "Mozilla/5.0", "Accept": "image/jpeg,image/png,image/webp,*/*;q=0.8"}
MAX_BYTES = 15 * 1024 * 1024


class ArticleImages(HTMLParser):
    def __init__(self):
        super().__init__()
        self.images = []

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "meta" and (attrs.get("property") or attrs.get("name", "")).lower() in {
            "og:image", "og:image:url", "twitter:image", "twitter:image:src"
        } and attrs.get("content"):
            self.images.append(attrs["content"])
        if tag == "video" and attrs.get("poster"):
            self.images.append(attrs["poster"])

    def handle_comment(self, data):
        # These two original CNS video pages expose their editorial thumbnail
        # in the video-search metadata comment, not in an og:image element.
        self.images.extend(re.findall(r"https://image\.chinanews\.com/cspimp/[^\s<>]+\.(?:jpg|jpeg|png)", data, re.I))


def fetch(url, *, article=False, referer=None):
    if urlparse(url).scheme not in {"http", "https"}:
        raise ValueError("unsupported URL scheme")
    headers = dict(HEADERS)
    if article:
        headers["Accept"] = "text/html,application/xhtml+xml"
    if referer:
        headers["Referer"] = referer
    with requests.get(url, headers=headers, timeout=(8, 20), stream=True) as response:
        response.raise_for_status()
        body = bytearray()
        for chunk in response.iter_content(65536):
            body.extend(chunk)
            if len(body) > MAX_BYTES:
                raise ValueError("resource exceeds 15 MiB")
        return bytes(body), response.url, response.encoding or "utf-8"


def decoded(data):
    with Image.open(io.BytesIO(data)) as image:
        image.load()
        if image.format not in FORMATS or min(image.size) < 80:
            raise ValueError("unsupported image or thumbnail smaller than 80 pixels")
        return FORMATS[image.format], image.size


def restore(event, destination, previous):
    event_id = event["event_id"]
    if not re.fullmatch(r"[A-Za-z0-9_-]+", event_id):
        raise ValueError("invalid event identifier")
    record = {"title": event["title"], "original_image_path": event.get("image_path"),
              "original_image_url": event.get("image_url"),
              "article_urls": list(dict.fromkeys(n["url"] for n in event["news"] if n.get("url"))),
              "status": "missing", "image_path": None, "attempts": []}
    if event.get("editorial_review"):
        record["editorial_review"] = event["editorial_review"]
    if event.get("image_note"):
        record["image_note"] = event["image_note"]
    old = previous.get(event_id, {})
    if old.get("status") == "available" and re.fullmatch(r"images/[A-Za-z0-9_-]+\.(jpg|jpeg|png|webp|avif|gif)", old.get("image_path", "")):
        path = destination / old["image_path"]
        if path.is_file() and hashlib.sha256(path.read_bytes()).hexdigest() == old.get("sha256"):
            return event_id, old

    def save(data, source_kind, image_url, source_article=None):
        (suffix, mime), (width, height) = decoded(data)
        relative = f"images/{event_id}.{suffix}"
        (destination / relative).write_bytes(data)
        record.update(status="available", image_path=relative, source_kind=source_kind,
                      source_image_url=image_url, source_article_url=source_article,
                      mime_type=mime, width=width, height=height,
                      sha256=hashlib.sha256(data).hexdigest(), byte_length=len(data),
                      retrieved_at=datetime.now(timezone.utc).isoformat())
        approved = next((item for item in event.get("recovery_images", [])
                         if item["image_url"] == image_url), None)
        if approved and approved.get("caption"):
            record["image_note"] = approved["caption"]

    original_path = event.get("image_path") or ""
    if re.fullmatch(r"images/[A-Za-z0-9_-]+\.(jpg|jpeg|png|avif)", original_path):
        archived = ARCHIVE / original_path
        if archived.is_file() and not event.get("reject_original_image"):
            save(archived.read_bytes(), "archived_original", event.get("image_url"))
            record["archive_path"] = archived.relative_to(ROOT).as_posix()
            return event_id, record

    candidates = []
    if event.get("image_url") and not event.get("reject_original_image"):
        candidates.append((event["image_url"], "original_image_url", None))
    # An unavailable event cover may use an illustration from an explicitly
    # linked report, with that change recorded rather than changing DB mappings.
    if event.get("image_url", "") and urlparse(event["image_url"]).netloc == "imgengine.khaleejtimes.com":
        # Same asset path on the publisher's public storage CDN. Keep this
        # provenance distinct from an exact recovery of the transformed URL.
        path = urlparse(event["image_url"]).path
        candidates.append(("https://media.assettype.com" + path, "original_cdn_asset", None))
    candidates.extend((n["image_url"], "linked_news_image", n["url"])
                      for n in event["news"] if n.get("image_url") and not event.get("reject_original_image"))
    candidates.extend((n["image_url"], n["source_kind"], n["article_url"])
                      for n in event.get("recovery_images", []))
    visited = set()

    def try_image(url, kind, article):
        if not url or url in visited:
            return False
        visited.add(url)
        try:
            data, final_url, _ = fetch(url, referer=article)
            save(data, kind, final_url, article)
            return True
        except Exception as error:
            record["attempts"].append({"url": url, "result": str(error)[:350]})
            return False

    for url, kind, article in candidates:
        if try_image(url, kind, article):
            return event_id, record
    for article in record["article_urls"]:
        try:
            body, final_url, encoding = fetch(article, article=True)
            parser = ArticleImages()
            parser.feed(body.decode(encoding, errors="replace"))
            for image in parser.images:
                if try_image(urljoin(final_url, image), "article_metadata", final_url):
                    return event_id, record
        except Exception as error:
            record["attempts"].append({"url": article, "result": str(error)[:350]})
    return event_id, record


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--inventory", type=Path, default=ROOT / "data/news_covers/source_inventory.json")
    parser.add_argument("--workers", type=int, default=6)
    parser.add_argument("--refresh", nargs="*", default=[])
    args = parser.parse_args()
    inventory = json.loads(args.inventory.read_text(encoding="utf-8"))
    destination = ROOT / "data/news_covers"
    (destination / "images").mkdir(parents=True, exist_ok=True)
    manifest_path = destination / "manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8")) if manifest_path.exists() else {"version": 1, "events": {}}
    previous = dict(manifest["events"])
    for event_id in args.refresh:
        previous.pop(event_id, None)
    with ThreadPoolExecutor(max_workers=args.workers) as pool:
        tasks = [pool.submit(restore, event, destination, previous) for event in inventory]
        for task in as_completed(tasks):
            event_id, result = task.result()
            manifest["events"][event_id] = result
            manifest["updated_at"] = datetime.now(timezone.utc).isoformat()
            manifest["events"] = dict(sorted(manifest["events"].items()))
            temporary = manifest_path.with_suffix(".json.tmp")
            temporary.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            temporary.replace(manifest_path)
            print(event_id, result["status"], result.get("source_kind", ""), flush=True)
    available = sum(e["status"] == "available" for e in manifest["events"].values())
    write_index(manifest, destination)
    print(f"Available: {available}/{len(inventory)}", flush=True)


def write_index(manifest, destination):
    labels = {"archived_original": "归档原图", "original_image_url": "原图链接",
              "original_cdn_asset": "同一原图的原站 CDN", "article_metadata": "原报道页面配图",
              "verified_article_illustration": "原报道示意配图", "same_event_report_illustration": "同一事件报道配图",
              "related_report_illustration": "相关报道资料图"}
    cards = []
    for event_id, entry in manifest["events"].items():
        if entry["status"] != "available":
            continue
        source = entry.get("source_article_url") or next(iter(entry["article_urls"]), entry["source_image_url"])
        cards.append(
            f'<article><img loading="lazy" src="{html.escape(entry["image_path"], quote=True)}" alt="{html.escape(entry["title"], quote=True)}">'
            f'<div><small>{event_id} · {labels[entry["source_kind"]]}</small><h2>{html.escape(entry["title"])}</h2>'
            f'<p>{html.escape(entry.get("image_note", ""))}</p>'
            f'<a href="{html.escape(source, quote=True)}" target="_blank" rel="noopener noreferrer">来源报道</a>'
            f'<a href="{html.escape(entry["source_image_url"], quote=True)}" target="_blank" rel="noopener noreferrer">原图链接</a></div></article>'
        )
    page = '''<!doctype html><html lang="zh-CN"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>新闻配图清单 · 海枢智航</title><style>
*{box-sizing:border-box}body{margin:0;padding:32px;font:14px/1.6 "Segoe UI","Microsoft YaHei",sans-serif;color:#eaf2f8;background:#0b1725}header{max-width:1000px;margin-bottom:28px}h1{font-size:26px;font-weight:600}header p,small,article p{color:#a4b6c9}main{display:grid;grid-template-columns:repeat(auto-fill,minmax(280px,1fr));gap:20px}article{overflow:hidden;border:1px solid #a2c9e030;border-radius:14px;background:#14283b}img{display:block;width:100%;height:180px;object-fit:contain;background:#102033}article div{padding:16px}h2{font-size:15px;font-weight:500;margin:8px 0}a{color:#9bdcf5;margin-right:12px}article p{font-size:12px}a:focus-visible{outline:2px solid #9bdcf5;outline-offset:3px}
</style><header><h1>新闻配图清单</h1><p>2026-11-15 整理 · 原图恢复、错配纠正及原报道配图补齐。各图保留来源与用途说明；资料图不作为事件现场或船舶身份核验依据。图片版权归各原作者或发布机构，项目 MIT 许可不覆盖这些第三方图片。</p></header><main>'''
    (destination / "index.html").write_text(page + "".join(cards) + "</main></html>\n", encoding="utf-8")


if __name__ == "__main__":
    main()
