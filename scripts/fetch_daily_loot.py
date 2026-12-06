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
        "mission_zh": {},
        "mission_codes": {},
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
    translations = {str(en).strip(): str(zh).strip() for zh, en in reference.get("labels_en", {}).items() if isinstance(en, str) and str(zh).strip()}
    translations.update({"Ortiz Exuro": "奥提兹：燃烬", "Palisade Steelworks": "栅状钢铁", "Airaldi Holdings": "阿尔拉蒂企业", "Virtuoso": "大师", "Shotgun": "霰弹枪", "LMGs": "轻机枪", "Gloves": "手套"})
    weapon_types = {"Shotgun", "Shotguns", "SMG", "SMGs", "Assault Rifle", "Assault Rifles", "Rifle", "Rifles", "LMG", "LMGs", "Pistol", "Pistols", "Marksman Rifle", "Marksman Rifles"}
    missions = {str(en).strip(): str(zh).strip() for en, zh in reference.get("mission_zh", {}).items() if isinstance(zh, str) and str(en).strip()}
    mission_codes = {str(code).strip(): str(en).strip() for code, en in reference.get("mission_codes", {}).items() if isinstance(en, str) and str(code).strip()}
    categories = {**CATEGORY_ZH, **reference.get("category_zh", {})}
    date_match = re.search(r"(?im)^Date:\s*(\d{4}-\d{2}-\d{2})\s*$", text)
    if not date_match:
        date_match = re.search(r"(?i)Daily Escalation Target Loot Date:\s*(\d{4}-\d{2}-\d{2})", text)
    if not date_match:
        raise ValueError(f"源文本中找不到有效日期；原文前 300 字：{text[:300]!r}")
    date = date_match.group(1)
    mission_block = re.search(r"(?ims)^Missions:\s*\n(.*?)(?=^Vendor Caches:|^Last updated:|^Source:|\Z)", text)
    vendor_block = re.search(r"(?ims)^Vendor Caches:\s*\n(.*?)(?=^Last updated:|^Source:|\Z)", text)
    current, vendor = [], []
    if mission_block:
        for mission, loot in re.findall(r"(?m)^\s*-\s*([^:\n]+):\s*([^\n]+)", mission_block.group(1)):
            mission, loot = mission.strip(), loot.strip()
            mission_en = mission_codes.get(mission, mission)
            mission_zh = missions.get(mission_en, mission_en)
            translated = translations.get(loot, translations.get(loot.rstrip("s"), loot))
            current.append({"mission": mission_zh, "loot": translated,
                            "category": "武器类型" if loot in weapon_types else "装备组",
                            "mission_en": mission, "loot_en": loot})
    if vendor_block:
        for kind, item in re.findall(r"(?m)^\s*-\s*([^:\n]+):\s*([^\n]+)", vendor_block.group(1)):
            kind, item = kind.strip(), item.strip()
            translated = translations.get(item, translations.get(item.rstrip("s"), item))
            vendor.append([date, categories.get(kind, kind), translated])
    if not current:
        raise ValueError(f"源文本没有解析到 Missions 记录；原文前 500 字：{text[:500]!r}")
    rotation_match = re.search(r"(?im)^Rotation:\s*(.+)$", text)
    return {"snapshot_date": date, "source_url": SOURCE_URL, "rotation": rotation_match.group(1).strip() if rotation_match else "",
            "current": current, "vendor": vendor, "icons": reference.get("icons", {}),
            "_github_fetched_at": datetime.now(TZ).isoformat(timespec="seconds")}


def main() -> None:
    OUTPUT.parent.mkdir(parents=True, exist_ok=True)
    last_error = None
    for attempt in range(1, RETRIES + 1):
        try:
            reference = preserve_chinese_reference()
            payload = parse_text(fetch_text(), reference)

            # 首次获取必须是北京时间今天的数据；若日期不符，等待 60 秒后只补抓一次。
            today = datetime.now(TZ).date().isoformat()
            if payload["snapshot_date"] != today:
                first_date = payload["snapshot_date"]
                log.warning(
                    "首次获取的掉落日期不是今天：源日期=%s，北京日期=%s；等待 60 秒后再次获取（第二次不再校验日期）",
                    first_date, today,
                )
                time.sleep(60)
                payload = parse_text(fetch_text(), reference)
                log.info(
                    "第二次获取完成：源日期=%s（按要求不再校验日期）",
                    payload["snapshot_date"],
                )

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
