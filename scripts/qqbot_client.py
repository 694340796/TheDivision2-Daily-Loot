# -*- coding: utf-8 -*-
"""QQ 官方机器人群聊定时推送客户端（仅 HTTP API，不运行 WebSocket）。"""
from __future__ import annotations

import json
import logging
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

log = logging.getLogger("qqbot")

TOKEN_URL = "https://bots.qq.com/app/getAppAccessToken"
API_BASE = "https://api.sgroup.qq.com"


class QQBotError(RuntimeError):
    pass


def is_configured() -> bool:
    return all(os.getenv(name, "").strip() for name in (
        "QQ_BOT_APP_ID", "QQ_BOT_APP_SECRET", "QQ_GROUP_OPENID"
    ))


def _request_json(url: str, payload: dict[str, Any] | None = None, headers: dict[str, str] | None = None) -> dict[str, Any]:
    data = None if payload is None else json.dumps(payload, ensure_ascii=False).encode("utf-8")
    request = urllib.request.Request(
        url,
        data=data,
        headers={
            "Accept": "application/json",
            "Content-Type": "application/json",
            "User-Agent": "TheDivision2-Daily-Loot/1.0",
            **(headers or {}),
        },
        method="GET" if payload is None else "POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=15) as response:
            raw = response.read().decode("utf-8", errors="replace")
            result = json.loads(raw) if raw else {}
            if not isinstance(result, dict):
                raise QQBotError(f"QQ API 返回了非对象 JSON：{raw[:500]}")
            return result
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8", errors="replace")
        try:
            detail = json.loads(raw)
        except json.JSONDecodeError:
            detail = raw
        raise QQBotError(f"QQ API HTTP {exc.code}: {detail}") from exc
    except urllib.error.URLError as exc:
        raise QQBotError(f"QQ API 网络请求失败：{exc.reason}") from exc


def get_access_token() -> str:
    app_id = os.environ["QQ_BOT_APP_ID"].strip()
    app_secret = os.environ["QQ_BOT_APP_SECRET"].strip()
    result = _request_json(TOKEN_URL, {
        "appId": app_id,
        "clientSecret": app_secret,
    })
    token = str(result.get("access_token") or "").strip()
    if not token:
        raise QQBotError(f"获取 QQ Access Token 失败：{result}")
    return token


def _plain_text(markdown: str) -> str:
    text = markdown.replace("\\r", "")
    text = re.sub(r"!?\\[([^\\]]*)\\]\\([^)]*\\)", r"\\1", text)
    text = re.sub(r"\\*\\*(.*?)\\*\\*", r"\\1", text, flags=re.S)
    text = re.sub(r"(?<!\\*)\\*(?!\\*)(.*?)\\*(?!\\*)", r"\\1", text, flags=re.S)
    text = re.sub(r"`([^`]*)`", r"\\1", text)
    text = re.sub(r"^\\s*[-•]\\s*", "• ", text, flags=re.M)
    return text.strip()


def card_to_text(card: dict[str, Any]) -> str:
    """将现有黑盒卡片结构转换为 QQ 普通文本；图片/倒计时组件不伪造。"""
    lines: list[str] = []
    for module in card.get("modules", []):
        if not isinstance(module, dict):
            continue
        if module.get("type") == "header":
            header = module.get("content") or {}
            title = str(header.get("text") or "").strip()
            if title:
                lines.append(title)
        for paragraph in module.get("paragraph", []):
            if not isinstance(paragraph, dict):
                continue
            value = paragraph.get("text")
            if value:
                clean = _plain_text(str(value))
                if clean:
                    lines.append(clean)
        if module.get("type") == "countdown":
            continue
    # 去除相邻空行并限制单条文本长度。
    output = "\\n".join(line for line in lines if line).strip()
    if len(output) > 3800:
        output = output[:3780].rstrip() + "\\n……（内容过长，已截断）"
    return output


def send_group_text(token: str, group_openid: str, content: str) -> dict[str, Any]:
    group = urllib.parse.quote(group_openid, safe="")
    result = _request_json(
        f"{API_BASE}/v2/groups/{group}/messages",
        {"content": content, "msg_type": 0},
        {
            "Authorization": f"QQBot {token}",
            "X-Union-Appid": os.environ["QQ_BOT_APP_ID"].strip(),
        },
    )
    if result.get("code") not in (None, 0, "0"):
        raise QQBotError(f"QQ 群消息发送失败：{result}")
    return result


def send_qq_cards(card_json: str, label: str = "情报") -> int:
    """发送卡片列表。未配置 QQ Secrets 时跳过；已配置但 API 失败时抛错。"""
    if not is_configured():
        log.info("未配置完整 QQ_BOT_APP_ID / QQ_BOT_APP_SECRET / QQ_GROUP_OPENID，跳过 QQ 推送")
        return 0

    try:
        payload = json.loads(card_json)
    except json.JSONDecodeError as exc:
        raise QQBotError("待发送的卡片 JSON 格式无效") from exc
    cards = payload.get("data") if isinstance(payload, dict) else None
    if not isinstance(cards, list):
        raise QQBotError("待发送卡片缺少 data 数组")

    token = get_access_token()
    group_openid = os.environ["QQ_GROUP_OPENID"].strip()
    sent = 0
    for index, card in enumerate(cards, 1):
        if not isinstance(card, dict):
            continue
        text = card_to_text(card)
        if not text:
            continue
        try:
            result = send_group_text(token, group_openid, text)
            sent += 1
            log.info("QQ 群推送成功：%s，第 %d/%d 张，message_id=%s", label, index, len(cards), result.get("id", ""))
        except QQBotError as exc:
            message = str(exc)
            if "40034105" in message:
                message += "；QQ 平台拒绝主动推送（40034105），请检查机器人主动推送权限/平台当前策略。"
            raise QQBotError(message) from exc
        if index < len(cards):
            time.sleep(0.8)
    return sent
