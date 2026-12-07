# -*- coding: utf-8 -*-
"""构建黑盒原生卡片：服务器维护与 SHD 每日目标掉落分开展示。"""
from __future__ import annotations

import json
import logging
import re
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo
from urllib.parse import quote

PROJECT_ROOT = Path(__file__).resolve().parents[1]
DATA_PATH = PROJECT_ROOT / "全境封锁2恶化掉落" / "每日掉落.json"
MAINTENANCE_PATH = PROJECT_ROOT / "data" / "server_maintenance.json"
ICON_BASE_URL = "https://v4.gh-proxy.org/https://raw.githubusercontent.com/694340796/TheDivision2-Daily-Loot/main/ico/"
ICON_DIR = PROJECT_ROOT / "ico"
BEIJING = ZoneInfo("Asia/Shanghai")
MAINTENANCE_MAX_AGE_SECONDS = 7 * 24 * 60 * 60
MAINTENANCE_FUTURE_SKEW_SECONDS = 10 * 60


def locate_records(payload: dict) -> list[dict]:
    candidates = [payload]
    for key in ("data", "result"):
        nested = payload.get(key)
        if isinstance(nested, dict):
            candidates.append(nested)
    for item in candidates:
        for key in ("current", "missions", "items"):
            rows = item.get(key)
            if isinstance(rows, list) and rows:
                return [row for row in rows if isinstance(row, dict)]
    raise ValueError(f"{DATA_PATH} 中没有非空掉落记录数组")


def clean_text(value: object) -> str:
    return " ".join(str(value).replace("\r", " ").replace("\n", " ").split())


def pick(record: dict, *keys: str, default: str = "未知") -> str:
    for key in keys:
        value = record.get(key)
        if value not in (None, "", [], {}):
            if isinstance(value, list):
                return "、".join(str(x) for x in value)
            if isinstance(value, dict):
                return str(value.get("name") or value.get("zh") or default)
            return str(value)
    return default


def resolve_icon_url(icons: dict, loot: str) -> str | None:
    """只从仓库 ico/ 目录解析图标，绝不回退到旧网络图标源。"""
    candidates = [f"{loot}.png", f"{loot}.webp", f"{loot}.jpg", f"{loot}.jpeg"]
    mapped = icons.get(loot)
    if isinstance(mapped, str) and mapped.strip():
        candidates.append(Path(mapped.strip()).name)

    # 文件名精确匹配；优先使用用户上传的中文名称文件。
    for filename in candidates:
        if (ICON_DIR / filename).is_file():
            return ICON_BASE_URL + quote(filename, safe="._-")

    logging.warning("ico/ 中找不到掉落图标：loot=%r candidates=%r", loot, candidates)
    return None


def next_beijing_16_timestamp() -> int:
    """计算北京时间下一个 16:00 的 Unix 时间戳。"""
    now = datetime.now(BEIJING)
    target = now.replace(hour=16, minute=0, second=0, microsecond=0)
    if target <= now:
        target += timedelta(days=1)
    return int(target.timestamp())


def load_maintenance() -> dict:
    if not MAINTENANCE_PATH.is_file():
        return {}
    try:
        data = json.loads(MAINTENANCE_PATH.read_text(encoding="utf-8-sig"))
        return data if isinstance(data, dict) else {}
    except (OSError, json.JSONDecodeError):
        return {}


def is_recent_maintenance(maintenance: dict, now_ts: int) -> bool:
    """旧公告、缺少发布时间或明显来自未来的数据一律不作为当前状态。"""
    timestamp = maintenance.get("post_timestamp")
    if not isinstance(timestamp, (int, float)):
        return False
    age = now_ts - int(timestamp)
    return -MAINTENANCE_FUTURE_SKEW_SECONDS <= age <= MAINTENANCE_MAX_AGE_SECONDS


