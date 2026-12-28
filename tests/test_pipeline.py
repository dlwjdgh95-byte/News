"""Offline tests for the deterministic stages (no network, no LLM).

Run: python -m pytest tests/ -q   (or: python tests/test_pipeline.py)
"""

from __future__ import annotations

import os
import sys
from datetime import datetime, timezone, timedelta

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from news.model import Article, SOURCE_A, SOURCE_B, SOURCE_C
from news import prefilter, dedup, select, render


def _a(title, url, **kw):
    kw.setdefault("source_name", "Test")
    kw.setdefault("source_tag", SOURCE_A)
    return Article(title=title, url=url, **kw)


@pytest.fixture
def isolated_paths(tmp_path, monkeypatch):
    """Redirect every path _deliver writes to a temp dir.

    These tests used to write into the real briefs/ and state/sent_log.json,
    leaving the working tree dirty after a test run. The archive write is the
    behaviour under test, so it can't be disabled — it has to be relocated."""
    from news import config
    briefs = tmp_path / "briefs"
    briefs.mkdir()
    monkeypatch.setattr(config, "BRIEFS_DIR", briefs)
    monkeypatch.setattr(config, "SENT_LOG_PATH", tmp_path / "sent_log.json")
    monkeypatch.setattr(config, "STATE_DIR", tmp_path)
    return tmp_path


def test_canonical_url_strips_tracking():
    u1 = dedup.canonical_url("https://www.example.com/news/story?utm_source=x&id=5&fbclid=abc#top")
    u2 = dedup.canonical_url("http://example.com/news/story/?id=5")
    assert u1 == u2, (u1, u2)
    assert "utm_source" not in u1 and "fbclid" not in u1 and "#" not in u1


def test_same_canonical_url_merges():
    a = _a("Fed holds rates", "https://x.com/a?utm_source=tw")
    b = _a("Fed holds rates steady", "https://x.com/a")
    reps = dedup.deduplicate([a, b])
    assert len(reps) == 1
    assert len(reps[0].related) == 1


def test_time_and_status_cue_keeps_followups_separate():
    t0 = datetime(2026, 6, 24, 1, 0, tzinfo=timezone.utc)
    a = _a("삼성전자 영업이익 발표", "https://news.com/1", published_at=t0)
    b = _a("삼성전자 영업이익 발표 이후 주가 급락", "https://news.com/2",
           published_at=t0 + timedelta(hours=15))
    reps = dedup.deduplicate([a, b])
    assert len(reps) == 2, "status-change follow-up >12h apart must stay separate"


def test_conflicting_numbers_kept_and_flagged():
    t0 = datetime(2026, 6, 24, 1, 0, tzinfo=timezone.utc)
    a = _a("삼성전자 영업이익 10조 기록", "https://news.com/x1", published_at=t0)
    b = _a("삼성전자 영업이익 12조 기록", "https://news.com/x2", published_at=t0)
    reps = dedup.deduplicate([a, b])
    assert len(reps) == 2
    assert any("conflicting-figures" in r.flags for r in reps)


def test_entity_version_distinction():
    a = _a("Google launches Gemini Pro model", "https://t.com/p")
    b = _a("Google launches Gemini Flash model", "https://t.com/f")
    reps = dedup.deduplicate([a, b])
    assert len(reps) == 2, "Gemini Pro != Gemini Flash"


def test_prefilter_drops_sports_keeps_lifestyle():
    arts = [
        _a("손흥민 결승골 토트넘 승리", "https://s.com/1"),
        _a("아이돌 그룹 컴백 화제", "https://s.com/2"),
        _a("부동산 시장 트렌드 변화", "https://s.com/3"),
        _a("연준 금리 동결 결정", "https://s.com/4"),
    ]
    kept, dropped = prefilter.prefilter(arts)
    titles = [k.title for k in kept]
    assert dropped == 2
    assert "부동산 시장 트렌드 변화" in titles
    assert "연준 금리 동결 결정" in titles


def test_selection_diversity_caps():
    arts = []
    for i in range(5):  # 5 from same outlet -> cap should limit to 2
        arts.append(_a(f"경제 뉴스 {i}", f"https://big.com/{i}",
                       source_name="BigOutlet", source_tag=SOURCE_B, confidence=0.9))
    for i in range(3):
        arts.append(_a(f"국제 뉴스 {i}", f"https://other.com/{i}",
                       source_name=f"Outlet{i}", confidence=0.8))
    reps = dedup.deduplicate(arts)
    chosen, method = select.select(reps, max_items=10)
    from collections import Counter
    by_src = Counter(a.source_name for a in chosen)
    assert by_src["BigOutlet"] <= 2, by_src


