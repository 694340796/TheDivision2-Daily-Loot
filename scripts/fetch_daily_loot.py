# -*- coding: utf-8 -*-
"""Fetch ProtoTrack's English daily loot text and translate it with the preserved Chinese reference."""
from __future__ import annotations

import json
import logging
import os
import re
import time
import urllib.request
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

SOURCE_URL = "https://prototrack.gg/target-loot/target-loot-current.txt"
OUTPUT = Path("全境封锁2恶化掉落/每日掉落.json")
REFERENCE = Path("data/loot_translation_zh.json")
TZ = ZoneInfo("Asia/Shanghai")
RETRIES = max(1, int(os.getenv("LOOT_RETRIES", "5")))
RETRY_SECONDS = max(1, int(os.getenv("LOOT_RETRY_SECONDS", "60")))
MISSION_ZH = {
    "The Pentagon": "五角大楼",
    "DARPA Research Labs": "国防高级研究计划局研究实验室",
    "District Union Arena": "联邦急难地下碉堡",
    "Roosevelt Island": "罗斯福岛",
    "Space Administration HQ": "太空管理局总部",
}
CATEGORY_ZH = {"Weapons": "武器", "Gear": "装备"}
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("daily-loot-fetch")


def preserve_chinese_reference() -> dict:
    """首次切换数据源前，从旧中文数据中单独保存 labels_en/icons。"""
    if REFERENCE.exists():
        saved = json.loads(REFERENCE.read_text(encoding="utf-8"))
        if isinstance(saved, dict) and isinstance(saved.get("labels_en"), dict):
            return saved
    if not OUTPUT.exists():
        raise FileNotFoundError("找不到原每日掉落 JSON，无法提取并保存原中文参考")
    old = json.loads(OUTPUT.read_text(encoding="utf-8-sig"))
    labels = old.get("labels_en")
    if not isinstance(labels, dict) or not labels:
        raise ValueError("旧每日掉落文件没有 labels_en，拒绝覆盖以免丢失中文参考")
    reference = {
        "description": "从切换数据源前的每日掉落文件保存的中文对照；中文键对应英文原名。",
        "labels_en": labels,
        "icons": old.get("icons", {}) if isinstance(old.get("icons"), dict) else {},
        "mission_zh": MISSION_ZH,
        "category_zh": CATEGORY_ZH,
    }
    REFERENCE.parent.mkdir(parents=True, exist_ok=True)
    REFERENCE.write_text(json.dumps(reference, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    log.info("已将原中文参考单独保存到 %s", REFERENCE)
    return reference


def fetch_text() -> str:
    url = SOURCE_URL + "?_=" + str(int(time.time() * 1000))
    request = urllib.request.Request(url, headers={
        "User-Agent": "TheDivision2-DailyLoot-GitHubActions/1.0",
        "Accept": "text/plain",
        "Cache-Control": "no-cache, no-store, max-age=0",
    })
    with urllib.request.urlopen(request, timeout=30) as response:
        return response.read().decode("utf-8-sig")


def parse_text(text: str, reference: dict) -> dict:
    translations = {str(en).strip(): str(zh).strip()
                    for zh, en in reference.get("labels_en", {}).items()
                    if isinstance(en, str) and str(zh).strip()}
    missions = {**MISSION_ZH, **reference.get("mission_zh", {})}
    categories = {**CATEGORY_ZH, **reference.get("category_zh", {})}
    date_match = re.search(r"(?im)^Date:\s*(\d{4}-\d{2}-\d{2})\s*$", text)
    if not date_match:
        raise ValueError("源文本中找不到有效 Date")
    date = date_match.group(1)
    section = ""
    current = []
    vendor = []
    for raw in text.splitlines():
        line = raw.strip()
        if line.lower() == "missions:":
            section = "missions"
            continue
        if line.lower() == "vendor caches:":
            section = "vendor"
            continue
        if not line.startswith("- "):
            continue
        entry = line[2:].strip()
        if section == "missions":
            if ":" not in entry:
                raise ValueError(f"无法解析任务掉落行：{entry}")
            mission, loot = [part.strip() for part in entry.split(":", 1)]
            current.append({
                "mission": missions.get(mission, mission),
                "loot": translations.get(loot, loot),
                "category": "装备组" if translations.get(loot, loot) not in ("面具", "枪套", "手套", "胸甲", "背包", "护膝") else "装备类型",
                "mission_en": mission,
                "loot_en": loot,
            })
        elif section == "vendor":
            if ":" not in entry:
                raise ValueError(f"无法解析贮藏箱行：{entry}")
            kind, item = [part.strip() for part in entry.split(":", 1)]
            vendor.append([date, categories.get(kind, kind), translations.get(item, item)])
    if not current:
        raise ValueError("源文本没有 Missions 掉落记录")
    return {
        "snapshot_date": date,
        "source_url": SOURCE_URL,
        "rotation": re.search(r"(?im)^Rotation:\s*(.+)$", text).group(1).strip() if re.search(r"(?im)^Rotation:\s*(.+)$", text) else "",
        "current": current,
        "vendor": vendor,
        "icons": reference.get("icons", {}),
        "_github_fetched_at": datetime.now(TZ).isoformat(timespec="seconds"),
    }


def main() -> None:
    OUTPUT.parent.mkdir(parents=True, exist_ok=True)
    last_error = None
    for attempt in range(1, RETRIES + 1):
        try:
            reference = preserve_chinese_reference()
            payload = parse_text(fetch_text(), reference)
            content = json.dumps(payload, ensure_ascii=False, indent=2) + "\n"
            OUTPUT.write_text(content, encoding="utf-8")
            log.info("已更新 %s：日期=%s，记录数=%s", OUTPUT, payload["snapshot_date"], len(payload["current"]))
            return
        except Exception as exc:
            last_error = exc
            log.warning("第 %d/%d 次获取失败：%s", attempt, RETRIES, exc)
            if attempt < RETRIES:
                time.sleep(RETRY_SECONDS)
    raise RuntimeError(f"连续 {RETRIES} 次获取失败，未更新每日掉落：{last_error}")


if __name__ == "__main__":
    main()
