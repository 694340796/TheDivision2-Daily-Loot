# -*- coding: utf-8 -*-
"""构建黑盒原生卡片：服务器维护与 SHD 每日目标掉落分开展示。"""
from __future__ import annotations

import json
import re
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo
from urllib.parse import quote

PROJECT_ROOT = Path(__file__).resolve().parents[1]
DATA_PATH = PROJECT_ROOT / "全境封锁2恶化掉落" / "每日掉落.json"
MAINTENANCE_PATH = PROJECT_ROOT / "data" / "server_maintenance.json"
ICON_BASE_URL = "https://agenthub.fans/assets/db/img/"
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
    """仅使用每日 JSON icons 精确映射，不搜索、不猜测图标。"""
    filename = icons.get(loot)
    if not isinstance(filename, str) or not filename.strip():
        return None
    return ICON_BASE_URL + quote(filename.strip().lstrip("/"), safe="/._-")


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
    """去掉原公告中的日期、时间和时长信息，只保留需要翻译的说明正文。"""
    raw = str(text or "").replace("\r", "")
    kept = []
    date_time_line = re.compile(
        r"(?:\\bdate\\b|\\bposted\\b|\\bpublished\\b|\\btime\\b|"
        r"\\bmaintenance (?:starts?|begins?|ends?|date|time)\\b|"
        r"\\bdowntime\\b|\\bduration\\b|"
        r"\\b\\d{1,2}:\\d{2}\\b|"
        r"\\b\\d{4}[-/]\\d{1,2}[-/]\\d{1,2}\\b|"
        r"\\b(?:jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|jun(?:e)?|"
        r"jul(?:y)?|aug(?:ust)?|sep(?:tember)?|oct(?:ober)?|nov(?:ember)?|"
        r"dec(?:ember)?)\\s+\\d{1,2}(?:,?\\s+\\d{4})?\\b)",
        re.IGNORECASE,
    )
    for line in raw.splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        if date_time_line.search(stripped):
            continue
        kept.append(stripped)
    return clean_text(" ".join(kept))


def translate_announcement_to_chinese(text: object) -> str:
    """使用 LibreTranslate（热门开源翻译 API 项目）的多个公共实例依次翻译。"""
    source = clean_text(text)
    if not source:
        return "暂无公告内容。"

    import urllib.request

    # LibreTranslate 基于开源 Argos Translate；公共实例可能限流或临时不可用。
    endpoints = (
        "https://translate.argosopentech.com/translate",
        "https://libretranslate.de/translate",
        "https://translate.mentality.rip/translate",
        "https://trans.zillyhuhn.com/translate",
    )
    body = json.dumps({
        "q": source,
        "source": "en",
        "target": "zh",
        "format": "text",
    }, ensure_ascii=False).encode("utf-8")

    for endpoint in endpoints:
        try:
            request = urllib.request.Request(
                endpoint,
                data=body,
                headers={
                    "Content-Type": "application/json",
                    "User-Agent": "TheDivision2-Daily-Loot/1.0",
                },
                method="POST",
            )
            with urllib.request.urlopen(request, timeout=8) as response:
                payload = json.loads(response.read().decode("utf-8"))
            translated = str(payload.get("translatedText") or "").strip()
            if translated and translated.lower() != source.lower():
                return translated
        except Exception:
            continue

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
    announcement_body = announcement_body_without_date_time(maintenance.get("announcement", ""))
    translated = translate_announcement_to_chinese(announcement_body)
    modules.append({"type": "section", "paragraph": [{"type": "markdown", "text": "**维护公告（中文）**\\n\\n" + translated}]})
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
