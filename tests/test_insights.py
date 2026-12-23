"""
Offline tests for the technical-insight feature. No network, no real Notion, no LLM.

Run: python -m unittest discover -s tests -v
"""
import json
import os
import re
import stat
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

import requests  # noqa: E402

import config  # noqa: E402
import insights  # noqa: E402
import tech_context as tc  # noqa: E402
from html_generator import PageBuilder  # noqa: E402
from llm_analyzer import ContentProcessor  # noqa: E402
from notifier import AlertManager, build_inline_report_email  # noqa: E402
from notion_client import NotionError, NotionMarkdownClient, PageMarkdown, normalize_page_id  # noqa: E402

FIXTURE = (ROOT / "tests" / "fixtures" / "context_sample.md").read_text(encoding="utf-8")
FAKE_TOKEN = "ntn_" + "x" * 40
PAGE_A = "11111111111111111111111111111111"
PAGE_B = "22222222222222222222222222222222"


class FakeResponse:
    def __init__(self, status, body=None, headers=None):
        self.status_code = status
        self._body = body
        self.headers = headers or {}

    def json(self):
        if self._body is None:
            raise ValueError("no json")
        return self._body


class FakeSession:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    def get(self, url, headers=None, timeout=None):
        self.calls.append({"url": url, "headers": headers, "timeout": timeout})
        nxt = self.responses.pop(0)
        if isinstance(nxt, Exception):
            raise nxt
        return nxt


def page_body(markdown, truncated=False, unknown=None):
    return {
        "object": "page_markdown",
        "id": PAGE_A,
        "markdown": markdown,
        "truncated": truncated,
        "unknown_block_ids": unknown or [],
    }


class StaticClient:
    """Stands in for NotionMarkdownClient inside load_context."""

    def __init__(self, result):
        self.result = result
        self.calls = 0

    def retrieve_page_markdown(self, page_id):
        self.calls += 1
        if isinstance(self.result, Exception):
            raise self.result
        return self.result


# ---------------------------------------------------------------------------
class NotionClientTests(unittest.TestCase):
    def test_retry_after_429_then_success(self):
        sleeps = []
        session = FakeSession([
            FakeResponse(429, {"object": "error", "code": "rate_limited"}, {"Retry-After": "2"}),
            FakeResponse(200, page_body("# hi")),
        ])
        client = NotionMarkdownClient(FAKE_TOKEN, session=session, sleep=sleeps.append)
        page = client.retrieve_page_markdown(PAGE_A)
        self.assertEqual(page.markdown, "# hi")
        self.assertEqual(sleeps, [2.0])
        self.assertEqual(session.calls[0]["headers"]["Notion-Version"], "2026-12-01")
        self.assertIn("/pages/11111111-1111-1111-1111-111111111111/markdown", session.calls[0]["url"])
        self.assertTrue(page.complete)

    def test_unauthorized_is_not_retried_and_hides_token(self):
        session = FakeSession([FakeResponse(401, {"object": "error", "code": "unauthorized", "message": "bad"})])
        client = NotionMarkdownClient(FAKE_TOKEN, session=session, sleep=lambda s: None)
        with self.assertRaises(NotionError) as caught:
            client.retrieve_page_markdown(PAGE_A)
        self.assertEqual(caught.exception.status, 401)
        self.assertFalse(caught.exception.retryable)
        self.assertEqual(len(session.calls), 1)
        self.assertNotIn(FAKE_TOKEN, str(caught.exception))
        self.assertNotIn(FAKE_TOKEN, repr(client))

    def test_timeouts_exhaust_retries(self):
        session = FakeSession([requests.Timeout("t")] * 3)
        client = NotionMarkdownClient(FAKE_TOKEN, session=session, max_retries=2, sleep=lambda s: None)
        with self.assertRaises(NotionError) as caught:
            client.retrieve_page_markdown(PAGE_A)
        self.assertEqual(caught.exception.code, "network_error")
        self.assertEqual(len(session.calls), 3)

    def test_server_errors_retry(self):
        session = FakeSession([FakeResponse(503, {"code": "service_unavailable"}), FakeResponse(529, {}),
                               FakeResponse(200, page_body("ok"))])
        client = NotionMarkdownClient(FAKE_TOKEN, session=session, sleep=lambda s: None)
        self.assertEqual(client.retrieve_page_markdown(PAGE_A).markdown, "ok")

    def test_truncated_flags_incomplete(self):
        session = FakeSession([FakeResponse(200, page_body("x", truncated=True, unknown=["abc"]))])
        page = NotionMarkdownClient(FAKE_TOKEN, session=session).retrieve_page_markdown(PAGE_A)
        self.assertFalse(page.complete)

    def test_normalize_page_id(self):
        expected = "1c22adce-4e28-08a9-295e-a6a415f668d0"
        self.assertEqual(normalize_page_id("1c22adce4e2808a9295ea6a415f668d0"), expected)
        self.assertEqual(normalize_page_id(expected), expected)
        self.assertEqual(normalize_page_id("https://www.notion.so/team/Cafe-Title-1c22adce4e2808a9295ea6a415f668d0?pvs=4"), expected)
        with self.assertRaises(ValueError):
            normalize_page_id("not-an-id")