def test_render_push_archive_split():
    high = _a("중요 뉴스", "https://h.com/1", confidence=0.8)
    high.one_liner = "고신뢰 요약"
    high.evidence = "원문 인용"
    low = _a("불확실 뉴스", "https://l.com/2", confidence=0.3)
    low.one_liner = "저신뢰 요약"
    md, stats = render.render_briefing([high, low])
    pushed, archive = md.split("## 아카이브")
    assert "중요 뉴스" in pushed
    assert "불확실 뉴스" not in pushed and "불확실 뉴스" in archive
    assert stats["pushed"] == 1 and stats["archived"] == 1


def test_translation_format():
    from news import summarize
    a = _a("Fed Holds Rates Steady", "https://en.com/1", language="en",
           original_title="Fed Holds Rates Steady")
    summarize._apply_translation(a, "美 연준, 금리 동결 결정")
    assert a.title == "美 연준, 금리 동결 결정 (원문: Fed Holds Rates Steady)"


def test_render_ir_shape():
    # The report page reads this dict; its shape is the contract with Miner's
    # briefing/scripts/news_data.py.
    art = _a("한국어 제목", "https://n.com/ir", confidence=0.9,
             source_name="로이터", original_title="Original Title")
    art.one_liner = "한줄요약"
    art.why_it_matters = "왜 중요한지"
    ir = render.render_ir([art], top_insight=["관전 포인트"], themes=["테마 — 한 줄"])
    assert ir["schema"] == render.IR_SCHEMA
    assert ir["items"][0]["title"] == "한국어 제목"
    assert ir["items"][0]["original_title"] == "Original Title"
    assert ir["top_insight"] == ["관전 포인트"]
    # synthesis is added later by the routine, never by this repo.
    assert "synthesis" not in ir


def test_render_ir_drops_low_confidence():
    # Below PUSH_CONFIDENCE_MIN stays in the markdown archive, off the page.
    hi = _a("실을 기사", "https://n.com/hi", confidence=0.9)
    lo = _a("아카이브행", "https://n.com/lo", confidence=0.1)
    ir = render.render_ir([hi, lo])
    assert [i["title"] for i in ir["items"]] == ["실을 기사"]
    assert ir["archived_count"] == 1


def test_render_ir_empty_optional_fields_omitted():
    # Committed JSON is diffed daily; empty keys would be noise.
    art = _a("제목", "https://n.com/plain", confidence=0.8)
    item = render.render_ir([art])["items"][0]
    assert "tags" not in item and "flags" not in item and "implications" not in item
    assert "original_title" not in item


def test_fallback_ir_is_marked_degraded():
    # A broken day must not render as a quiet day.
    art = _a("헤드라인만", "https://n.com/fb", confidence=0.5)
    ir = render.fallback_ir([art], reason="collection failed")
    assert ir["degraded"] is True and ir["degraded_reason"] == "collection failed"
    assert ir["items"][0]["one_liner"] == ""


# --- New regression tests for the re-examination fixes --------------------
def test_korean_entity_split():
    # B3: same template, different subject (코스피 vs 코스닥) must stay separate.
    t0 = datetime(2026, 6, 24, 1, 0, tzinfo=timezone.utc)
    a = _a("코스피 외국인 순매수 전환", "https://k.com/1", published_at=t0)
    b = _a("코스닥 외국인 순매수 전환", "https://k.com/2", published_at=t0)
    reps = dedup.deduplicate([a, b])
    assert len(reps) == 2, "코스피 != 코스닥"


def test_korean_superset_still_merges():
    # B3 sanity: one title is a superset of the other (no unique token on the
    # shorter side) -> should still merge, dedup isn't fully disabled for Korean.
    t0 = datetime(2026, 6, 24, 1, 0, tzinfo=timezone.utc)
    a = _a("삼성전자 영업이익 사상 최대", "https://s.com/a?utm_source=x", published_at=t0)
    b = _a("삼성전자 영업이익 사상 최대 기록", "https://s.com/a", published_at=t0)
    reps = dedup.deduplicate([a, b])
    assert len(reps) == 1, "near-identical Korean titles should still merge"


