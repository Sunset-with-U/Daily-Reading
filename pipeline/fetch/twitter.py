"""X/Twitter 抓取器（可选付费层）。

设计要点：
- 通过 SORSA_SOURCE_IDS 按组启用 Sorsa，未选中的组沿用旧配置
- 抽象为 "网关" 接口，当前实现 twitterapi.io，未来可无痛切换
  socialdata.tools / Apify 等同类服务
- 源配置用 handles 列表（一组账号打包为一个源，便于按主题分组）
"""
from __future__ import annotations

import os

from ..models import FetchContext, FetchResult, RawItem, SourceConfig
from ..registry import sorsa_key_for
from ..util import squeeze_text
from . import http

_GATEWAY_BASE = "https://api.twitterapi.io"


def fetch(src: SourceConfig, ctx: FetchContext) -> FetchResult:
    api_key = os.environ.get("TWITTERAPI_IO_KEY", "")
    sorsa = sorsa_key_for(src.id)
    if not (api_key or sorsa):
        return FetchResult(src.id, status="skipped", error="未配置 X 数据源")

    per_handle = max(1, src.max_items // max(len(src.handles), 1))
    truncate = int(ctx.settings.get("fetch", {}).get("content_truncate_chars", 4000))
    items: list[RawItem] = []
    errors: list[str] = []
    for handle in src.handles:
        try:
            if sorsa:
                rows = _sorsa_tweets(handle, sorsa, src.timeout_s)
                items.extend(_items(rows, handle, per_handle, src, truncate))
            else:
                items.extend(_fetch_handle(handle, per_handle, api_key, src, truncate))
        except Exception as exc:  # noqa: BLE001 — 单账号失败不影响整组
            errors.append(f"@{handle}: {type(exc).__name__}")
    status = "ok" if items else ("error" if errors else "empty")
    return FetchResult(src.id, status=status, items=items,
                       error="; ".join(errors[:5]))


def _fetch_handle(handle: str, limit: int, api_key: str,
                  src: SourceConfig, truncate: int) -> list[RawItem]:
    """twitterapi.io: GET /twitter/user/last_tweets?userName=<handle>"""
    resp = http.get(
        f"{_GATEWAY_BASE}/twitter/user/last_tweets?userName={handle}",
        timeout_s=src.timeout_s,
        headers={"X-API-Key": api_key},
    )
    data = resp.json()
    tweets = (data.get("data") or {}).get("tweets") or data.get("tweets") or []
    return _items(tweets, handle, limit, src, truncate)


def _sorsa_tweets(handle: str, key: str, timeout: int) -> list[dict]:
    url = "https://api.sorsa.io/v3/user-tweets"
    with http._domain_sem(url):
        resp = http._get_client().post(
            url, json={"username": handle.lstrip("@"), "with_replies": False},
            headers={"ApiKey": key}, timeout=timeout, follow_redirects=False,
        )
        resp.raise_for_status()
        data = resp.json()
    if not isinstance(data, dict) or not isinstance(data.get("tweets"), list):
        raise ValueError("Missing tweets array")
    rows = {}
    for post in data["tweets"]:
        if not isinstance(post, dict) or post.get("is_reply") or post.get("retweeted_status"):
            continue
        tid, text = post.get("id"), post.get("full_text")
        if isinstance(tid, str) and tid.isdigit() and isinstance(text, str) and text.strip():
            rows.setdefault(tid, {"id": tid, "text": text, "createdAt": post.get("created_at") or ""})
    return list(rows.values())


def _items(tweets: list[dict], handle: str, limit: int,
           src: SourceConfig, truncate: int) -> list[RawItem]:
    items: list[RawItem] = []
    for tw in tweets[:limit]:
        text = squeeze_text(tw.get("text", ""), truncate)
        tweet_id = str(tw.get("id", ""))
        if not text or not tweet_id:
            continue
        items.append(RawItem(
            title=f"@{handle}: {text[:100]}{'…' if len(text) > 100 else ''}",
            url=tw.get("url") or f"https://x.com/{handle}/status/{tweet_id}",
            source_id=src.id,
            guid=f"x-{tweet_id}",
            published_at=tw.get("createdAt", ""),
            author=handle,
            content_text=text,
            lang=src.lang,
        ))
    return items