# ---------------------------------------------------------------------------
class ParserTests(unittest.TestCase):
    def setUp(self):
        self.ctx = tc.parse_context(FIXTURE)

    def test_sections_and_counts(self):
        kinds = [s["kind"] for s in self.ctx["sections"]]
        self.assertEqual(kinds, ["overview", "capabilities", "priorities", "questions", "constraints",
                                 "previous_insights", "rules", "excluded"])
        self.assertEqual([q["id"] for q in self.ctx["open_questions"]], ["MEM-91", "MEM-92", "ROUTE-91"])
        self.assertEqual(self.ctx["open_questions"][2]["topic_keys"], ["agent_routing"])
        self.assertEqual(len(self.ctx["technical_constraints"]), 2)
        self.assertEqual(len(self.ctx["previous_insights"]), 1)
        self.assertEqual(len(self.ctx["insight_examples"]), 1)
        self.assertEqual(self.ctx["version_line"][:4], "V9.9")

    def test_capabilities_get_topics_ids_and_sources(self):
        caps = self.ctx["existing_capabilities"]
        mem = [c for c in caps if "agent_memory" in c["topic_keys"]]
        route = [c for c in caps if "agent_routing" in c["topic_keys"]]
        self.assertEqual(len(mem), 2)
        self.assertTrue(all(c["question_ids"] for c in mem))
        self.assertEqual(len(route), 2)
        self.assertTrue(all("ROUTE-91" in c["question_ids"] for c in route))
        self.assertIn("https://example.com/memory/api.md", self.ctx["evidence_sources"])
        price = [c for c in route if "$11.11" in c["detail"]]
        self.assertEqual(len(price), 1, "escaped \\$ must be unescaped")
        self.assertIn("max_tokens", json.dumps(caps, ensure_ascii=False))

    def test_interview_section_is_excluded(self):
        blob = json.dumps(self.ctx, ensure_ascii=False)
        self.assertNotIn("INTERVIEW-SECRET-MARKER", blob)
        self.assertEqual(len(self.ctx["excluded_sections"]), 1)

    def test_maintenance_rules_are_skipped(self):
        texts = [r["text"] for r in self.ctx["insight_generation_rules"]]
        self.assertTrue(any("50–100" in t for t in texts))
        self.assertFalse(any("每月复查" in t for t in texts))

    def test_public_view_drops_internal_parts(self):
        with mock.patch.object(config, "PRIVACY_DENYLIST", "Project Bluebird"):
            view = tc.public_view(self.ctx)
        blob = json.dumps(view, ensure_ascii=False)
        for secret in ("张三", "Project Bluebird", "会议", "app.notion.com", "证据筛选或可减少冗余写入"):
            self.assertNotIn(secret, blob)
        self.assertEqual(view["previous_insights"], [])
        self.assertEqual(view["topic_priorities"], [])
        self.assertTrue(tc.is_usable(view))