def test_time_gap_no_cue_separates():
    # B2: >=12h apart with no status cue is not "close publish time" -> separate.
    t0 = datetime(2026, 6, 24, 1, 0, tzinfo=timezone.utc)
    a = _a("환율 1400원 동향 보도", "https://t.com/1", published_at=t0)
    b = _a("환율 1400원 동향 보도", "https://t.com/2", published_at=t0 + timedelta(hours=14))
    reps = dedup.deduplicate([a, b])
    assert len(reps) == 2, "14h apart, no cue: must not merge (시각 근접 아님)"


def test_related_no_self_reference():
    # B4: after a confidence swap the new representative's related[] must contain
    # the OLD rep's url and never its own.
    low = _a("Fed holds rates", "https://x.com/low?utm_source=t", confidence=0.4)
    high = _a("Fed holds rates steady", "https://x.com/high", confidence=0.9)
    reps = dedup.deduplicate([low, high])
    assert len(reps) == 1
    rep = reps[0]
    assert rep.url == "https://x.com/high"
    assert rep.url not in rep.related, "rep must not reference itself"
    assert "https://x.com/low?utm_source=t" in rep.related


def test_deliver_writes_both_archives(isolated_paths):
    # md feeds invest-wiki ingest, json feeds the report page. Both, every day.
    import json as _json
    from news import pipeline
    art = _a("뉴스", "https://n.com/1", confidence=0.8)
    art.canonical_url = "https://n.com/1"
    ir = render.render_ir([art])
    brief_path, ir_path = pipeline._deliver(ir, "# md", [art], persist=True)
    assert brief_path.endswith(".md") and ir_path.endswith(".json")
    from pathlib import Path
    assert Path(brief_path).read_text(encoding="utf-8") == "# md"
    assert _json.loads(Path(ir_path).read_text(encoding="utf-8"))["schema"] == render.IR_SCHEMA


def test_dry_run_writes_nothing(isolated_paths):
    # --dry-run used to still write briefs/<date>.md, leaving the tree dirty.
    from news import pipeline, config
    art = _a("뉴스", "https://n.com/dry", confidence=0.8)
    art.canonical_url = "https://n.com/dry"
    pipeline._deliver(render.render_ir([art]), "# md", [art], persist=False)
    assert list(config.BRIEFS_DIR.iterdir()) == [], "dry-run must not write archives"


def test_dry_run_does_not_persist_sent_log(isolated_paths):
    # C2: persist=False must not mutate sent_log. Seed it first — comparing two
    # absent files would pass no matter what _deliver did.
    from news import pipeline, state
    seeded = state.load_sent_log()
    state.record_sent(seeded, ["https://n.com/seed"], datetime.now(timezone.utc))
    state.save_sent_log(seeded)
    from news import config
    before = config.SENT_LOG_PATH.read_text(encoding="utf-8")

    art = _a("뉴스", "https://n.com/3", confidence=0.9)
    art.canonical_url = "https://n.com/3"
    pipeline._deliver(render.render_ir([art]), "md", [art], persist=False)

    assert config.SENT_LOG_PATH.read_text(encoding="utf-8") == before, \
        "dry-run must not change sent_log"
    assert not state.already_sent(state.load_sent_log(), "https://n.com/3")


def test_persist_records_sent_log_without_any_delivery(isolated_paths):
    # Regression: sent_log used to be gated on `send and persist`. With delivery
    # gone that gate would never fire and every day would re-select yesterday's
    # stories. persist alone must record.
    from news import pipeline, state
    art = _a("뉴스", "https://n.com/persist-check", confidence=0.9)
    art.canonical_url = "https://n.com/persist-check"
    pipeline._deliver(render.render_ir([art]), "md", [art], persist=True)
    assert state.already_sent(state.load_sent_log(), "https://n.com/persist-check")


def test_sentiment_none_string():
    # C3: literal "None"/null must normalise to None; valid labels pass through.
    from news.collectors import source_b
    assert source_b._norm_sentiment("None") is None
    assert source_b._norm_sentiment("") is None
    assert source_b._norm_sentiment(None) is None
    assert source_b._norm_sentiment("Positive") == "positive"
    assert source_b._norm_sentiment("negative") == "negative"


def test_prefilter_no_substring_false_positive():
    # Surfaced by a live demo: "nfl" ⊂ "inflation" must NOT drop economic news.
    arts = [
        _a("Fed Holds Rates Steady Amid Inflation Concerns", "https://r.com/fed",
           summary="The Fed kept its benchmark rate unchanged.", language="en", category="world"),
        _a("NBA finals draw record viewers", "https://s.com/nba",  # real sports -> drop
           summary="basketball", category="sports"),
    ]
    kept, dropped = prefilter.prefilter(arts)
    titles = [k.title for k in kept]
    assert "Fed Holds Rates Steady Amid Inflation Concerns" in titles, "inflation wrongly dropped"
    assert dropped == 1 and not any("NBA" in t for t in titles), "real NBA story should drop"


