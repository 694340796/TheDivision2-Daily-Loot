# -*- coding: utf-8 -*-
"""从仓库固定数据文件读取每日掉落，并发送到已订阅频道。"""
from __future__ import annotations

import json
import logging
import os
import sys
from pathlib import Path

# 直接执行 scripts/send_daily_loot.py 时，Python 默认只把 scripts/ 放入
# sys.path；显式加入仓库根目录，确保可以导入 blackbox_bot 包。
PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from blackbox_bot.heychat_client import HeychatBot
from blackbox_bot.loot_reader import build_card_json

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("daily-loot-push")

SUBSCRIPTION = PROJECT_ROOT / "data" / "blackbox_subscription.json"
DELIVERY_STATE = PROJECT_ROOT / "data" / "daily_loot_delivery_state.json"


def load_delivery_state() -> dict:
    """读取每日推送去重状态；损坏时失败关闭，避免误把已发送频道当成未发送。"""
    if not DELIVERY_STATE.is_file():
        return {"deliveries": {}}
    try:
        data = json.loads(DELIVERY_STATE.read_text(encoding="utf-8-sig"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise RuntimeError(f"读取每日推送去重状态失败：{exc}") from exc
    if not isinstance(data, dict) or not isinstance(data.get("deliveries", {}), dict):
        raise RuntimeError("每日推送去重状态格式错误，拒绝在状态不明时重复发送")
    return data


def save_delivery_state(state: dict) -> None:
    """原子写入每个日期、每个频道的成功投递记录。"""
    DELIVERY_STATE.parent.mkdir(parents=True, exist_ok=True)
    temporary = DELIVERY_STATE.with_suffix(".json.tmp")
    temporary.write_text(
        json.dumps(state, ensure_ascii=False, indent=2) + "\\n",
        encoding="utf-8",
    )
    temporary.replace(DELIVERY_STATE)


def target_key(target: dict) -> str:
    channel = target["channel_info"]
    return json.dumps(
        [str(target["room_id"]), str(channel["channel_id"]), int(channel.get("channel_type", 0) or 0)],
        ensure_ascii=False,
        separators=(",", ":"),
    )


def main() -> None:
    token = os.getenv("HEYCHAT_BOT_TOKEN", "").strip()
    if not token:
        raise RuntimeError("缺少 HEYCHAT_BOT_TOKEN Secret")

    if not SUBSCRIPTION.is_file():
        log.info("尚未订阅任何频道，跳过每日推送")
        return

    subscriptions = HeychatBot.load_subscriptions()
    if not subscriptions:
        log.info("订阅列表为空，跳过每日推送")
        return

    payload_path = PROJECT_ROOT / "全境封锁2恶化掉落" / "每日掉落.json"
    payload = json.loads(payload_path.read_text(encoding="utf-8-sig"))
    snapshot_date = str(payload.get("snapshot_date") or "").strip()
    if not snapshot_date:
        raise RuntimeError("每日掉落文件缺少 snapshot_date，拒绝发送无法去重的数据")
    card_message = build_card_json()
    state = load_delivery_state()
    deliveries = state.setdefault("deliveries", {})
    sent_targets = set(deliveries.get(snapshot_date, []))
    bot = HeychatBot(token)
    failures = 0
    skipped = 0

    for target in subscriptions:
        room_id = target["room_id"]
        channel_info = target["channel_info"]
        key = target_key(target)
        if key in sent_targets:
            skipped += 1
            log.info(
                "该日期已向此频道成功推送，跳过重复发送 snapshot_date=%s room_id=%s channel_id=%s",
                snapshot_date, room_id, channel_info["channel_id"],
            )
            continue
        try:
            bot.send_card(room_id, channel_info, card_message)
            sent_targets.add(key)
            deliveries[snapshot_date] = sorted(sent_targets)
            state["updated_at_utc"] = __import__("datetime").datetime.now(
                __import__("datetime").timezone.utc
            ).isoformat(timespec="seconds")
            # 每个频道发送成功后立即落盘；后续频道失败不会导致已成功频道被重复推送。
            save_delivery_state(state)
            log.info(
                "每日掉落卡片已发送 snapshot_date=%s room_id=%s channel_id=%s",
                snapshot_date, room_id, channel_info["channel_id"],
            )
        except Exception:
            failures += 1
            log.exception(
                "每日掉落推送失败 snapshot_date=%s room_id=%s channel_id=%s",
                snapshot_date, room_id, channel_info["channel_id"],
            )

    log.info(
        "每日推送完成：日期=%s，成功记录=%d，跳过重复=%d，失败=%d",
        snapshot_date, len(sent_targets), skipped, failures,
    )
    if failures:
        raise RuntimeError(f"有 {failures} 个订阅频道推送失败")


if __name__ == "__main__":
    main()