class MatchingTests(unittest.TestCase):
    CASES = [
        ("MemDirector: Policy Routing for Adaptive Long-Term Memory Management", "agent_memory"),
        ("RouteLLM-2: cost-aware model routing for multi-step agents", "agent_routing"),
        ("A proactive assistant that decides when to interrupt users", "proactive_agent"),
        ("GUI agent controls smart home devices across phones", "device_integration"),
        ("Vibe coding web app builder keeps data across edits", "agentic_apps"),
        ("SWE-bench Verified: a new coding agent", "coding_agent"),
        ("Recurva: Explicit Recursive Self-Improvement via Nested Loops", "agent_rsi"),
        ("SwiftWAM: world-action models for real-time robot manipulation", "physical_ai"),
        ("Lean theorem proving reaches new miniF2F record", "ai_math"),
        ("一种新的分层记忆检索方法", "agent_memory"),
        ("一种轻量化模型路由算法", "agent_routing"),
    ]

    def test_primary_topics(self):
        for title, expected in self.CASES:
            with self.subTest(title=title):
                primary, _ = insights.item_topics(title)
                self.assertEqual(primary, expected)

    def test_category_hint_and_no_match(self):
        primary, _ = insights.item_topics("A new benchmark", "", "ai_math")
        self.assertEqual(primary, "ai_math")
        self.assertEqual(insights.item_topics("Quarterly earnings call")[0], None)

    def test_context_selection_is_per_topic(self):
        ctx = tc.parse_context(FIXTURE)
        block = insights.render_context_block(ctx, ["agent_routing"], "router cost")
        self.assertIn("ROUTE-91", block)
        self.assertNotIn("MEM-91:", block)
        self.assertLessEqual(len(insights.render_context_block(ctx, ["agent_memory"], budget=300)), 330)

    def test_internal_history_only_in_internal_block(self):
        ctx = tc.parse_context(FIXTURE)
        self.assertNotIn("Earlier insights", insights.render_context_block(ctx, ["agent_memory"]))
        self.assertIn("Earlier insights", insights.render_context_block(ctx, ["agent_memory"], internal=True))


# ---------------------------------------------------------------------------
class CacheAndFallbackTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.cache = tc.ContextCache(self.tmp.name)
        self.mode = tc.RunMode(name="internal")
        self.source = tc.ContextSource("notion", PAGE_A, "internal")

    def tearDown(self):
        self.tmp.cleanup()

    def load(self, result, **kw):
        client = StaticClient(result)
        out = tc.load_context(self.mode, source=self.source, cache=self.cache,
                              client_factory=lambda: client, quiet=True, **kw)
        return out, client

    def page(self, markdown=FIXTURE, truncated=False, unknown=None):
        return PageMarkdown(PAGE_A, markdown, truncated, unknown or [])

    def test_fresh_then_unchanged_and_private_files(self):
        first, client = self.load(self.page())
        self.assertEqual(first.status, "fresh")
        self.assertEqual(client.calls, 1)
        folder = Path(self.tmp.name) / self.source.cache_key
        for name in ("raw.md", "context.json", "meta.json"):
            mode = stat.S_IMODE(os.stat(folder / name).st_mode)
            self.assertEqual(mode, 0o600, name)
        meta = json.loads((folder / "meta.json").read_text())
        self.assertEqual(meta["content_hash"], tc.content_hash(FIXTURE))
        self.assertTrue(meta["last_success_sync"])
        second, _ = self.load(self.page())
        self.assertEqual(second.status, "unchanged")
        self.assertEqual(second.content_hash, first.content_hash)

    def test_api_failure_uses_cache(self):
        self.load(self.page())
        out, _ = self.load(NotionError("down", status=503, code="service_unavailable", retryable=True))
        self.assertEqual(out.status, "cache_fallback")
        self.assertTrue(out.available)

    def test_truncated_never_overwrites_cache(self):
        self.load(self.page())
        out, _ = self.load(self.page("## 03 关键问题库\n| 编号 | q |\n| --- | --- |\n| MEM-09 | x |", truncated=True,
                                     unknown=["b1"]))
        self.assertEqual(out.status, "cache_fallback")
        self.assertEqual([q["id"] for q in out.context["open_questions"]], ["MEM-91", "MEM-92", "ROUTE-91"])
        meta = json.loads((Path(self.tmp.name) / self.source.cache_key / "meta.json").read_text())
        self.assertEqual(meta["content_hash"], tc.content_hash(FIXTURE))

    def test_truncated_without_cache(self):
        out, _ = self.load(self.page(truncated=True))
        self.assertFalse(out.available)
        with mock.patch.object(config, "NOTION_ALLOW_PARTIAL", True):
            out, _ = self.load(self.page(truncated=True))
        self.assertEqual(out.status, "partial")
        self.assertFalse((Path(self.tmp.name) / self.source.cache_key / "context.json").exists())

    def test_failure_without_cache_disables_insights(self):
        out, _ = self.load(NotionError("x", status=401, code="unauthorized"))
        self.assertEqual(out.status, "unavailable")
        self.assertIsNone(out.context)

    def test_empty_parse_keeps_previous_cache(self):
        self.load(self.page())
        out, _ = self.load(self.page("just some text, no structure"))
        self.assertEqual(out.status, "cache_fallback")

    def test_public_mode_filters_even_cached_context(self):
        mode = tc.RunMode(name="public")
        source = tc.ContextSource("notion", PAGE_B, "public")
        client = StaticClient(self.page())
        out = tc.load_context(mode, source=source, cache=self.cache, client_factory=lambda: client, quiet=True)
        self.assertEqual(out.context["previous_insights"], [])
        self.assertNotIn("张三", json.dumps(out.context, ensure_ascii=False))


