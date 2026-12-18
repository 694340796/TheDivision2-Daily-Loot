# -*- coding: utf-8 -*-
"""从公开 X 镜像 RSS 获取 @TheDivisionGame 最近的服务器维护公告。"""
from __future__ import annotations

import html
import json
import logging
import os
import re
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from html.parser import HTMLParser
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[1]
OUTPUT = ROOT / "data" / "server_maintenance.json"
BEIJING = ZoneInfo("Asia/Shanghai")
PROFILE = "TheDivisionGame"
MAX_POST_AGE = timedelta(hours=float(os.getenv("MAINTENANCE_MAX_POST_AGE_HOURS", "24")))
MAX_FUTURE_SKEW = timedelta(minutes=10)

# 仅保留用户确认可用的三个 X RSS 来源；删除失效镜像，缩短每轮等待时间。
FEEDS = [
    "https://rsshub.xqmmcqs.com/twitter/user/TheDivisionGame",
    "https://ruf.st/TheDivisionGame/rss",
    "https://shitter.privacy2026.st/TheDivisionGame/rss",
]
TIMEZONES = {
    "CET": "Europe/Paris", "CEST": "Europe/Paris",
    "ET": "America/New_York", "EST": "America/New_York", "EDT": "America/New_York",
    "PT": "America/Los_Angeles", "PST": "America/Los_Angeles", "PDT": "America/Los_Angeles",
    "UTC": "UTC", "GMT": "UTC",
}
MONTHS = "January February March April May June July August September October November December".split()
log = logging.getLogger("server-maintenance-fetch")


class TextExtractor(HTMLParser):
    def __init__(self):
        super().__init__()
        self.parts = []

    def handle_data(self, data):
        self.parts.append(data)

    def text(self):
        return " ".join(" ".join(self.parts).split())


def plain(value: str) -> str:
    parser = TextExtractor()
    parser.feed(html.unescape(value or ""))
    return parser.text()


def parse_post_date(value: str) -> datetime | None:
    if not value:
        return None
    try:
        dt = parsedate_to_datetime(value)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(BEIJING)
    except (TypeError, ValueError, OverflowError):
        pass
    for fmt in ("%Y-%m-%dT%H:%M:%S%z", "%Y-%m-%dT%H:%M:%S.%f%z"):
        try:
            return datetime.strptime(value, fmt).astimezone(BEIJING)
        except ValueError:
            continue
    return None


def parse_duration(text: str) -> int | None:
    """解析公告中的维护时长，支持小时、分钟及组合；不把开始倒计时误判成维护时长。"""
    text = re.sub(
        r"\b(?:in|after)\s+(?:(?:\d+(?:\.\d+)?)\s*(?:hours?|hrs?|h)\s*)?"
        r"(?:\d+(?:\.\d+)?\s*(?:minutes?|mins?|min|m))\b",
        " ", text, flags=re.I
    )
    text = re.sub(r"\b(?:in|after)\s+\d+(?:\.\d+)?\s*(?:hours?|hrs?|h)\b", " ", text, flags=re.I)
    text = re.sub(r"\bin\s+half\s+an?\s+hour\b", " ", text, flags=re.I)
    hour_unit = r"(?:hours?|hrs?|h)"
    minute_unit = r"(?:minutes?|mins?|m)"
    labeled = re.search(
        rf"(?:estimated|expected|approx(?:imately)?\s+)?"
        rf"(?:downtime|maintenance(?:\s+window|\s+duration)?)"
        rf"\s*[:：-]?\s*(\d+(?:\.\d+)?)\s*{hour_unit}"
        rf"(?:\s*(?:and\s*)?(\d+(?:\.\d+)?)\s*{minute_unit})?",
        text, re.I
    )
    if labeled:
        total = float(labeled.group(1)) * 3600
        if labeled.group(2):
            total += float(labeled.group(2)) * 60
        return int(total)
    combined = re.search(
        rf"(\d+(?:\.\d+)?)\s*{hour_unit}\s*(?:and\s*)?"
        rf"(\d+(?:\.\d+)?)\s*{minute_unit}\b", text, re.I
    )
    if combined:
        return int(float(combined.group(1)) * 3600 + float(combined.group(2)) * 60)
    hours = re.search(r"(\d+(?:\.\d+)?)\s*(?:hours?|hrs?|h)\b", text, re.I)
    if hours:
        return int(float(hours.group(1)) * 3600)
    minutes = re.search(r"(\d+(?:\.\d+)?)\s*(?:minutes?|mins?|m)\b", text, re.I)
    if minutes:
        return int(float(minutes.group(1)) * 60)
    return None


