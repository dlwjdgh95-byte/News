"""Normalisation: turn raw collected Articles into clean common-model items.

Runs right after collection, before pre-filtering. Responsibilities:
- collapse whitespace / strip stray HTML left in titles & summaries,
- detect language (cheap heuristic: Hangul presence => Korean),
- ensure published_at is tz-aware UTC,
- drop obviously empty items.

It does NOT dedup or filter by topic — those are later, dedicated stages.
"""

from __future__ import annotations

import html
import re
from datetime import timezone
from typing import List, Optional

from .model import Article

_TAG_RE = re.compile(r"<[^>]+>")
_ENTITY_RE = re.compile(r"&#?\w+;")  # 세미콜론까지 있는 것만 — `?a=1&copy=2` 같은 글자는 그대로 둔다
_WS_RE = re.compile(r"\s+")
_HANGUL_RE = re.compile(r"[가-힣]")


def strip_html(text: Optional[str]) -> str:
    """Plain text from an RSS/API snippet: tags out, entities decoded, whitespace collapsed.

    The collectors and this stage share it. Feed summaries hold only simple markup
    (links, <b>, <p>), so a tag-stripping regex is enough.
    """
    if not text:
        return ""
    return _WS_RE.sub(" ", _ENTITY_RE.sub(lambda m: html.unescape(m[0]), _TAG_RE.sub(" ", text))).strip()


def detect_language(article: Article) -> str:
    if article.language:
        return article.language
    sample = f"{article.title} {article.summary}"
    return "ko" if _HANGUL_RE.search(sample) else "en"


def normalize(articles: List[Article]) -> List[Article]:
    out: List[Article] = []
    for a in articles:
        a.title = strip_html(a.title)
        a.summary = strip_html(a.summary)
        a.original_title = strip_html(a.original_title) or a.title
        if not a.title or not a.url:
            continue
        a.language = detect_language(a)
        if a.published_at is not None and a.published_at.tzinfo is None:
            a.published_at = a.published_at.replace(tzinfo=timezone.utc)
        out.append(a)
    return out