class ModeAndSourceTests(unittest.TestCase):
    def test_default_is_public(self):
        with mock.patch.object(config, "CONTEXT_MODE", "public"):
            self.assertEqual(tc.resolve_run_mode(env={}).name, "public")

    def test_internal_requires_approval_and_internal_model(self):
        with mock.patch.multiple(config, INTERNAL_CONTEXT_APPROVED=False, INTERNAL_LLM_BASE_URL="",
                                 INTERNAL_LLM_API_KEY="", INTERNAL_LLM_MODEL=""):
            with self.assertRaises(tc.ModeError) as caught:
                tc.resolve_run_mode("internal", env={})
        self.assertIn("INTERNAL_CONTEXT_APPROVED", str(caught.exception))

    def test_internal_refused_in_github_actions(self):
        with self.assertRaises(tc.ModeError):
            tc.resolve_run_mode("internal", env={"GITHUB_ACTIONS": "true"})

    def test_internal_ok_when_everything_is_set(self):
        with mock.patch.multiple(config, INTERNAL_CONTEXT_APPROVED=True, INTERNAL_LLM_BASE_URL="http://llm",
                                 INTERNAL_LLM_API_KEY="k", INTERNAL_LLM_MODEL="m", NOTION_PAGE_ID=PAGE_A,
                                 NOTION_TOKEN=FAKE_TOKEN, INTERNAL_OUTPUT_DIR="internal_reports",
                                 INTERNAL_NOTIFICATION_TO=["team@example.com"]):
            mode = tc.resolve_run_mode("internal", env={})
        self.assertTrue(mode.internal)
        self.assertEqual(mode.recipients_override, ["team@example.com"])
        self.assertEqual(mode.llm_model, "m")

    def test_public_never_reads_internal_page(self):
        with mock.patch.multiple(config, NOTION_PAGE_ID=PAGE_A, NOTION_PUBLIC_PAGE_ID="", NOTION_TOKEN=FAKE_TOKEN,
                                 PUBLIC_CONTEXT_FILE="does/not/exist.md"):
            source, reason = tc.resolve_source(tc.RunMode(name="public"))
        self.assertIsNone(source)
        self.assertIn("no reviewed public context", reason)

    def test_public_page_cannot_be_the_internal_page(self):
        with mock.patch.multiple(config, NOTION_PAGE_ID=PAGE_A, NOTION_PUBLIC_PAGE_ID=PAGE_A.upper(),
                                 NOTION_TOKEN=FAKE_TOKEN):
            source, reason = tc.resolve_source(tc.RunMode(name="public"))
        self.assertIsNone(source)
        self.assertIn("internal page", reason)

    def test_public_file_needs_approval(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "ctx.md"
            path.write_text("---\nreview_status: draft\n---\n" + FIXTURE, encoding="utf-8")
            src = tc.ContextSource("file", str(path), "public")
            cache = tc.ContextCache(tmp)
            out = tc.load_context(tc.RunMode(name="public"), source=src, cache=cache, quiet=True)
            self.assertEqual(out.status, "disabled")
            path.write_text("---\nreview_status: approved\n---\n" + FIXTURE, encoding="utf-8")
            out = tc.load_context(tc.RunMode(name="public"), source=src, cache=cache, quiet=True)
            self.assertEqual(out.status, "fresh")

    def test_repo_public_context_is_safe_to_publish(self):
        meta, body = tc.split_front_matter((ROOT / "context" / "public_context.md").read_text(encoding="utf-8"))
        self.assertEqual(meta.get("scope"), "public")
        if meta.get("review_status") == "approved":
            self.assertTrue(meta.get("reviewed_at"))
        # HTML comments are reviewer instructions, which name the things to keep out.
        visible = re.sub(r"<!--.*?-->", "", body, flags=re.S).lower()
        self.assertEqual([m for m in tc.GENERIC_INTERNAL_MARKERS if m.lower() in visible], [])


# ---------------------------------------------------------------------------
GOOD_ZH = "JiuwenMemory 已支持按预算展开概要、片段和全文，可在相同 Token 预算下比较新方法与现有方案对跨应用任务所需原始证据的召回能力，并记录端侧时延。"


class ValidationTests(unittest.TestCase):
    def item(self, **kw):
        base = {"title": "T", "summary": "一种新的分层记忆检索方法，在长对话基准上取得提升。", "url": "https://arxiv.org/abs/1"}
        base.update(kw)
        return base

    def test_good_insight_kept(self):
        card, reason = insights.finalize_item(
            self.item(),
            {"technical_insight": GOOD_ZH, "primary_topic": "Agent Memory", "matched_question_ids": ["MEM-92", "FAKE-99"],
             "insight_confidence": "high", "insight_basis": "open_source"},
            "zh", ["MEM-91", "MEM-92"])
        self.assertEqual(reason, "")
        self.assertEqual(card["technical_insight"], GOOD_ZH)
        self.assertEqual(card["matched_question_ids"], ["MEM-92"])
        self.assertEqual(card["primary_topic"], "Agent Memory")
        self.assertEqual(card["source_url"], "https://arxiv.org/abs/1")

    def test_rejections(self):
        cases = {
            "length": "太短的洞见。",
            "generic phrase": GOOD_ZH[:-6] + "，有助于提升 Agent 智能化水平。",
            "repeats summary": "一种新的分层记忆检索方法，在长对话基准上取得提升，在长对话基准上取得提升，在长对话基准上取得提升了很多。",
            "unnamed baseline": "该方法在消费级 GPU 上实现了低延迟的实时操控，值得与现有高延迟模型进行对比，观察在高频闭环控制中的性能表现。",
        }
        for expected, text in cases.items():
            with self.subTest(expected=expected):
                card, reason = insights.finalize_item(self.item(), {"technical_insight": text, "insight_confidence": "high"},
                                                      "zh", [])
                self.assertTrue(reason.startswith(expected), reason)
                self.assertIsNone(card["technical_insight"])
                self.assertEqual(card["insight_status"], "null")

    def test_strong_keyword_topic_overrides_unsupported_model_topic(self):
        item = self.item(title="SwiftWAM: Latent World-Action Models for Real-Time Manipulation", summary="robot control")
        card, _ = insights.finalize_item(item, {"technical_insight": None, "primary_topic": "Agent Memory"}, "zh", [],
                                         "physical_ai")
        self.assertEqual(card["primary_topic"], "Physical AI")
        card, _ = insights.finalize_item(self.item(), {"technical_insight": None, "primary_topic": "Agent Memory"}, "zh",
                                         [], "coding_agent")
        self.assertEqual(card["primary_topic"], "Agent Memory")

    def test_english_unnamed_baseline(self):
        text = ("SwiftWAM's approach to reducing inference latency can be compared against existing high-latency models "
                "to evaluate its effectiveness in maintaining high-frequency control on consumer GPUs.")
        _, reason = insights.finalize_item(self.item(summary="x"), {"technical_insight": text,
                                                                    "insight_confidence": "high"}, "en", [])
        self.assertEqual(reason, "unnamed baseline")

    def test_low_confidence_and_null(self):
        card, reason = insights.finalize_item(self.item(), {"technical_insight": GOOD_ZH, "insight_confidence": "low"}, "zh", [])
        self.assertEqual(reason, "confidence low")
        card, reason = insights.finalize_item(self.item(), {"technical_insight": None}, "zh", [])
        self.assertEqual(reason, "")
        self.assertIsNone(card["technical_insight"])

    def test_english_bounds(self):
        text = ("Compare the hierarchical retrieval against JiuwenMemory's budgeted expansion of summaries, "
                "snippets and full text at the same token budget, measuring evidence recall on cross-app tasks "
                "and on-device latency.")
        card, reason = insights.finalize_item(self.item(summary="A new method."), {"technical_insight": text,
                                                                                 "insight_confidence": "medium"}, "en", [])
        self.assertEqual(reason, "")


class PrivacyTests(unittest.TestCase):
    def report(self, insight, summary="ok"):
        return {"summary": ["highlight"], "categories": [{"key": "agent_memory", "name": "Agent Memory", "items": [
            {"title": "T", "summary": summary, "url": "u", "technical_insight": insight,
             "matched_question_ids": ["MEM-91"], "insight_basis": "analysis"}]}]}

    def test_question_id_in_insight_is_dropped(self):
        out, findings = insights.scrub_public_report(self.report("对照 MEM-91 的做法 " + GOOD_ZH))
        item = out["categories"][0]["items"][0]
        self.assertIsNone(item["technical_insight"])
        self.assertEqual(item["matched_question_ids"], [])
        self.assertNotIn("insight_basis", item)
        self.assertTrue(findings)
        self.assertNotIn("MEM-91", " ".join(findings))

    def test_notion_link_and_token_are_removed(self):
        out, _ = insights.scrub_public_report(self.report(GOOD_ZH + " https://www.notion.so/abc",
                                                          summary="leak " + FAKE_TOKEN))
        item = out["categories"][0]["items"][0]
        self.assertIsNone(item["technical_insight"])
        self.assertNotIn(FAKE_TOKEN, item["summary"])

    def test_denylist_term(self):
        with mock.patch.object(config, "PRIVACY_DENYLIST", "Project Bluebird"):
            out, _ = insights.scrub_public_report(self.report("Project Bluebird " + GOOD_ZH))
        self.assertIsNone(out["categories"][0]["items"][0]["technical_insight"])
        with mock.patch.object(config, "PRIVACY_DENYLIST", "Project Bluebird"):
            out, _ = insights.scrub_public_report(self.report(GOOD_ZH, summary="about project bluebird plans"))
        self.assertEqual(out["categories"][0]["items"][0]["summary"], "about [redacted] plans")

    def test_clean_insight_survives(self):
        out, findings = insights.scrub_public_report(self.report(GOOD_ZH))
        self.assertEqual(out["categories"][0]["items"][0]["technical_insight"], GOOD_ZH)
        self.assertEqual(findings, [])


# ---------------------------------------------------------------------------
def sample_report(lang="zh", insight=GOOD_ZH, status="ok"):
    return {
        "status": "success", "date": "2026-12-17", "lang": lang, "theme": "blue", "kind": "daily",
        "summary": ["A"], "keywords": ["k"],
        "categories": [{"key": "agent_memory", "name": "Agent Memory", "icon": "🧠", "items": [
            {"title": "With insight", "summary": "S1", "url": "https://arxiv.org/abs/2612.00001", "tags": ["arXiv"],
             "technical_insight": insight, "primary_topic": "Agent Memory", "insight_status": status,
             "matched_question_ids": ["MEM-92"], "insight_confidence": "high"},
            {"title": "No insight", "summary": "S2", "url": "https://arxiv.org/abs/2612.00002", "tags": [],
             "technical_insight": None, "insight_status": "null"},
            {"title": "Legacy", "summary": "S3", "url": "https://arxiv.org/abs/2612.00003", "tags": []},
        ]}],
    }


class RenderingTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.builder = PageBuilder(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_html_block_escaping_and_roundtrip(self):
        report = sample_report(insight="<script>alert(1)</script> " + GOOD_ZH)
        html = Path(self.builder.build_daily(report)).read_text(encoding="utf-8")
        self.assertEqual(html.count('class="news-insight"'), 1)
        self.assertIn("💡 技术洞见", html)
        self.assertNotIn("<script>", html)
        self.assertIn("&lt;script&gt;", html)
        self.assertIn('data-insight="none"', html)
        self.assertNotIn("MEM-92", html, "question ids never render in public pages")
        cards = self.builder._read_daily_cards(Path(self.tmp.name) / "2026-12-17-zh.html")
        self.assertEqual(cards[0]["technical_insight"], "<script>alert(1)</script> " + GOOD_ZH)
        self.assertEqual(cards[0]["primary_topic"], "Agent Memory")
        self.assertEqual(cards[1].get("insight_status"), "null")
        self.assertNotIn("technical_insight", cards[2])
        self.assertEqual(cards[0]["summary"], "S1")

    def test_english_label_and_internal_meta(self):
        builder = PageBuilder(self.tmp.name, show_insight_meta=True)
        html = Path(builder.build_daily(sample_report(lang="en"))).read_text(encoding="utf-8")
        self.assertIn("💡 Technical Insight", html)
        self.assertIn("MEM-92 · high", html)

    def test_weekly_carries_insights(self):
        self.builder.build_daily(sample_report())
        items = self.builder.collect_week_items("2026-12-12", "2026-12-18", "zh")
        self.assertEqual(len(items), 3)
        proc = ContentProcessor(key="test")
        proc.api_client = FakeLLM(['{"summary": ["x"], "keywords": [], "order": ["1", "2", "3"]}'])
        report = proc.rank_week(items, "2026-12-18", "zh")
        cards = report["categories"][0]["items"]
        self.assertEqual(cards[0]["technical_insight"], GOOD_ZH)
        self.assertEqual(len(proc.api_client.calls), 1, "no context → no insight call")

    def test_email_rows(self):
        html, plain = build_inline_report_email(sample_report(insight="<b>x</b> " + GOOD_ZH), "https://x/y.html", "zh")
        self.assertEqual(html.count("💡 技术洞见"), 1)
        self.assertIn("&lt;b&gt;x&lt;/b&gt;", html)
        self.assertIn("border-left:2px solid #3a3a3a", html)
        self.assertIn("💡 技术洞见：", plain)
        html_en, plain_en = build_inline_report_email(sample_report(lang="en"), "https://x", "en")
        self.assertIn("💡 Technical Insight", html_en)
        self.assertIn("💡 Technical Insight: ", plain_en)

    def test_email_without_insights_matches_legacy_layout(self):
        report = sample_report(insight=None)
        html, _ = build_inline_report_email(report, "https://x", "zh")
        self.assertNotIn("💡", html)

    def test_dry_run_mail_is_written_not_sent(self):
        alerts = AlertManager(preview_dir=self.tmp.name, recipients_override=["a@example.com"])
        sent = alerts.notify_success("2026-12-17", 3, mail_locale="zh", report=sample_report())
        self.assertFalse(sent)
        self.assertTrue(list(Path(self.tmp.name).glob("mail-*.html")))


# ---------------------------------------------------------------------------
class FakeLLM:
    """Mimics openai client.chat.completions.create."""

    def __init__(self, outputs):
        self.outputs = list(outputs)
        self.calls = []
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self._create))

    def _create(self, **kw):
        self.calls.append(kw)
        out = self.outputs.pop(0)
        if isinstance(out, Exception):
            raise out
        return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=out))])


