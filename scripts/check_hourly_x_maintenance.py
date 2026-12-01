# -*- coding: utf-8 -*-
"""由 Cloudflare Worker 每小时触发：检查 @TheDivisionGame 最近一小时维护公告并推送到黑盒 Bot。"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from blackbox_bot.heychat_client import HeychatBot
from blackbox_bot.loot_reader import build_maintenance_card
from scripts.fetch_server_maintenance import (
    BEIJING, FEEDS, MAX_FUTURE_SKEW, MAX_POST_AGE,
    fetch_feed, parse_duration, parse_start, format_duration,
)

STATE = ROOT / "data" / "hourly_x_maintenance_state.json"
SUBSCRIPTION = ROOT / "data" / "blackbox_subscription.json"
MAX_KEYS = 500
log = logging.getLogger("hourly-x-maintenance")


def load_json(path: Path, default):
    if not path.exists():
        return default
    with path.open("r", encoding="utf-8-sig") as stream:
        return json.load(stream)


def key_for(post: dict) -> str:
    value = str(post.get("url") or "").strip()
    if not value:
        value = f"{post.get('posted_at')}|{post.get('text', '')}"
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    token = os.getenv("HEYCHAT_BOT_TOKEN", "").strip()
    subscription = load_json(SUBSCRIPTION, {})
    room_id = str(subscription.get("room_id") or "").strip()
    channel_info = subscription.get("channel_info")
    blackbox_enabled = bool(
        token and room_id and isinstance(channel_info, dict) and channel_info.get("channel_id")
    )
    bot = HeychatBot(token) if blackbox_enabled else None
    if not blackbox_enabled:
        log.warning("黑盒 Bot 未配置有效凭据或订阅频道，本轮只检查公告，不发送消息")

    now = datetime.now(timezone.utc)
    now_beijing = now.astimezone(BEIJING)
    window_start = now_beijing.replace(minute=5, second=0, microsecond=0)
    if now_beijing < window_start:
        window_start -= timedelta(hours=1)
    log.info("本轮推文抓取窗口（北京时间）：%s 至 %s", window_start.isoformat(), now_beijing.isoformat())

    state = load_json(STATE, {"sent_post_keys": []})
    sent = set(state.get("sent_post_keys", []))
    errors = []
    reachable = False
    posts = []

    for feed in FEEDS:
        try:
            found = fetch_feed(feed)
            reachable = True
            fresh = []
            for post in found:
                posted = post.get("posted_at")
                if posted is None:
                    continue
                posted = posted.astimezone(BEIJING)
                age = now_beijing - posted
                if age < -MAX_FUTURE_SKEW or age > MAX_POST_AGE:
                    continue
                fresh.append(post)
            if fresh:
                posts.extend(fresh)
                log.info("从 %s 读取到 %d 条最近 5 天内的维护动态", feed, len(fresh))
        except Exception as exc:
            errors.append(f"{feed}: {exc}")
            log.warning("RSS 镜像读取失败：%s：%s", feed, exc)

    if not reachable:
        log.warning("所有 X RSS 来源均不可用，本轮跳过；下一轮将重试。详情：%s", " | ".join(errors))
        return
    if not posts:
        log.info("RSS 可访问，但最近 5 天没有维护公告。")
        return

    unique_posts = {}
    for item in posts:
        identity = item.get("url") or f"{item.get('posted_at')}|{item.get('text', '')}"
        unique_posts[identity] = item
    posts = list(unique_posts.values())

    posts.sort(key=lambda item: item.get("posted_at") or datetime.min.replace(tzinfo=timezone.utc))
    sent_keys = list(state.get("sent_post_keys", []))
    sent_count = 0
    failures = 0

    for post in posts:
        posted = post.get("posted_at")
        if posted is None:
            continue
        if posted.tzinfo is None:
            posted = posted.replace(tzinfo=timezone.utc)
        posted = posted.astimezone(BEIJING)
        if posted < window_start or posted > now_beijing:
            continue

        start_at, source_zone = parse_start(post.get("text", ""), posted)
        if start_at is None:
            log.info("本条维护动态没有可解析的维护开始时间，不推送状态不明的卡片：%s", post.get("url", ""))
            continue

        post_key = key_for(post)
        if post_key in sent:
            continue

        duration = parse_duration(post.get("text", ""))
        end_ts = int(start_at.timestamp() + duration) if duration is not None else None
        maintenance = {
            "source_account": "@TheDivisionGame",
            "status": "announcement_found",
            "post_date_beijing": posted.strftime("%Y-%m-%d %H:%M:%S"),
            "post_timestamp": int(posted.timestamp()),
            "maintenance_start_beijing": start_at.strftime("%Y-%m-%d %H:%M"),
            "maintenance_start_timestamp": int(start_at.timestamp()),
            "source_timezone": source_zone,
            "duration_seconds": duration,
            "duration_text": format_duration(duration),
            "countdown_end_time": end_ts,
            "maintenance_end_beijing": datetime.fromtimestamp(end_ts, BEIJING).strftime("%Y-%m-%d %H:%M") if end_ts is not None else None,
            "announcement": post.get("text", ""),
            "post_url": post.get("url", ""),
            "fetched_at_beijing": datetime.now(BEIJING).isoformat(timespec="seconds"),
        }
        card = build_maintenance_card(maintenance, int(now.timestamp()))
        message = json.dumps({"data": [card]}, ensure_ascii=False, separators=(",", ":"))

        if bot is None:
            continue

        try:
            bot.send_card(room_id, channel_info, message)
            sent.add(post_key)
            sent_keys.append(post_key)
            sent_count += 1
            log.info(
                "维护公告已发送到黑盒 Bot：posted=%s start=%s duration=%s end=%s url=%s",
                maintenance["post_date_beijing"], maintenance["maintenance_start_beijing"],
                maintenance["duration_text"], maintenance["maintenance_end_beijing"],
                maintenance["post_url"],
            )
        except Exception:
            failures += 1
            log.exception("黑盒 Bot 维护公告推送失败：%s", post.get("url", ""))

    STATE.parent.mkdir(parents=True, exist_ok=True)
    STATE.write_text(json.dumps({
        "sent_post_keys": sent_keys[-MAX_KEYS:],
        "updated_at_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
    }, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    log.info("本轮检查完成：发送 %d 条，失败 %d 条", sent_count, failures)
    if failures:
        raise RuntimeError(f"有 {failures} 条黑盒 Bot 维护公告推送失败")


if __name__ == "__main__":
    main()