def announcement_body_without_date_time(text: object) -> str:
    """剔除 X 公告的字幕样式、日期/时长标题，只保留维护正文并保留换行。"""
    value = str(text or "").replace("\r\n", "\n").replace("\r", "\n")
    value = re.sub(r"\{\\[^}]*\}", "", value)
    value = re.sub(r"\\N", "\n", value)

    # 从“维护将包括”正文起始处切掉前面的重复日期、时长等标题。
    marker = re.search(
        r"(?i)(?:maintenance\s+(?:will\s+)?include(?:s|d)?|maintenance\s+includes?|维护(?:内容)?将包括|本次维护将包括)\s*[:：]?",
        value,
    )
    if marker:
        value = "🔸本次维护将包括：\n" + value[marker.end():]

    # 删除日期、时间及维护时长片段，不删除正文整行。
    patterns = (
        r"(?i)\b(?:jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|jun(?:e)?|jul(?:y)?|aug(?:ust)?|sep(?:tember)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)\s+\d{1,2}(?:st|nd|rd|th)?(?:,?\s+\d{4})?\b",
        r"\b\d{4}[-/]\d{1,2}[-/]\d{1,2}\b",
        r"\b\d{1,2}:\d{2}\s*(?:AM|PM)?\s*(?:UTC|GMT|CET|CEST|ET|EST|EDT|PT|PST|PDT)?\b",
        r"\b\d{1,2}\s*(?:AM|PM)\s*(?:UTC|GMT|CET|CEST|ET|EST|EDT|PT|PST|PDT)\b",
        r"(?i)\b(?:for|lasting|estimated)\s+\d+(?:\.\d+)?\s*(?:hours?|hrs?|minutes?|mins?)\b",
        r"(?i)\b(?:monday|tuesday|wednesday|thursday|friday|saturday|sunday)(?:\s*[,、]\s*(?:monday|tuesday|wednesday|thursday|friday|saturday|sunday))*\b",
    )
    for pattern in patterns:
        value = re.sub(pattern, "", value)

    lines = []
    for line in value.split("\n"):
        line = re.sub(r"^\s*[-*•]\s*", "- ", line)
        line = re.sub(r"[ \t]+", " ", line).strip()
        if line:
            lines.append(line)
    return "\n".join(lines).strip()


def translate_announcement_to_chinese(text: object) -> str:
    """沿用用户提供的 LibreTranslate 实例目录 + 备用实例的翻译方式。"""
    source = str(text or "").strip()
    if not source:
        return "暂无公告内容。"

    import urllib.error
    import urllib.request

    directory_url = "https://raw.githubusercontent.com/shadersmods/libretranslate-remote-database/main/data/open.json"
    fallback_urls = ["https://127903.xyz"]
    instances = []
    try:
        request = urllib.request.Request(
            directory_url,
            headers={"Accept": "application/json", "User-Agent": "TheDivision2-MaintenanceBot/1.0"},
        )
        with urllib.request.urlopen(request, timeout=10) as response:
            directory = json.loads(response.read().decode("utf-8"))
        checked_at = datetime.fromisoformat(
            str(directory.get("generated_at") or directory.get("checked_at") or "").replace("Z", "+00:00")
        )
        if (datetime.now(checked_at.tzinfo) - checked_at).total_seconds() <= 48 * 3600:
            for item in directory.get("instances", []):
                url = str(item.get("url") or "").rstrip("/")
                languages = item.get("languages") or []
                english = next((lang for lang in languages if lang.get("code") == "en"), {})
                targets = english.get("targets") or []
                target = "zh-Hans" if "zh-Hans" in targets else ("zh" if "zh" in targets else None)
                if url.startswith("https://") and target:
                    instances.append((url, target))
    except Exception as exc:
        logging.warning("LibreTranslate 实例目录不可用：%s", exc)

    for url in fallback_urls:
        if url.startswith("https://"):
            instances.append((url.rstrip("/"), "zh-Hans"))

    seen = set()
    for base_url, target in instances:
        if base_url in seen:
            continue
        seen.add(base_url)
        try:
            body = json.dumps({
                "q": source,
                "source": "en",
                "target": target,
                "format": "text",
            }, ensure_ascii=False).encode("utf-8")
            request = urllib.request.Request(
                base_url + "/translate",
                data=body,
                headers={
                    "Content-Type": "application/json",
                    "Accept": "application/json",
                    "User-Agent": "TheDivision2-MaintenanceBot/1.0",
                },
                method="POST",
            )
            with urllib.request.urlopen(request, timeout=12) as response:
                payload = json.loads(response.read().decode("utf-8"))
            translated = str(payload.get("translatedText") or "").strip()
            if translated and translated.lower() != source.lower():
                return translated
        except Exception as exc:
            logging.warning("LibreTranslate 实例翻译失败（%s）：%s", base_url, exc)

    return "中文翻译暂不可用。"


