# -*- coding: utf-8 -*-
"""手动将当前保存的服务器维护公告推送到 QQ 群。"""
from __future__ import annotations

import json
import logging
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from blackbox_bot.loot_reader import build_maintenance_card, load_maintenance
from scripts.qqbot_client import send_qq_cards
from datetime import datetime
from zoneinfo import ZoneInfo

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")


def main() -> None:
    maintenance = load_maintenance()
    if not maintenance:
        raise RuntimeError("data/server_maintenance.json 不存在或内容为空，无法推送维护公告。")
    now_ts = int(datetime.now(ZoneInfo("Asia/Shanghai")).timestamp())
    card = build_maintenance_card(maintenance, now_ts)
    card_json = json.dumps({"data": [card]}, ensure_ascii=False, separators=(",", ":"))
    sent = send_qq_cards(card_json, label="服务器维护公告")
    if sent == 0:
        raise RuntimeError("QQ 推送未执行：请检查 QQ_BOT_APP_ID、QQ_BOT_APP_SECRET 和 QQ_GROUP_OPENID。")
    logging.info("QQ 服务器维护公告推送完成：%d 张", sent)


if __name__ == "__main__":
    main()
