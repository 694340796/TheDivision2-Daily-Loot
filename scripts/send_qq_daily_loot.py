# -*- coding: utf-8 -*-
"""将每日掉落、维护和原型贮藏箱三张卡片推送到 QQ 群。"""
from __future__ import annotations

import logging
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from blackbox_bot.loot_reader import build_card_json
from scripts.qqbot_client import send_qq_cards

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")


def main() -> None:
    card_json = build_card_json()
    sent = send_qq_cards(card_json, label="每日情报")
    logging.info("QQ 每日情报推送完成：%d 张", sent)


if __name__ == "__main__":
    main()
