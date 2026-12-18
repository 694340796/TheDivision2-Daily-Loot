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

    state = load_json(STATE, {"sent_post_keys": []})
    sent = set(state.get("sent_post_keys", []))
    sent_post_dates = set(state.get("sent_post_dates", []))
    deliveries = state.get("deliveries", {})
    if not isinstance(deliveries, dict):
        deliveries = {}

    # 统一迁移为 post_key -> rooms[] -> channels[] 的层级结构。
    for post_key, record in list(deliveries.items()):
        if isinstance(record, list):
            room_map = {}
            for value in record:
                parts = str(value).split(":")
                room_id = parts[0] if len(parts) > 0 else ""
                channel_id = parts[1] if len(parts) > 1 else ""
                channel_type = int(parts[2]) if len(parts) > 2 and parts[2].isdigit() else 0
                room = room_map.setdefault(room_id, {"room_id": room_id, "channels": []})
                room["channels"].append({"channel_id": channel_id, "channel_type": channel_type,
                                         "message_id": None, "sent_at": None, "legacy_record": True})
            deliveries[post_key] = {"rooms": list(room_map.values())}
        elif isinstance(record, dict):
            if isinstance(record.get("channels"), list) and not isinstance(record.get("rooms"), list):
                room_map = {}
                for channel in record["channels"]:
                    if not isinstance(channel, dict):
                        continue
                    room_id = str(channel.get("room_id") or "")
                    room = room_map.setdefault(room_id, {"room_id": room_id, "channels": []})
                    if isinstance(channel.get("channels"), list):
                        room["channels"].extend(
                            item for item in channel["channels"] if isinstance(item, dict)
                        )
                    else:
                        room["channels"].append({k: v for k, v in channel.items() if k != "room_id"})
                record["rooms"] = list(room_map.values())
                record.pop("channels", None)
            record.setdefault("rooms", [])
            # 每个房间只保留一个节点，合并重复房间记录。
            merged_rooms = {}
            for room in record["rooms"]:
                if not isinstance(room, dict):
                    continue
                room_id = str(room.get("room_id") or "")
                target = merged_rooms.setdefault(room_id, {"room_id": room_id, "channels": []})
                target["channels"].extend(
                    item for item in room.get("channels", []) if isinstance(item, dict)
                )
            record["rooms"] = list(merged_rooms.values())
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

    sent_keys = list(state.get("sent_post_keys", []))
    sent_dates = list(state.get("sent_post_dates", []))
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
        if post_key in sent:
            log.info("该维护公告已全部发送，跳过（推文ID=%s）", canonical_post_id(post) or "unknown")
        else:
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
            delivery_record = deliveries.setdefault(post_key, {
                "post_id": canonical_post_id(post),
                "post_date_beijing": post_date,
                "post_url": post.get("url", ""),
                "rooms": [],
            })
            if isinstance(delivery_record, list):
                delivery_record = {"rooms": []}
                deliveries[post_key] = delivery_record
            room_records = delivery_record.setdefault("rooms", [])
            delivered_targets = set()
            for room_record in room_records:
                if not isinstance(room_record, dict):
                    continue
                for channel_record in room_record.get("channels", []):
                    if isinstance(channel_record, dict):
                        delivered_targets.add("{}:{}:{}".format(
                            room_record.get("room_id"), channel_record.get("channel_id"),
                            channel_record.get("channel_type", 0)
                        ))
            for target in subscriptions:
                target_room_id = target["room_id"]
                target_channel_info = target["channel_info"]
                target_key = "{}:{}:{}".format(
                    target_room_id, target_channel_info["channel_id"],
                    target_channel_info.get("channel_type", 0)
                )
                if target_key in delivered_targets:
                    continue
                try:
                    response = bot.send_card(target_room_id, target_channel_info, message) or {}
                    sent_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
                    room_record = next(
                        (item for item in room_records if str(item.get("room_id")) == str(target_room_id)),
                        None,
                    )
                    if room_record is None:
                        room_record = {"room_id": str(target_room_id), "channels": []}
                        room_records.append(room_record)
                    room_record.setdefault("channels", []).append({
                        "channel_id": str(target_channel_info["channel_id"]),
                        "channel_type": int(target_channel_info.get("channel_type", 0) or 0),
                        "message_id": response.get("message_id"),
                        "sent_at": sent_at,
                    })
                    delivered_targets.add(target_key)
                    log.info(
                        "维护公告已发送 room_id=%s channel_id=%s message_id=%s sent_at=%s post=%s",
                        target_room_id, target_channel_info["channel_id"],
                        response.get("message_id") or "接口未返回消息ID", sent_at,
                        maintenance["post_date_beijing"],
                    )
                except Exception:
                    failures += 1
                    log.exception("维护公告推送失败 room_id=%s channel_id=%s url=%s",
                                  target_room_id, target_channel_info["channel_id"], post.get("url", ""))
            delivery_record["rooms"] = room_records
            if len(delivered_targets) == len(subscriptions):
                sent.add(post_key)
                sent_keys.append(post_key)
                sent_post_dates.add(post_date)
                sent_dates.append(post_date)
                sent_count += 1
            else:
                log.warning("维护公告尚未发送到全部频道：成功 %d/%d",
                            len(delivered_targets), len(subscriptions))

    STATE.parent.mkdir(parents=True, exist_ok=True)
    STATE.write_text(json.dumps({
        "sent_post_keys": sent_keys[-MAX_KEYS:],
        "sent_post_dates": sent_dates[-MAX_KEYS:],
        "deliveries": deliveries,
        "updated_at_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
    }, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    log.info("本轮检查完成：发送 %d 条，失败 %d 条", sent_count, failures)
    if failures:
        raise RuntimeError(f"有 {failures} 条黑盒 Bot 维护公告推送失败")


if __name__ == "__main__":
    main()
