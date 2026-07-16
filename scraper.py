#!/usr/bin/env python3
"""Fetch CUPL School of Foreign Studies notices."""

from __future__ import annotations

import csv
import datetime as dt
import hashlib
import html
import http.cookiejar
import json
import re
import sys
import time
import urllib.parse
import urllib.request
from dataclasses import asdict, dataclass
from pathlib import Path


BASE_URL = "https://wgyxy.cupl.edu.cn"
USER_AGENT = "Mozilla/5.0 (compatible; cupl-wgyxy-notice-watch/1.0; +https://github.com/houdemingfagewuzhigong)"
DATA_DIR = Path("data")

SECTIONS = [
    {"name": "通知公告", "path": "zh/collection/announcement.htm"},
    {"name": "新闻动态", "path": "zh/collection/news.htm"},
]


@dataclass
class Notice:
    id: str
    title: str
    date: str
    url: str
    summary: str
    section: str
    source_url: str
    first_seen_at: str
    last_seen_at: str


def now_iso() -> str:
    return dt.datetime.now(dt.timezone.utc).replace(microsecond=0).isoformat()


def request(url: str, data: bytes | None = None, referer: str | None = None) -> urllib.request.Request:
    headers = {"User-Agent": USER_AGENT, "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8"}
    if data is not None:
        headers["Content-Type"] = "application/json"
        headers["Accept"] = "application/json, text/plain, */*"
    if referer:
        headers["Referer"] = referer
    return urllib.request.Request(url, data=data, headers=headers)


def open_with_challenge(url: str) -> str:
    for attempt in range(3):
        jar = http.cookiejar.CookieJar()
        opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar))
        body = opener.open(request(url), timeout=30).read().decode("utf-8", "ignore")
        if "dynamic_challenge" not in body:
            return body
        challenge = re.search(r'challengeId\s*=\s*"([^"]+)"', body)
        answer = re.search(r"answer\s*=\s*(\d+)", body)
        if not challenge or not answer:
            raise RuntimeError("site returned a dynamic challenge but no challenge_id/answer was found")
        payload = json.dumps(
            {
                "challenge_id": challenge.group(1),
                "answer": int(answer.group(1)),
                "browser_info": {
                    "userAgent": USER_AGENT,
                    "language": "zh-CN",
                    "platform": "MacIntel",
                    "cookieEnabled": True,
                    "hardwareConcurrency": 8,
                    "deviceMemory": 8,
                    "timezone": "Asia/Shanghai",
                },
            }
        ).encode()
        try:
            opener.open(request(BASE_URL + "/dynamic_challenge", payload, url), timeout=30).read()
            return opener.open(request(url), timeout=30).read().decode("utf-8", "ignore")
        except Exception:
            if attempt == 2:
                raise
            time.sleep(1.2 * (attempt + 1))
    raise RuntimeError("dynamic challenge failed")


def clean(text: str) -> str:
    text = re.sub(r"<script.*?</script>", "", text or "", flags=re.S | re.I)
    text = re.sub(r"<style.*?</style>", "", text, flags=re.S | re.I)
    text = re.sub(r"<.*?>", "", text, flags=re.S)
    return re.sub(r"\s+", " ", html.unescape(text)).strip()


def normalize_date(text: str) -> str:
    for pattern in [r"(20\d{2})年(\d{1,2})月(\d{1,2})日?", r"(20\d{2})[-/.](\d{1,2})[-/.](\d{1,2})"]:
        match = re.search(pattern, text or "")
        if match:
            year, month, day = match.groups()
            return f"{year}-{int(month):02d}-{int(day):02d}"
    match = re.search(r"(\d{1,2})[-/.](\d{1,2})\s+(20\d{2})", text or "")
    if match:
        month, day, year = match.groups()
        return f"{year}-{int(month):02d}-{int(day):02d}"
    return ""


def absolute_url(href: str, source_url: str) -> str:
    return urllib.parse.urljoin(source_url, href)


def notice_id(url: str) -> str:
    return hashlib.sha1(url.encode("utf-8")).hexdigest()[:16]


def extract_attr(tag: str, name: str) -> str:
    match = re.search(rf'{name}="([^"]*)"', tag, flags=re.I)
    return html.unescape(match.group(1)).strip() if match else ""


def detail_from_url(url: str, fallback: str) -> tuple[str, str, str]:
    try:
        detail_html = open_with_challenge(url)
    except Exception:
        return fallback, "", ""
    match = re.search(r"<title>(.*?)</title>", detail_html, re.S | re.I)
    title = clean(match.group(1)) if match else fallback
    title = re.sub(r"\s*[-_—|]\s*(?:中国政法大学)?外国语学院(?:-SFS-CUPL)?\s*$", "", title).strip()
    desc_match = re.search(r'<META\s+Name="description"\s+Content="([^"]*)"', detail_html, re.S | re.I)
    summary = html.unescape(desc_match.group(1)).strip() if desc_match else ""
    date = normalize_date(summary) or normalize_date(detail_html)
    return title or fallback, date, summary[:180]