def parse_start(text: str, posted_at: datetime | None) -> tuple[datetime | None, str | None]:
    """解析绝对维护时间，也解析公告发布后 N 分钟/小时开始的相对时间。"""
    if posted_at is not None:
        if re.search(r"\b(?:in|after)\s+half\s+an?\s+hour\b", text, re.I):
            return posted_at + timedelta(minutes=30), "相对公告发布时间"
        relative = re.search(
            r"\b(?:in|after)\s+"
            r"(?:(\d+(?:\.\d+)?)\s*(?:hours?|hrs?|h)\s*)?"
            r"(?:(\d+(?:\.\d+)?)\s*(?:minutes?|mins?|min|m))\b",
            text, re.I
        )
        if relative:
            hours = float(relative.group(1) or 0)
            minutes = float(relative.group(2) or 0)
            seconds = int(hours * 3600 + minutes * 60)
            if seconds > 0:
                return posted_at + timedelta(seconds=seconds), "相对公告发布时间"
        relative_hours = re.search(
            r"\b(?:in|after)\s+(\d+(?:\.\d+)?)\s*(?:hours?|hrs?|h)\b",
            text, re.I
        )
        if relative_hours:
            seconds = int(float(relative_hours.group(1)) * 3600)
            if seconds > 0:
                return posted_at + timedelta(seconds=seconds), "相对公告发布时间"

    month_pattern = "|".join(MONTHS)
    date_match = re.search(
        rf"\b({month_pattern})\s+(\d{{1,2}})(?:st|nd|rd|th)?(?:,?\s+(\d{{4}}))?\b",
        text, re.I
    )
    if not date_match:
        return None, None

    month = MONTHS.index(date_match.group(1).title()) + 1
    day = int(date_match.group(2))
    year = int(date_match.group(3)) if date_match.group(3) else (posted_at.year if posted_at else datetime.now(BEIJING).year)

    time_match = re.search(
        r"\b(\d{1,2})(?::(\d{2}))?\s*(AM|PM)\s*(CET|CEST|ET|EST|EDT|PT|PST|PDT|UTC|GMT)\b",
        text, re.I
    )
    if not time_match:
        time_match = re.search(
            r"\b([01]?\d|2[0-3]):([0-5]\d)\s*(CET|CEST|ET|EST|EDT|PT|PST|PDT|UTC|GMT)\b",
            text, re.I
        )
        if not time_match:
            return None, None
        hour, minute = int(time_match.group(1)), int(time_match.group(2))
        zone_name = time_match.group(3).upper()
    else:
        hour = int(time_match.group(1)) % 12
        if time_match.group(3).upper() == "PM":
            hour += 12
        minute = int(time_match.group(2) or 0)
        zone_name = time_match.group(4).upper()

    try:
        local = datetime(year, month, day, hour, minute, tzinfo=ZoneInfo(TIMEZONES[zone_name]))
        return local.astimezone(BEIJING), zone_name
    except (ValueError, KeyError):
        return None, zone_name


def is_maintenance(text: str) -> bool:
    lower = text.lower()
    keywords = (
        "maintenance", "downtime", "servers will be offline",
        "servers going offline", "server maintenance",
        "servers are going back offline",
    )
    return any(word in lower for word in keywords)


def fetch_feed(url: str) -> list[dict]:
    request = urllib.request.Request(
        url,
        headers={
            "User-Agent": "Mozilla/5.0 (compatible; TheDivision2MaintenanceBot/1.0)",
            "Accept": "application/rss+xml, application/xml, text/xml, */*",
            "Cache-Control": "no-cache",
        },
    )
    with urllib.request.urlopen(request, timeout=12) as response:
        raw = response.read()
    root = ET.fromstring(raw)
    items = root.findall(".//item") or root.findall(".//{*}entry")
    posts = []
    for item in items:
        def get(tag):
            node = item.find(tag)
            if node is None:
                node = item.find("{*}" + tag)
            return (node.text or "").strip() if node is not None else ""

        title = plain(get("title"))
        description = plain(get("description") or get("summary") or get("content"))
        content = " ".join(part for part in (title, description) if part)
        link = get("link")
        if not link:
            link_node = item.find("{*}link")
            if link_node is not None:
                link = link_node.attrib.get("href", "")
        published = get("pubDate") or get("published") or get("updated")
        posted_at = parse_post_date(published)
        if content and is_maintenance(content):
            posts.append({"text": content, "url": link, "posted_at": posted_at})
    return posts


def format_duration(seconds: int | None) -> str:
    if seconds is None:
        return "未知"
    hours, remainder = divmod(seconds, 3600)
    minutes = remainder // 60
    if hours and minutes:
        return f"{hours}小时{minutes}分钟"
    if hours:
        return f"{hours}小时"
    return f"{minutes}分钟"


