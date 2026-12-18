# -*- coding: utf-8 -*-
"""检查 @TheDivisionGame 最近 5 天动态，只推送最新且尚未结束的维护公告。"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from blackbox_bot.heychat_client import HeychatBot
from blackbox_bot.loot_reader import build_maintenance_card
from scripts.fetch_server_maintenance import (
    BEIJING, FEEDS, MAX_FUTURE_SKEW,
    fetch_feed, parse_duration, parse_start, format_duration,
)

STATE = ROOT / "data" / "hourly_x_maintenance_state.json"
SUBSCRIPTION = ROOT / "data" / "blackbox_subscription.json"
MAX_KEYS = 500
# 本工作流按最近 5 天检查；不要依赖 fetch_server_maintenance.py 的其他工作流默认值。
HOURLY_POST_MAX_AGE = timedelta(days=5)
log = logging.getLogger("hourly-x-maintenance")


def load_json(path: Path, default):
    """读取 JSON；文件缺失、为空或损坏时回退默认值，避免状态文件阻断工作流。"""
    if not path.exists():
        return default
    try:
        with path.open("r", encoding="utf-8-sig") as stream:
            data = json.load(stream)
        if not isinstance(data, dict):
            log.warning("%s 根节点不是 JSON 对象，使用默认值", path)
            return default
        return data
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        log.warning("%s 读取失败（%s），本轮使用默认状态继续运行", path, exc)
        return default


def canonical_post_id(post: dict) -> str | None:
    """从 X 或 RSS 镜像链接提取原始推文 ID，避免同一推文因镜像 URL 不同而重复发送。"""
    url = str(post.get("url") or "").strip()
    match = re.search(r"/status/(\d+)", url)
    if match:
        return match.group(1)
    return None


def key_for(post: dict) -> str:
    post_id = canonical_post_id(post)
    value = f"x-status:{post_id}" if post_id else (
        f"{post.get('posted_at')}|{post.get('text', '')}"
    )
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    token = os.getenv("HEYCHAT_BOT_TOKEN", "").strip()
    subscription = load_json(SUBSCRIPTION, {})
    subscriptions = HeychatBot._normalize_subscriptions(subscription)
    blackbox_enabled = bool(token and subscriptions)
    bot = HeychatBot(token) if blackbox_enabled else None
    if not blackbox_enabled:
        log.warning("黑盒 Bot 未配置有效凭据或订阅频道，本轮只检查公告，不发送消息")
    else:
        log.info("已加载 %d 个订阅频道，维护公告将逐一发送", len(subscriptions))

    now = datetime.now(timezone.utc)
    now_beijing = now.astimezone(BEIJING)
    log.info("本轮检查最近 5 天内的维护公告（北京时间）：%s", now_beijing.isoformat())

    # 新版状态仅按 room_id -> channel_id 保存该频道已发送的公告键和日期。
    # 不迁移旧版全局记录：用户要求从空记录开始重新测试。
    state = load_json(STATE, {})
    rooms_state = state
    if not isinstance(rooms_state, dict):
        rooms_state = {}
    # 清理异常数据形态，避免损坏的频道状态影响本轮推送。
    normalized_rooms = {}
    for room_id, room_data in rooms_state.items():
        if not isinstance(room_data, dict):
            continue
        channels_data = room_data.get("channels", {})
        if not isinstance(channels_data, dict):
            continue
        normalized_channels = {}
        for channel_id, channel_data in channels_data.items():
            if not isinstance(channel_data, dict):
                continue
            keys = channel_data.get("sent_post_keys", [])
            dates = channel_data.get("sent_post_dates", [])
            normalized_channels[str(channel_id)] = {
                "sent_post_keys": keys if isinstance(keys, list) else [],
                "sent_post_dates": dates if isinstance(dates, list) else [],
            }
        normalized_rooms[str(room_id)] = {"channels": normalized_channels}
    # 只保留当前订阅列表中的房间和频道；取消订阅后清除对应去重状态。
    # 以后重新订阅同一频道时，会从空状态开始接收新公告。
    active_targets = {
        (str(item["room_id"]), str(item["channel_info"]["channel_id"]))
        for item in subscriptions
    }
    rooms_state = {}
    for room_id, room_data in normalized_rooms.items():
        active_channels = {
            channel_id: channel_data
            for channel_id, channel_data in room_data.get("channels", {}).items()
            if (room_id, channel_id) in active_targets
        }
        if active_channels:
            rooms_state[room_id] = {"channels": active_channels}

    # 按当前订阅自动补齐新房间/频道；取消订阅的房间/频道已在上方清理。
    for target in subscriptions:
        room_key = str(target["room_id"])
        channel_key = str(target["channel_info"]["channel_id"])
        room_entry = rooms_state.setdefault(room_key, {"channels": {}})
        room_entry.setdefault("channels", {}).setdefault(
            channel_key, {"sent_post_keys": [], "sent_post_dates": []}
        )

    # 先同步订阅结构，确保即使本轮没有公告，新频道也会建档、已取消频道也会清理。
    STATE.parent.mkdir(parents=True, exist_ok=True)
    STATE.write_text(
        json.dumps(rooms_state, ensure_ascii=False, indent=2) + "\\n",
        encoding="utf-8",
    )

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
                if age < -MAX_FUTURE_SKEW or age > HOURLY_POST_MAX_AGE:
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

    # 同一 X 推文可能经多个 RSS 镜像返回，URL（x.com、nitter 等）不同但 status ID 相同。
    unique_posts = {}
    for item in posts:
        identity = canonical_post_id(item) or item.get("url") or f"{item.get('posted_at')}|{item.get('text', '')}"
        # 优先保留原始 X 链接；否则保留首个镜像链接。
        if identity not in unique_posts or "x.com/" in str(item.get("url", "")):
            unique_posts[identity] = item
    posts = list(unique_posts.values())
    posts.sort(key=lambda item: item.get("posted_at") or datetime.min.replace(tzinfo=timezone.utc))

    sent_count = 0
    failures = 0

    # 只考虑维护结束时间仍在未来的公告；历史公告不能生成“无维护公告”卡片。
    # 按发布时间从新到旧查找，最多发送一条最新有效公告，避免同一轮刷出多张旧卡片。
    selected = None
    for post in sorted(posts, key=lambda item: item.get("posted_at") or datetime.min.replace(tzinfo=timezone.utc), reverse=True):
        posted = post.get("posted_at")
        if posted is None:
            continue
        if posted.tzinfo is None:
            posted = posted.replace(tzinfo=timezone.utc)
        posted = posted.astimezone(BEIJING)
        start_at, source_zone = parse_start(post.get("text", ""), posted)
        duration = parse_duration(post.get("text", ""))
        if start_at is None or duration is None:
            log.info("跳过无法解析维护开始时间或时长的公告：%s", post.get("url", ""))
            continue
        end_ts = int(start_at.timestamp() + duration)
        if end_ts <= int(now.timestamp()):
            log.info("跳过已结束的历史维护公告（结束时间=%s）：%s",
                     datetime.fromtimestamp(end_ts, BEIJING).isoformat(), post.get("url", ""))
            continue
        selected = (post, posted, start_at, source_zone, duration, end_ts)
        break

    if selected is None:
        log.info("最近 5 天内没有尚未结束且可解析的维护公告，本轮不发送。")
    elif bot is not None:
        post, posted, start_at, source_zone, duration, end_ts = selected
        post_key = key_for(post)
        post_date = posted.strftime("%Y-%m-%d")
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
            "maintenance_end_beijing": datetime.fromtimestamp(end_ts, BEIJING).strftime("%Y-%m-%d %H:%M"),
            "post_url": post.get("url", ""),
            "fetched_at_beijing": datetime.now(BEIJING).isoformat(timespec="seconds"),
        }
        card = build_maintenance_card(maintenance, int(now.timestamp()))
        message = json.dumps({"data": [card]}, ensure_ascii=False, separators=(",", ":"))
        for target in subscriptions:
            target_room_id = target["room_id"]
            target_channel_info = target["channel_info"]
            target_key = "{}:{}:{}".format(
                target_room_id, target_channel_info["channel_id"],
                target_channel_info.get("channel_type", 0)
            )
            room_key = str(target_room_id)
            channel_key = str(target_channel_info["channel_id"])
            room_state = rooms_state.setdefault(room_key, {"channels": {}})
            channel_state = room_state.setdefault("channels", {}).setdefault(
                channel_key, {"sent_post_keys": [], "sent_post_dates": []}
            )
            if (
                post_key in channel_state["sent_post_keys"]
                or post_date in channel_state["sent_post_dates"]
            ):
                log.info(
                    "该公告日期或唯一标识已发送到此频道，跳过 room_id=%s channel_id=%s post=%s date=%s",
                    room_key, channel_key, canonical_post_id(post) or "unknown", post_date,
                )
                continue
            try:
                bot.send_card(target_room_id, target_channel_info, message)
                channel_state["sent_post_keys"] = (channel_state["sent_post_keys"] + [post_key])[-MAX_KEYS:]
                channel_state["sent_post_dates"] = (channel_state["sent_post_dates"] + [post_date])[-MAX_KEYS:]
                sent_count += 1
                log.info("维护公告已发送 room_id=%s channel_id=%s post=%s",
                         room_key, channel_key, maintenance["post_date_beijing"])
            except Exception:
                failures += 1
                log.exception("维护公告推送失败 room_id=%s channel_id=%s url=%s",
                              target_room_id, target_channel_info["channel_id"], post.get("url", ""))

    STATE.parent.mkdir(parents=True, exist_ok=True)
    STATE.write_text(json.dumps(rooms_state, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    log.info("本轮检查完成：发送 %d 条，失败 %d 条", sent_count, failures)
    if failures:
        raise RuntimeError(f"有 {failures} 条黑盒 Bot 维护公告推送失败")


if __name__ == "__main__":
    main()