def test_conflict_not_masked_by_incidental_number():
    # Surfaced by a live demo: shared "2" from "2분기" must not mask 10조 vs 12조.
    t0 = datetime(2026, 6, 24, 1, 0, tzinfo=timezone.utc)
    a = _a("삼성전자 2분기 영업이익 10조 전망", "https://e.com/10", published_at=t0)
    b = _a("삼성전자 2분기 영업이익 12조 전망", "https://e.com/12", published_at=t0)
    reps = dedup.deduplicate([a, b])
    assert len(reps) == 2, "10조 vs 12조 must stay separate despite shared '2분기'"
    assert any("conflicting-figures" in r.flags for r in reps)


def test_events_from_agent_list():
    # Agent-supplied events take priority and render verbatim.
    a = _a("아무 뉴스", "https://n.com/e1", confidence=0.8)
    a.one_liner = "요약"; a.evidence = "근거"
    md, stats = render.render_briefing(
        [a], events=["美 5월 CPI 발표", "FOMC 회의"])
    assert "오늘 주목할 이벤트" in md
    assert "· 美 5월 CPI 발표" in md and "· FOMC 회의" in md


def test_events_deterministic_fallback():
    # No agent events -> derive from titles carrying a forward-looking cue.
    a = _a("삼성전자 2분기 실적 발표 예정", "https://n.com/e2", confidence=0.8)
    a.one_liner = "요약"; a.evidence = "근거"
    b = _a("코스피 어제 2% 상승 마감", "https://n.com/e3", confidence=0.8)
    b.one_liner = "요약"; b.evidence = "근거"
    md, stats = render.render_briefing([a, b])  # events=None
    assert "· 삼성전자 2분기 실적 발표 예정" in md
    assert "어제 2% 상승" not in md.split("주목할 이벤트")[1]  # past news not an event


def test_events_empty_placeholder():
    a = _a("특별한 일정 없는 뉴스", "https://n.com/e4", confidence=0.8)
    a.one_liner = "요약"; a.evidence = "근거"
    md, stats = render.render_briefing([a])
    assert "예정된 주요 일정이 식별되지 않았습니다" in md


def test_insight_sections_render():
    a = _a("경제 뉴스", "https://n.com/i1", source_tag=SOURCE_B, confidence=0.8)
    a.one_liner = "요약"; a.evidence = "근거"
    md, stats = render.render_briefing(
        [a],
        top_insight=["금리 동결 + 유가 급등 → 물가 재점화 우려", "증시 상단 제한"],
        whats_changed=["비트코인 어제 6.2만 → 오늘 6.0만"],
        themes=["통화정책 — 동결 장기화", "에너지 — 유가 변동성"])
    assert "오늘의 관전 포인트" in md
    assert "· 금리 동결 + 유가 급등 → 물가 재점화 우려" in md
    assert "어제 대비 달라진 점" in md and "비트코인 어제 6.2만" in md
    assert "핵심 테마" in md and "통화정책 — 동결 장기화" in md


def test_implications_render():
    a = _a("삼성전자 실적", "https://n.com/i2", source_tag=SOURCE_B, confidence=0.8)
    a.one_liner = "요약"; a.why_it_matters = "반도체 가늠자"; a.evidence = "근거"
    a.implications = "장비주·소부장에 파급, 잠정실적일 주가 변동 주시"
    md, stats = render.render_briefing([a])
    assert "▸ 함의: 장비주·소부장에 파급" in md


def test_insight_absent_when_not_provided():
    a = _a("뉴스", "https://n.com/i3", confidence=0.8)
    a.one_liner = "요약"; a.evidence = "근거"
    md, stats = render.render_briefing([a])
    assert "관전 포인트" not in md and "핵심 테마" not in md


# --- Token-diet regression tests -------------------------------------------
def test_to_dict_sparse_roundtrip():
    a = _a("뉴스 제목", "https://n.com/t1")
    d = a.to_dict()
    # Default-valued fields must be omitted from serialized state.
    for absent in ("one_liner", "why_it_matters", "implications", "tags",
                   "evidence", "flags", "related", "sentiment", "cluster_id",
                   "original_title", "canonical_url", "published_at"):
        assert absent not in d, f"{absent} should be omitted when default"
    b = Article.from_dict(d)
    assert b.title == a.title and b.url == a.url
    assert b.original_title == a.title and b.confidence == a.confidence