BUNDLE = {
    "title": "Focus digest", "link": "", "content": "", "company_posts": [],
    "papers": [{"id": "2612.00001", "title": "HierMem: hierarchical agent memory retrieval under token budgets",
                "summary": "We propose a hierarchical memory retrieval method...", "url": "https://arxiv.org/abs/2612.00001",
                "published": "2026-12-17", "topics": ["agent_memory"]}],
    "window_start": "2026-12-11", "window_end": "2026-12-17", "company_start": "2026-12-17", "company_end": "2026-12-17",
}
MODEL_JSON = json.dumps({
    "status": "success", "summary": ["HierMem"], "keywords": ["memory"],
    "categories": [{"key": "agent_memory", "name": "Agent Memory", "icon": "🧠", "items": [{
        "title": "HierMem", "summary": "HierMem 提出分层记忆检索。", "url": "https://arxiv.org/abs/2612.00001",
        "tags": ["arXiv"], "primary_topic": "Agent Memory", "matched_question_ids": ["MEM-92"],
        "technical_insight": GOOD_ZH, "insight_confidence": "high", "insight_basis": "open_source"}]}],
}, ensure_ascii=False)


class AnalyzerTests(unittest.TestCase):
    def test_without_context_prompt_is_unchanged(self):
        proc = ContentProcessor(key="test")
        proc.api_client = FakeLLM([MODEL_JSON])
        report = proc.process_news(BUNDLE, "2026-12-17", "zh")
        call = proc.api_client.calls[0]
        self.assertEqual(len(call["messages"]), 1)
        prompt = call["messages"][0]["content"]
        self.assertNotIn("TECHNICAL_CONTEXT", prompt)
        self.assertNotIn("technical_insight", prompt)
        self.assertNotIn("technical_insight", report["categories"][0]["items"][0])

    def test_single_call_with_context(self):
        ctx = tc.parse_context(FIXTURE)
        proc = ContentProcessor(key="test", tech_context=ctx)
        proc.api_client = FakeLLM([MODEL_JSON])
        report = proc.process_news(BUNDLE, "2026-12-17", "zh")
        self.assertEqual(len(proc.api_client.calls), 1)
        msgs = proc.api_client.calls[0]["messages"]
        self.assertEqual(msgs[0]["role"], "system")
        self.assertIn("TECHNICAL_CONTEXT", msgs[1]["content"])
        self.assertIn("insight directions: Agent Memory", msgs[1]["content"])
        self.assertNotIn("INTERVIEW-SECRET-MARKER", msgs[1]["content"])
        item = report["categories"][0]["items"][0]
        self.assertEqual(item["technical_insight"], GOOD_ZH)
        self.assertEqual(item["matched_question_ids"], ["MEM-92"])

    def test_bad_json_falls_back_to_plain_summary(self):
        ctx = tc.parse_context(FIXTURE)
        proc = ContentProcessor(key="test", tech_context=ctx)
        plain = json.loads(MODEL_JSON)
        for cat in plain["categories"]:
            for it in cat["items"]:
                for k in ("technical_insight", "primary_topic", "matched_question_ids", "insight_confidence", "insight_basis"):
                    it.pop(k)
        proc.api_client = FakeLLM(["{not json", json.dumps(plain, ensure_ascii=False)])
        report = proc.process_news(BUNDLE, "2026-12-17", "zh")
        self.assertEqual(report["status"], "success")
        self.assertEqual(len(proc.api_client.calls), 2)
        self.assertNotIn("TECHNICAL_CONTEXT", proc.api_client.calls[1]["messages"][-1]["content"])

    def test_weekly_fill_only_for_missing(self):
        ctx = tc.parse_context(FIXTURE)
        proc = ContentProcessor(key="test", tech_context=ctx)
        reply = json.dumps({"items": [{"id": "1", "technical_insight": GOOD_ZH, "primary_topic": "Agent Memory",
                                       "insight_confidence": "high"}]}, ensure_ascii=False)
        proc.api_client = FakeLLM([reply])
        report = sample_report(insight="已有洞见" + GOOD_ZH)
        with mock.patch("llm_analyzer.fetch_abstracts", return_value={"2612.00003": "abstract"}):
            proc.fill_missing_insights(report, "zh")
        items = report["categories"][0]["items"]
        self.assertEqual(len(proc.api_client.calls), 1)
        prompt = proc.api_client.calls[0]["messages"][-1]["content"]
        self.assertIn("Legacy", prompt)
        self.assertNotIn("No insight", prompt)
        self.assertIn("source text: abstract", prompt)
        self.assertEqual(items[2]["technical_insight"], GOOD_ZH)
        self.assertIsNone(items[1]["technical_insight"])

    def test_weekly_revalidates_reused_insights(self):
        proc = ContentProcessor(key="test", tech_context=tc.parse_context(FIXTURE))
        proc.api_client = FakeLLM([json.dumps({"items": []})])
        report = sample_report(insight="该方法值得与现有高延迟模型进行对比，观察在高频闭环控制中的性能表现，尤其是在计算资源有限的情况下。")
        with mock.patch("llm_analyzer.fetch_abstracts", return_value={}):
            proc.fill_missing_insights(report, "zh")
        first = report["categories"][0]["items"][0]
        self.assertIsNone(first["technical_insight"])
        self.assertEqual(first["insight_status"], "null")
        self.assertNotIn("With insight", proc.api_client.calls[0]["messages"][-1]["content"])


class HistoricalPagesTests(unittest.TestCase):
    def test_every_published_daily_still_parses(self):
        builder = PageBuilder(str(ROOT / "docs"))
        pages = sorted((ROOT / "docs").glob("2026-*-*.html"))
        self.assertTrue(pages)
        for path in pages:
            cards = builder._read_daily_cards(path)
            for card in cards:
                self.assertTrue(card["title"])
                self.assertNotIn("technical_insight", card)


if __name__ == "__main__":
    unittest.main()
