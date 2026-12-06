#!/usr/bin/env python3
"""Discover and download all ProtoTrack Division 2 icons in selected asset folders.

Categories: weapons, gearsets, gear, brandsets.
The crawler discovers image paths from ProtoTrack pages and its sitemap;
it does not rely on a manually maintained list of filenames.
"""
from __future__ import annotations

import concurrent.futures
import json
import re
import sys
import time
import xml.etree.ElementTree as ET
from pathlib import Path
from urllib.parse import urljoin, urlparse, unquote

import requests
from bs4 import BeautifulSoup

BASE = "https://prototrack.gg/"
OUT = Path("assets/icons")
CATEGORIES = ("weapons", "gearsets", "gear", "brandsets")
USER_AGENT = "Mozilla/5.0 (compatible; TheDivision2IconArchive/1.0)"
TIMEOUT = 30
PATH_RE = re.compile(
    r"""(?:https?:)?//prototrack\.gg)?/?assets/division2/(weapons|gearsets|gear|brandsets)/([^\s"'<>\\)]+?\.(?:png|webp|svg))(?:\?[^\s"'<>\\)]*)?""",
    re.I,
)
# Pages likely to contain category artwork; sitemap discovery adds the rest.
SEED_PAGES = (
    "division2-sets.php",
    "named-weapons.php",
    "gear-talents.php",
    "exotic-gear.php",
    "named-gear.php",
)

session = requests.Session()
session.headers.update({"User-Agent": USER_AGENT})


def get(url: str) -> requests.Response | None:
    try:
        response = session.get(url, timeout=TIMEOUT)
        response.raise_for_status()
        return response
    except requests.RequestException as exc:
        print(f"[WARN] GET failed: {url}: {exc}", file=sys.stderr)
        return None


def sitemap_pages() -> list[str]:
    pages: set[str] = set()
    response = get(urljoin(BASE, "sitemap.xml"))
    if not response:
        return []
    try:
        root = ET.fromstring(response.content)
    except ET.ParseError:
        return []
    locs = [node.text.strip() for node in root.iter() if node.tag.endswith("loc") and node.text]
    # Support both a sitemap index and a regular sitemap.
    for loc in locs:
        if loc.lower().endswith(".xml"):
            child = get(loc)
            if not child:
                continue
            try:
                child_root = ET.fromstring(child.content)
                pages.update(
                    node.text.strip()
                    for node in child_root.iter()
                    if node.tag.endswith("loc") and node.text
                    and "prototrack.gg" in node.text
                )
            except ET.ParseError:
                pass
        elif "prototrack.gg" in loc:
            pages.add(loc)
    return sorted(pages)


def image_paths_from(text: str) -> set[tuple[str, str]]:
    found: set[tuple[str, str]] = set()
    # Normalize common escaped slash forms found in inline JS.
    text = text.replace(r"\/", "/").replace(r"\u002f", "/")
    for match in PATH_RE.finditer(text):
        category = match.group(1).lower()
        filename = unquote(match.group(2).split("?")[0])
        filename = filename.replace("%2F", "/")
        if "/" in filename or filename in ("", ".", ".."):
            continue
        found.add((category, filename))
    return found


def inspect_page(url: str) -> set[tuple[str, str]]:
    response = get(url)
    if not response:
        return set()
    found = image_paths_from(response.text)
    soup = BeautifulSoup(response.text, "html.parser")
    for tag in soup.find_all(["img", "source"]):
        for attr in ("src", "data-src", "data-original", "srcset"):
            value = tag.get(attr)
            if value:
                found.update(image_paths_from(value))
    return found


def download_one(item: tuple[str, str]) -> tuple[str, bool, str]:
    category, filename = item
    relative = f"assets/division2/{category}/{filename}"
    url = urljoin(BASE, relative)
    response = get(url)
    if not response:
        return relative, False, "request failed"
    data = response.content
    content_type = response.headers.get("Content-Type", "").lower()
    ext = Path(filename).suffix.lower()
    if ext == ".png" and not data.startswith(b"\x89PNG\r\n\x1a\n"):
        return relative, False, f"not a PNG (content-type={content_type}, bytes={len(data)})"
    if ext == ".webp" and not data.startswith(b"RIFF"):
        return relative, False, "not a WebP"
    if ext == ".svg" and b"<svg" not in data[:2048].lower():
        return relative, False, "not an SVG"
    target = OUT / category / filename
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(data)
    return str(target), True, f"{len(data)} bytes"


def main() -> int:
    print("[1/3] Discovering ProtoTrack pages from sitemap...")
    pages = set(sitemap_pages())
    pages.update(urljoin(BASE, p) for p in SEED_PAGES)
    print(f"      Pages queued: {len(pages)}")

    print("[2/3] Scanning pages for icon references...")
    discovered: set[tuple[str, str]] = set()
    with concurrent.futures.ThreadPoolExecutor(max_workers=6) as pool:
        for result in pool.map(inspect_page, sorted(pages)):
            discovered.update(result)

    counts = {category: 0 for category in CATEGORIES}
    for category, _ in discovered:
        counts[category] += 1
    print(f"      Discovered {len(discovered)} unique icons: {counts}")

    if not discovered:
        print("No matching icon URLs were discovered. Check ProtoTrack page structure.", file=sys.stderr)
        return 1

    print("[3/3] Downloading and validating every discovered icon...")
    ok = []
    failed = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=5) as pool:
        for path, success, detail in pool.map(download_one, sorted(discovered)):
            print(f"  {'OK' if success else 'FAIL'} {path} ({detail})")
            (ok if success else failed).append(path)

    inventory = {
        "source": "https://prototrack.gg/",
        "categories": CATEGORIES,
        "discovered_count": len(discovered),
        "downloaded_count": len(ok),
        "failed_count": len(failed),
        "files": sorted(ok),
        "failed": sorted(failed),
    }
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "inventory.json").write_text(
        json.dumps(inventory, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )

    print(f"\nFinished: {len(ok)} downloaded, {len(failed)} failed.")
    print("Inventory: assets/icons/inventory.json")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