def build_maintenance_card(maintenance: dict, now_ts: int) -> dict:
    modules = [
        {"type": "header", "content": {"type": "plain-text", "text": "🛠️ SHD  |  服务器维护"}},
    ]

    # 只在公告仍有效且预计维护结束时间尚未到达时显示维护倒计时。
    end_ts = maintenance.get("countdown_end_time")
    if (
        not is_recent_maintenance(maintenance, now_ts)
        or not isinstance(end_ts, (int, float))
        or int(end_ts) <= now_ts
    ):
        modules.append({"type": "section", "paragraph": [{"type": "markdown", "text": "无维护公告"}]})
        return {"type": "card", "border_color": "#F36B21", "size": "medium", "modules": modules}

    start_ts = maintenance.get("maintenance_start_timestamp")
    duration = maintenance.get("duration_text") or "未知"
    post_date = maintenance.get("post_date_beijing") or "未知"
    start_text = maintenance.get("maintenance_start_beijing") or "未公布"
    end_text = maintenance.get("maintenance_end_beijing")

    end_ts = int(end_ts)
    if isinstance(start_ts, (int, float)) and int(start_ts) > now_ts:
        start_ts = int(start_ts)
        details = (
            f"🗓️ **发帖日期：** {post_date}（北京时间）\n\n"
            f"⏰ **预计维护开始：** {start_text}（北京时间）\n\n"
            + (f"🏁 **预计维护结束时间：** {end_text}（北京时间）\n\n" if end_text else "")
            + f"⌛ **预计维护时长：** {duration}"
        )
        modules.append({"type": "section", "paragraph": [{"type": "markdown", "text": details}]})
        modules.append({"type": "section", "paragraph": [{"type": "markdown", "text": "**距离维护开始**"}]})
        modules.append({"type": "countdown", "mode": "default", "end_time": start_ts})
    else:
        details = (
            f"🗓️ **发帖日期：** {post_date}（北京时间）\n\n"
            f"⏰ **维护开始时间：** {start_text}（北京时间）\n\n"
            + (f"🏁 **预计维护结束时间：** {end_text}（北京时间）\n\n" if end_text else "")
            + f"⌛ **预计维护时长：** {duration}"
        )
        modules.append({"type": "section", "paragraph": [{"type": "markdown", "text": details}]})

    modules.append({"type": "section", "paragraph": [{"type": "markdown", "text": "**距离预计维护结束**"}]})
    modules.append({"type": "countdown", "mode": "default", "end_time": end_ts})
    return {"type": "card", "border_color": "#F36B21", "size": "medium", "modules": modules}


def build_loot_card(payload: dict, rows: list[dict], icons: dict, subscription: bool) -> dict:
    summary = [
        "**THE DIVISION 2  /  SHD FIELD INTEL**",
        f"📅 **情报日期：** {clean_text(payload.get('snapshot_date') or '日期未知')}",
    ]
    if subscription:
        summary.append("✅ **订阅状态：** 已开启每日自动情报")

    modules = [
        {"type": "header", "content": {"type": "plain-text", "text": "🟠 SHD  |  每日目标掉落"}},
        {"type": "section", "paragraph": [{"type": "markdown", "text": "\n\n".join(summary)}]},
        {"type": "countdown", "mode": "calendar", "end_time": next_beijing_16_timestamp()},
    ]

    for index, row in enumerate(rows, 1):
        mission = clean_text(pick(row, "mission", "mission_name", "name", "副本", "副本名称", default="未知行动区域"))
        code = clean_text(pick(row, "mission_code", "code", default=""))
        loot = clean_text(pick(row, "loot", "target_loot", "targetLoot", "item", "装备", "掉落装备", default="未知掉落"))
        category = clean_text(pick(row, "category", "loot_type", "type", "item_type", "装备类型", default="未分类"))

        title = f"**{index:02d}  {mission}**"
        if code:
            title += f"  ·  {code}"
        modules.append({"type": "section", "paragraph": [{"type": "markdown", "text": title}]})

        detail = f"🎁 **目标掉落：** {loot}\n\n🏷️ **装备分类：** {category}"
        image_url = resolve_icon_url(icons, loot)
        if image_url:
            modules.append({
                "type": "section",
                "paragraph": [
                    {"type": "markdown", "text": detail},
                    {"type": "image", "url": image_url, "size": "small"},
                ],
            })
        else:
            modules.append({"type": "section", "paragraph": [{"type": "markdown", "text": detail}]})

    return {"type": "card", "border_color": "#F36B21", "size": "medium", "modules": modules}


