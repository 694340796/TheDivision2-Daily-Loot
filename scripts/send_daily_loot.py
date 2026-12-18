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

    card_message = build_card_json()
    bot = HeychatBot(token)
    failures = 0
    for target in subscriptions:
        room_id = target["room_id"]
        channel_info = target["channel_info"]
        try:
            bot.send_card(room_id, channel_info, card_message)
            log.info("每日掉落卡片已发送 room_id=%s channel_id=%s", room_id, channel_info["channel_id"])
        except Exception:
            failures += 1
            log.exception("每日掉落推送失败 room_id=%s channel_id=%s", room_id, channel_info["channel_id"])
    if failures:
        raise RuntimeError(f"有 {failures} 个订阅频道推送失败")


if __name__ == "__main__":
    main()
