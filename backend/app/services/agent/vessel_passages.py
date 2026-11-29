"""Look up AIS passages and reviewed reporting for one identified vessel."""
from datetime import datetime, timedelta, timezone

from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.app.models import Ship, ShipPosition
from backend.app.services.agent.config import MAX_STATS_PERIOD, SHIP_DATA_SOURCE
from backend.app.services.agent.results import tool_payload
from backend.app.services.agent.strait_passages import query_strait_passages
from backend.app.services.case_news import case_news_entries


def query_vessel_passages(
    db: Session, ship_id: int, start_at: datetime | None, end_at: datetime | None,
) -> dict:
    if ship_id <= 0:
        raise ValueError("ship_id 必须为正整数")
    if (start_at is None) != (end_at is None):
        raise ValueError("请同时提供查询开始和结束时间")

    ship = db.get(Ship, ship_id)
    if ship is None:
        return {"status": "no_match", "ship_id": ship_id}

    window_source = "specified"
    if start_at is None:
        window_source = "latest_ais"
        times = select(ShipPosition.recorded_at).where(
            ShipPosition.ship_id == ship_id, ShipPosition.data_source == SHIP_DATA_SOURCE,
        )
        last = db.scalar(times.order_by(ShipPosition.recorded_at.desc()).limit(1))
        if last is not None:
            end_at = last + timedelta(microseconds=1)  # include the final fix in [start, end)
            first_in_window = db.scalar(
                times.where(ShipPosition.recorded_at >= end_at - MAX_STATS_PERIOD)
                .order_by(ShipPosition.recorded_at).limit(1)
            )
            start_at = first_in_window

    passage = (
        tool_payload(query_strait_passages(db, start_at, end_at, ship_id=ship_id,
                                          max_window=MAX_STATS_PERIOD))
        if start_at is not None else {"status": "no_data"}
    )
    reviewed = case_news_entries(db, vessel=(ship.mmsi, ship.imo))
    news = [entry for entry in reviewed if entry["available"]]
    news_status = "ok" if news else ("no_data" if reviewed else "no_match")
    passage_status = passage["status"]
    return {
        **passage,
        "status": "partial" if news and passage_status == "no_data" else passage_status,
        "passage_status": passage_status,
        "ship_id": ship_id,
        "ship": {"name": ship.name, "mmsi": ship.mmsi, "imo": ship.imo},
        "closure_at": start_at,
        "end_at": end_at,
        "window_source": window_source,
        "news_status": news_status,
        "news": news,
    }


def format_vessel_answer(result: dict) -> str:
    """Render routine lookups directly from structured evidence."""
    ship = result["ship"]
    news = result["news"]
    name = ship["name"] or f"MMSI {ship['mmsi']}"
    if news and not news[0]["vessel_name"].isascii() and name not in news[0]["vessel_name"]:
        name = f"{news[0]['vessel_name']}（{name}）"
    sections = [f"**{name}**"]
    if result["answer_format"] != "news":
        passage_lines = ["**AIS 通行记录**"]
        start, end = result["closure_at"], result["end_at"]
        if start and end:
            dates = [datetime.fromisoformat(value).astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
                     for value in (start, end)]
            passage_lines.append(f"查询时段为 {dates[0]} 至 {dates[1]} UTC。")
        if result["passage_status"] == "no_data":
            passage_lines.append("该时段缺少用于判断通行的 AIS 报位。" if start else "库内暂无该船的 AIS 报位。")
        elif not result["evidence"]:
            passage_lines.append("该时段未观测到符合门线规则的通行。")
        else:
            evidence = result["evidence"]
            passage_lines.append(f"观测到 {len(evidence)} 次通行。")
            for item in evidence[:10]:
                at = datetime.fromisoformat(item["observed_completion_at"]).astimezone(timezone.utc)
                direction = "出湾（由西向东）" if item["direction"] == "west_to_east" else "入湾（由东向西）"
                passage_lines.append(f"- {direction}，完成侧首个报位为 {at:%Y-%m-%d %H:%M:%S} UTC。")
            if len(evidence) > 10:
                passage_lines.append("其余记录可在通行证据中查看。")
        if result.get("uncertain_candidates"):
            passage_lines.append(f"另有 {len(result['uncertain_candidates'])} 次候选通行，证据不足以确认。")
        sections.append("\n".join(passage_lines))

    if result["answer_format"] != "passages":
        news_lines = ["**新闻概述**"]
        for entry in news:
            for article in entry["articles"]:
                news_lines.append(f"{article['summary']} [{article['media']}原文]({article['url']})")
        if not news:
            news_lines.append("目前暂无已收录的该船报道。")
        sections.append("\n".join(news_lines))
    return "\n\n".join(sections)