def build_vendor_card(payload: dict, icons: dict) -> dict:
    """独立原型贮藏箱卡片，只显示快照日期当天的 vendor 数据。"""
    snapshot_date = str(payload.get("snapshot_date") or "")
    vendor_rows = payload.get("vendor") if isinstance(payload.get("vendor"), list) else []
    today_vendor = []

    for vendor_row in vendor_rows:
        if isinstance(vendor_row, (list, tuple)) and len(vendor_row) >= 3:
            vendor_date, crate_name, item_name = vendor_row[0], vendor_row[1], vendor_row[2]
        elif isinstance(vendor_row, dict):
            vendor_date = vendor_row.get("date") or vendor_row.get("day")
            crate_name = vendor_row.get("type") or vendor_row.get("vendor") or vendor_row.get("name")
            item_name = vendor_row.get("item") or vendor_row.get("loot") or vendor_row.get("category")
        else:
            continue
        if str(vendor_date) == snapshot_date and crate_name and item_name:
            today_vendor.append((clean_text(crate_name), clean_text(item_name)))

    modules = [
        {"type": "header", "content": {"type": "plain-text", "text": "🧰 SHD  |  原型贮藏箱"}},
    ]
    if today_vendor:
        for crate_name, item_name in today_vendor:
            detail = f"📦 **{crate_name}：** {item_name}"
            image_url = resolve_icon_url(icons, item_name)
            if image_url:
                modules.append({
                    "type": "section",
                    "paragraph": [
                        {"type": "markdown", "text": detail},
                        {"type": "image", "url": image_url, "size": "small"},
                    ],
                })
            else:
                modules.append({"type": "section", "paragraph": [{"type": "markdown", "text": detail}]})
    else:
        modules.append({"type": "section", "paragraph": [{"type": "markdown", "text": "今日暂无原型贮藏箱数据。"}]})

    return {"type": "card", "border_color": "#F36B21", "size": "medium", "modules": modules}


def build_card_json(subscription: bool = False) -> str:
    """生成黑盒 msg_type 20 原生卡片；维护、每日掉落和原型贮藏箱分开展示。"""
    if not DATA_PATH.is_file():
        raise FileNotFoundError(f"每日掉落文件不存在：{DATA_PATH}")
    payload = json.loads(DATA_PATH.read_text(encoding="utf-8-sig"))
    if not isinstance(payload, dict):
        raise ValueError("每日掉落 JSON 根节点格式错误")
    rows = locate_records(payload)
    icons = payload.get("icons") if isinstance(payload.get("icons"), dict) else {}
    now_ts = int(datetime.now(BEIJING).timestamp())

    maintenance = load_maintenance()
    maintenance_card = build_maintenance_card(maintenance, now_ts)
    loot_card = build_loot_card(payload, rows, icons, subscription)
    vendor_card = build_vendor_card(payload, icons)
    return json.dumps({"data": [maintenance_card, loot_card, vendor_card]}, ensure_ascii=False, separators=(",", ":"))


def build_markdown(subscription: bool = False) -> str:
    """保留旧接口兼容性。"""
    card = json.loads(build_card_json(subscription))
    lines = []
    for item in card["data"]:
        for module in item.get("modules", []):
            for paragraph in module.get("paragraph", []):
                if paragraph.get("type") == "markdown":
                    lines.append(paragraph.get("text", ""))
    return "\n\n".join(lines)