def test_llm_dict_excludes_urls_and_truncates():
    a = _a("제목", "https://news.google.com/rss/articles/" + "C" * 500,
           summary="가" * 1000, confidence=0.7)
    a.canonical_url = "https://x.com/c"
    a.related = ["https://y.com/1", "https://y.com/2"]
    a.key_entities = ["제목"]
    d = a.to_llm_dict(3, snippet_chars=400)
    assert d["id"] == 3
    for absent in ("url", "canonical_url", "related", "key_entities"):
        assert absent not in d
    assert d["related_count"] == 2
    assert len(d["snippet"]) <= 400
    d2 = a.to_llm_dict(0, snippet_chars=None)
    assert "snippet" not in d2, "selection payload must be snippet-free"


def test_cap_pool_bounded_by_score_with_diversity_caps():
    # 2026-11-04: 태그 라운드로빈 대신 관련도 점수순 + 기존 다양성 캡(매체당 2).
    from news import pipeline
    arts = []
    for i, tag in enumerate([SOURCE_A, SOURCE_B, SOURCE_C] * 10):
        a = _a(f"기사 {i}", f"https://n.com/{i}", source_tag=tag, source_name=f"Outlet{i}")
        a.score = float(i)
        arts.append(a)
    capped = pipeline._cap_pool(arts, 12)
    assert len(capped) == 12
    assert [a.score for a in capped] == sorted((a.score for a in arts), reverse=True)[:12]
    same = [_a(f"같은 매체 {i}", f"https://s.com/{i}", source_name="BigOutlet") for i in range(5)]
    # 풀 단계 매체당 캡은 3(최종 선별 캡 2보다 하나 넉넉하게 — 점수 동점이 흔하다).
    assert len(pipeline._cap_pool(same, 12)) == 3, "pool-stage per-source cap is 3"
    chosen, _ = select.select(pipeline._cap_pool(same, 12), max_items=8)
    assert len(chosen) == 2, "final selection keeps the per-source cap of 2"


def test_digest_strips_links_and_archive():
    from news import pipeline
    text = ("# 브리핑\n\n**1. [제목입니다](https://news.google.com/rss/articles/"
            + "X" * 300 + ")**\n한 줄 요약\n\n\n---\n## 아카이브 (미발송)\n비밀 항목\n")
    digest = pipeline._digest_text(text, 1500)
    assert "제목입니다" in digest and "한 줄 요약" in digest
    assert "news.google.com" not in digest, "link URLs must be stripped"
    assert "비밀 항목" not in digest, "archive section must be dropped"
    assert "\n\n" not in digest, "blank lines collapsed"


def test_agent_view_dump_is_valid_compact_json():
    import json
    from news import pipeline
    payload = {"max_items": 8, "yesterday_digest": "요약",
               "candidates": [_a("t1", "https://n.com/1").to_llm_dict(0),
                              _a("t2", "https://n.com/2").to_llm_dict(1)]}
    out = pipeline._dump_agent_view(dict(payload, candidates=list(payload["candidates"])))
    parsed = json.loads(out)
    assert parsed["max_items"] == 8 and len(parsed["candidates"]) == 2
    assert "  " not in out.replace("\n  ", "\n"), "no indentation overhead"


if __name__ == "__main__":
    fns = [v for k, v in sorted(globals().items()) if k.startswith("test_")]
    passed = 0
    for fn in fns:
        fn()
        print(f"PASS {fn.__name__}")
        passed += 1
    print(f"\n{passed}/{len(fns)} tests passed")


def test_strip_html_decodes_every_entity():
    from news.normalize import strip_html
    assert strip_html('<p>AT&amp;T&nbsp;&#8216;실적&#8217;</p>\n<b>S&amp;P&hellip;</b>') == "AT&T ‘실적’ S&P…"
    assert strip_html("x?a=1&copy=2&section=3") == "x?a=1&copy=2&section=3"
    assert strip_html(None) == ""


def test_markdown_keeps_special_characters_as_written():
    a = _a('S&P 500 <급락> "공포"', "https://h.com/1?a=1&b=2", confidence=0.8)
    a.one_liner = "R&D <축소>"
    md, _ = render.render_briefing([a])
    assert '**1. [S&P 500 <급락> "공포"](https://h.com/1?a=1&b=2)**\nR&D <축소>' in md