def save_result(result: dict) -> None:
    OUTPUT.parent.mkdir(parents=True, exist_ok=True)
    content = json.dumps(result, ensure_ascii=False, indent=2) + "\n"
    old = OUTPUT.read_text(encoding="utf-8") if OUTPUT.exists() else None
    if old == content:
        log.info("维护公告数据没有变化。")
        return
    OUTPUT.write_text(content, encoding="utf-8")
    log.info(
        "已保存维护数据：状态=%s，发帖=%s，维护开始=%s，时长=%s，预计结束=%s",
        result.get("status"), result.get("post_date_beijing"),
        result.get("maintenance_start_beijing"), result.get("duration_text"),
        result.get("maintenance_end_beijing"),
    )


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    now = datetime.now(BEIJING)
    all_posts = []
    errors = []
    any_feed_reachable = False

    for feed in FEEDS:
        try:
            found = fetch_feed(feed)
            any_feed_reachable = True
            fresh = []
            for post in found:
                posted = post.get("posted_at")
                if posted is None:
                    log.warning("忽略缺少发布时间的维护动态：%s", post.get("url", ""))
                    continue
                age = now - posted
                if age < -MAX_FUTURE_SKEW or age > MAX_POST_AGE:
                    continue
                fresh.append(post)
            if fresh:
                all_posts.extend(fresh)
                log.info("从 %s 获取到 %d 条最近 %s 小时内的维护动态", feed, len(fresh), int(MAX_POST_AGE.total_seconds() // 3600))
            if not fresh:
                log.info("来源可访问，但没有最近 %s 小时内的维护公告：%s", int(MAX_POST_AGE.total_seconds() // 3600), feed)
        except Exception as exc:
            error_type = type(exc).__name__
            error_detail = str(exc).replace("\\n", " ").strip()
            errors.append(f"{feed} [{error_type}]: {error_detail}")
            # 分开记录 URL、异常类型和异常正文，避免误以为异常文本属于 URL。
            log.warning(
                "公开 X Feed 不可用 | feed=%r | error_type=%s | error=%r",
                feed, error_type, error_detail,
            )

    if not any_feed_reachable:
        log.warning("所有 X RSS 来源均不可用，保留现有文件；卡片端会自动屏蔽过期公告。%s", " | ".join(errors))
        return

    # 不同 RSS 镜像可能重复返回同一条推文，按 URL 去重后再选最新公告。
    unique_posts = {}
    for item in all_posts:
        identity = item.get("url") or f"{item.get('posted_at')}|{item.get('text', '')}"
        unique_posts[identity] = item
    all_posts = list(unique_posts.values())

    fetched_at = now.isoformat(timespec="seconds")
    if not all_posts:
        log.info("已成功访问 RSS，但最近 %s 小时没有维护公告；清除旧公告，避免显示历史状态。", int(MAX_POST_AGE.total_seconds() // 3600))
        save_result({
            "source_account": "@TheDivisionGame",
            "status": "no_recent_announcement",
            "post_date_beijing": None,
            "post_timestamp": None,
            "maintenance_start_beijing": None,
            "maintenance_start_timestamp": None,
            "source_timezone": None,
            "duration_seconds": None,
            "duration_text": "未知",
            "countdown_end_time": None,
            "maintenance_end_beijing": None,
            "announcement": None,
            "post_url": None,
            "fetched_at_beijing": fetched_at,
            "parser_note": f"RSS 可访问，但最近 {int(MAX_POST_AGE.total_seconds() // 3600)} 小时没有维护公告。",
        })
        return

    all_posts.sort(key=lambda item: item["posted_at"], reverse=True)
    post = all_posts[0]
    posted_at = post["posted_at"]
    start_at, source_timezone = parse_start(post["text"], posted_at)
    duration_seconds = parse_duration(post["text"])
    end_at = start_at.timestamp() + duration_seconds if start_at and duration_seconds is not None else None

    result = {
        "source_account": "@TheDivisionGame",
        "status": "announcement_found" if start_at else "announcement_without_start_time",
        "post_date_beijing": posted_at.strftime("%Y-%m-%d %H:%M:%S"),
        "post_timestamp": int(posted_at.timestamp()),
        "maintenance_start_beijing": start_at.strftime("%Y-%m-%d %H:%M") if start_at else None,
        "maintenance_start_timestamp": int(start_at.timestamp()) if start_at else None,
        "source_timezone": source_timezone,
        "duration_seconds": duration_seconds,
        "duration_text": format_duration(duration_seconds),
        "countdown_end_time": int(end_at) if end_at is not None else None,
        "maintenance_end_beijing": datetime.fromtimestamp(end_at, BEIJING).strftime("%Y-%m-%d %H:%M") if end_at is not None else None,
        "announcement": post["text"],
        "post_url": post["url"],
        "fetched_at_beijing": fetched_at,
        "parser_note": f"只接受最近 {int(MAX_POST_AGE.total_seconds() // 3600)} 小时内的公告；支持相对发布时间和明确时区的绝对时间。没有明确维护时长时不生成结束倒计时。",
    }
    save_result(result)


if __name__ == "__main__":
    main()