def parse_list(html_text: str, section: str, source_url: str) -> list[Notice]:
    seen_at = now_iso()
    items: list[Notice] = []
    content_match = re.search(r'<div class="list_container">(.*?)(?:<div class="pages"|</div>\s*</div>\s*</div>)', html_text, re.S | re.I)
    list_html = content_match.group(1) if content_match else html_text
    blocks = re.findall(r'<div class="d-flex list_item">(.*?)(?=<div class="d-flex list_item">|</div>\s*<div class="pages"|$)', list_html, re.S | re.I)
    for block_html in blocks:
        href_match = re.search(r'<A[^>]+href="([^"]*(?:info/\d+/\d+\.htm|show\.jsp\?[^"]+))"[^>]*>(.*?)</A>', block_html, re.S | re.I)
        if not href_match:
            continue
        href, title_html = href_match.groups()
        url = absolute_url(href, source_url)
        title = clean(title_html)
        title_attr = extract_attr(href_match.group(0), "title")
        if title_attr:
            title = title_attr
        date_match = re.search(r'<small[^>]*>(.*?)</small>', block_html, re.S | re.I)
        date = normalize_date(date_match.group(1) if date_match else block_html)
        detail_title, detail_date, summary = detail_from_url(url, title)
        title = detail_title
        date = date or detail_date
        items.append(
            Notice(
                id=notice_id(url),
                title=title,
                date=date,
                url=url,
                summary=summary[:160],
                section=section,
                source_url=source_url,
                first_seen_at=seen_at,
                last_seen_at=seen_at,
            )
        )
    return items


def section_pages(path: str, html_text: str, max_pages: int) -> list[str]:
    pages = [path]
    for link in re.findall(r'href="([^"]*?\d+\.htm)"', html_text):
        if "info/" in link:
            continue
        candidate = urllib.parse.urljoin(path, link)
        if candidate not in pages:
            pages.append(candidate)
        if len(pages) >= max_pages:
            break
    return pages


def fetch(max_pages_per_section: int = 2) -> list[Notice]:
    notices: list[Notice] = []
    for section in SECTIONS:
        first_url = urllib.parse.urljoin(BASE_URL + "/", section["path"])
        first_html = open_with_challenge(first_url)
        for page_path in section_pages(section["path"], first_html, max_pages_per_section):
            page_url = urllib.parse.urljoin(BASE_URL + "/", page_path)
            page_html = first_html if page_path == section["path"] else open_with_challenge(page_url)
            notices.extend(parse_list(page_html, section["name"], page_url))
    unique = {notice.id: notice for notice in notices if notice.title and notice.url}
    return sorted(unique.values(), key=lambda item: (item.date, item.section, item.title), reverse=True)


def load_existing() -> dict[str, Notice]:
    path = DATA_DIR / "notices.json"
    if not path.exists():
        return {}
    return {item["id"]: Notice(**item) for item in json.loads(path.read_text(encoding="utf-8"))}


def save(notices: list[Notice]) -> None:
    DATA_DIR.mkdir(exist_ok=True)
    (DATA_DIR / "history").mkdir(exist_ok=True)
    existing = load_existing()
    merged = existing.copy()
    seen_at = now_iso()
    for notice in notices:
        if notice.id in merged:
            notice.first_seen_at = merged[notice.id].first_seen_at
        notice.last_seen_at = seen_at
        merged[notice.id] = notice
    rows = sorted(merged.values(), key=lambda item: (item.date, item.section, item.title), reverse=True)
    payload = [asdict(item) for item in rows]
    (DATA_DIR / "notices.json").write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    (DATA_DIR / "history" / f"{dt.date.today().isoformat()}.json").write_text(json.dumps([asdict(item) for item in notices], ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    with (DATA_DIR / "notices.csv").open("w", newline="", encoding="utf-8-sig") as fh:
        writer = csv.DictWriter(fh, fieldnames=list(Notice.__dataclass_fields__.keys()))
        writer.writeheader()
        writer.writerows(payload)
    meta = {
        "site": "中国政法大学外国语学院",
        "base_url": BASE_URL,
        "notice_url": BASE_URL + "/zh/collection/announcement.htm",
        "updated_at": seen_at,
        "total_notices": len(rows),
        "sections": sorted({item.section for item in rows}),
        "latest_date": rows[0].date if rows else None,
        "disclaimer": "非官方项目，仅归档公开网页信息，不代表中国政法大学官方。",
    }
    (DATA_DIR / "meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def main() -> int:
    max_pages = int(sys.argv[1]) if len(sys.argv) > 1 else 2
    notices = fetch(max_pages)
    save(notices)
    print(f"fetched {len(notices)} notices from {len(SECTIONS)} sections")
    if notices:
        print(f"latest: {notices[0].date or 'unknown-date'} {notices[0].section} {notices[0].title}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
