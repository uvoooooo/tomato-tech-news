"""
Local test bench for technical insights. Never sends mail, never writes docs/ or state/, never touches git.
Everything it produces goes to .preview/lab/ (gitignored).

  python scripts/insight_lab.py notion   [--source public|internal]   Notion connection (status, hash, counts)
  python scripts/insight_lab.py parse    [--source ...] [--file F]    Markdown → structured fields (counts, ids)
  python scripts/insight_lab.py match    [--source ...]               topic + question matching on past news
  python scripts/insight_lab.py cache    [--source ...]               cache reuse, outage, truncated page, no cache
  python scripts/insight_lab.py generate [--lang zh|en] [--count 5]    LLM insights for past news, with vs without context
  python scripts/insight_lab.py preview  [--screenshot]               zh/en daily, weekly and mail previews
  python scripts/insight_lab.py privacy                                scan public outputs for internal content
  python scripts/insight_lab.py history                                old pages still parse and render
  python scripts/insight_lab.py all      [--skip-llm]

--source internal reads the internal Notion page into the local cache only. It is never sent to an LLM
here unless --mode internal passes the internal-mode checks (approval + internal model).
"""
import argparse
import asyncio
import json
import os
import re
import subprocess
import sys
import tempfile
import unittest
from collections import Counter
from pathlib import Path
from typing import Any, Dict, List, Optional

BASE_DIR = Path(__file__).resolve().parent
ROOT = BASE_DIR.parent
sys.path.insert(0, str(BASE_DIR))

import config  # noqa: E402
import insights  # noqa: E402
import tech_context as tc  # noqa: E402
from html_generator import PageBuilder  # noqa: E402
from notifier import AlertManager  # noqa: E402

LAB = ROOT / config.PREVIEW_DIR / "lab"
DOCS = ROOT / config.OUTPUT_DIR


def banner(title: str) -> None:
    print(f"\n━━━━ {title} ━━━━")


def check(ok: bool, label: str, results: List[tuple]) -> bool:
    results.append((ok, label))
    print(f"   {'✅' if ok else '❌'} {label}")
    return ok


# --- Context loading ----------------------------------------------------------------
def source_for(kind: str, path: Optional[str] = None) -> tuple:
    """(RunMode, ContextSource or None, reason)."""
    if path:
        return tc.RunMode(name="public"), tc.ContextSource("file", str(Path(path).resolve()), "public"), ""
    if kind == "internal":
        if not (config.NOTION_TOKEN and config.NOTION_PAGE_ID):
            return tc.RunMode(name="internal"), None, "NOTION_TOKEN / NOTION_PAGE_ID not set"
        return tc.RunMode(name="internal"), tc.ContextSource("notion", config.NOTION_PAGE_ID, "internal"), ""
    mode = tc.RunMode(name="public")
    source, reason = tc.resolve_source(mode)
    return mode, source, reason


def load(kind: str, path: Optional[str] = None, quiet: bool = False) -> tc.ContextLoad:
    mode, source, reason = source_for(kind, path)
    if source is None:
        print(f"   ⚠️ no {kind} context source: {reason}")
        return tc.ContextLoad(None, "disabled", mode.name, reason=reason)
    # Lab only: a draft public file may be used locally; the pipeline requires review_status: approved.
    return tc.load_context(mode, source=source, allow_draft=True, quiet=quiet)


def print_stats(ctx: Dict[str, Any]) -> None:
    stats = tc.context_stats(ctx)
    print("   " + ", ".join(f"{k}={v}" for k, v in stats.items()))


# --- Commands -------------------------------------------------------------------
def cmd_notion(args, results) -> None:
    banner(f"Notion connection ({args.source})")
    mode, source, reason = source_for(args.source)
    if source is None:
        check(False, f"no {args.source} context source: {reason}", results)
        return
    if source.kind != "notion":
        print(f"   ℹ️ public context comes from {source.label}; no public Notion page configured (NOTION_PUBLIC_PAGE_ID)")
        return
    out = tc.load_context(mode, source=source)
    check(out.status in ("fresh", "unchanged"), f"Notion GET page markdown → {out.status} (hash {out.content_hash[:8]})",
          results)
    if out.context:
        print_stats(out.context)


def cmd_parse(args, results) -> None:
    banner(f"Markdown parsing ({args.file or args.source})")
    out = load(args.source, args.file, quiet=True)
    ctx = out.context
    if not check(ctx is not None, f"context loaded: {out.status}", results):
        return
    print_stats(ctx)
    raw_kinds = [s["kind"] for s in ctx.get("sections") or []]
    print(f"   sections: {raw_kinds}")
    fields = ("topic", "existing_capabilities", "open_questions", "technical_constraints", "evidence_sources",
              "previous_insights", "insight_generation_rules")
    check(all(f in ctx for f in fields), "all structured fields present", results)
    check(bool(ctx["existing_capabilities"]) and bool(ctx["open_questions"]), "capabilities and questions parsed",
          results)
    unmapped = [q["id"] for q in ctx["open_questions"] if not q.get("topic_keys")]
    check(not unmapped, f"every question mapped to a direction (unmapped: {unmapped})", results)
    by_topic = Counter(k for c in ctx["existing_capabilities"] for k in c.get("topic_keys", []))
    print(f"   capabilities per direction: {dict(by_topic)}")
    print("   questions → directions: " + ", ".join(
        f"{q['id']}→{'/'.join(q['topic_keys'])}" for q in ctx["open_questions"]))
    status = Counter(c.get("evidence_status", "") for c in ctx["existing_capabilities"])
    print(f"   evidence status: {dict(status)}")
    if ctx.get("excluded_sections"):
        print(f"   excluded sections: {len(ctx['excluded_sections'])}")


def recent_cards(lang: str, limit_pages: int = 25) -> List[Dict[str, Any]]:
    builder = PageBuilder(str(DOCS))
    cards = []
    for path in sorted(DOCS.glob(f"2026-*-{lang}.html"), reverse=True)[:limit_pages]:
        for card in builder._read_daily_cards(path):
            card["date"] = path.name[:10]
            cards.append(card)
    return cards


def category_key(card: Dict[str, Any]) -> Optional[str]:
    name = re.sub(r"^[^\w]+", "", card.get("category") or "").strip()
    return tc.topic_key_from_name(name)


def cmd_match(args, results) -> None:
    banner("Topic and question matching on past news")
    ctx = load(args.source, args.file, quiet=True).context
    cards = recent_cards("en", 12)
    hits = Counter()
    for card in cards[:40]:
        primary, related = insights.item_topics(card["title"], card.get("summary", ""), category_key(card))
        ids = []
        if ctx and primary:
            sel = insights.select_for_topics(ctx, [primary], card["title"] + " " + card.get("summary", ""))
            ids = [q["id"] for q in sel[primary]["questions"]][:3]
        hits[primary or "-"] += 1
        label = tc.TOPIC_BY_KEY[primary]["name"] if primary else "(no direction → insight usually null)"
        rel = f" +{','.join(related)}" if related else ""
        print(f"   [{label}{rel}] {card['title'][:70]}" + (f"  ⇢ {', '.join(ids)}" if ids else ""))
    print(f"   distribution: {dict(hits)}")
    check(sum(v for k, v in hits.items() if k != "-") > 0, "at least some past items match a direction", results)


class _FailingClient:
    def __init__(self, error):
        self.error = error

    def retrieve_page_markdown(self, page_id):
        raise self.error


class _PageClient:
    def __init__(self, page):
        self.page = page

    def retrieve_page_markdown(self, page_id):
        return self.page


def cmd_cache(args, results) -> None:
    banner("Cache and fallback")
    from notion_client import NotionError, PageMarkdown

    print("   offline unit cases (fake Notion responses):")
    sys.path.insert(0, str(ROOT / "tests"))
    import test_insights

    suite = unittest.TestSuite()
    loader = unittest.TestLoader()
    for case in (test_insights.NotionClientTests, test_insights.CacheAndFallbackTests):
        suite.addTests(loader.loadTestsFromTestCase(case))
    with open(os.devnull, "w") as sink:
        run = unittest.TextTestRunner(stream=sink, verbosity=0).run(suite)
    check(run.wasSuccessful(), f"{run.testsRun} retry/cache/fallback cases pass", results)

    mode, source, reason = source_for(args.source)
    if source is None:
        print(f"   (live checks skipped: {reason})")
        return
    print(f"   live checks against the real {args.source} source, in a throwaway cache copy:")
    with tempfile.TemporaryDirectory() as tmp:
        cache = tc.ContextCache(tmp)
        first = tc.load_context(mode, source=source, cache=cache, allow_draft=True, quiet=True)
        if not check(first.status == "fresh", f"first sync → {first.status} {first.reason}".strip(), results):
            return
        again = tc.load_context(mode, source=source, cache=cache, allow_draft=True, quiet=True)
        check(again.status == "unchanged", f"same content → {again.status} (hash reused)", results)
        if source.kind != "notion":
            return
        down = tc.load_context(mode, source=source, cache=cache, quiet=True,
                               client_factory=lambda: _FailingClient(NotionError("x", 503, "service_unavailable", True)))
        check(down.status == "cache_fallback" and down.available, f"Notion 503 → {down.status}", results)
        cut = PageMarkdown(source.ident, "## 03 关键问题库\n| 编号 | 问题 |\n| --- | --- |\n| MEM-99 | x |", True, ["b"])
        trunc = tc.load_context(mode, source=source, cache=cache, quiet=True, client_factory=lambda: _PageClient(cut))
        kept = trunc.content_hash == first.content_hash and "MEM-99" not in tc.context_question_ids(trunc.context)
        check(trunc.status == "cache_fallback" and kept, "truncated page → previous cache kept", results)
        empty = tc.ContextCache(str(Path(tmp) / "empty"))
        none = tc.load_context(mode, source=source, cache=empty, quiet=True,
                               client_factory=lambda: _FailingClient(NotionError("x", 401, "unauthorized")))
        check(none.status == "unavailable" and not none.available, "no cache + failure → insights skipped", results)


def pick_items(lang: str, count: int) -> List[Dict[str, Any]]:
    """Recent past items, spread over directions, preferring arXiv links (abstract available)."""
    cards = recent_cards(lang)
    buckets: Dict[str, List[Dict[str, Any]]] = {}
    for card in cards:
        primary, _ = insights.item_topics(card["title"], card.get("summary", ""), category_key(card))
        buckets.setdefault(primary or "-", []).append(card)
    for bucket in buckets.values():
        bucket.sort(key=lambda c: 0 if "arxiv.org" in (c.get("url") or "") else 1)
    picked, seen = [], set()
    order = [k for k in buckets if k != "-"] + (["-"] if "-" in buckets else [])
    while len(picked) < count and any(buckets.values()):
        for key in order:
            if buckets.get(key) and len(picked) < count:
                card = buckets[key].pop(0)
                if card["url"] not in seen:
                    seen.add(card["url"])
                    picked.append(card)
    return picked


def cmd_generate(args, results) -> None:
    banner(f"LLM insights for {args.count} past items ({args.lang}), with vs without context")
    from arxiv_fetcher import fetch_abstracts
    from llm_analyzer import ARXIV_ID, ContentProcessor

    if args.mode == "internal":
        try:
            run_mode = tc.resolve_run_mode("internal")
        except tc.ModeError as err:
            check(False, f"internal mode not runnable here: {err}", results)
            return
        ctx_load = load("internal")
    else:
        run_mode = tc.RunMode(name="public")
        ctx_load = load("public")
        if not config.OPENROUTER_API_KEY:
            check(False, "OPENROUTER_API_KEY missing", results)
            return
    if not check(ctx_load.available, f"context for generation: {ctx_load.status} ({ctx_load.source_label})", results):
        return

    items = pick_items(args.lang, args.count)
    ids = [m.group(1) for m in (ARXIV_ID.search(i.get("url") or "") for i in items) if m]
    abstracts = fetch_abstracts(ids)
    batch = []
    for item in items:
        match = ARXIV_ID.search(item.get("url") or "")
        batch.append({"title": item["title"], "summary": item.get("summary", ""), "url": item.get("url", ""),
                      "category": item.get("category", ""), "date": item.get("date", ""),
                      "abstract": abstracts.get(match.group(1), "") if match else ""})
    print(f"   {len(batch)} items, {len(abstracts)} arXiv abstracts fetched")

    proc = ContentProcessor(tech_context=ctx_load, mode=run_mode)
    with_ctx = proc.generate_insights(batch, args.lang)
    without = proc.generate_insights(batch, args.lang, context=None)
    rows = []
    for item, a, b in zip(batch, with_ctx, without):
        rows.append({
            "date": item["date"], "category": item["category"], "title": item["title"], "summary": item["summary"],
            "source_url": item["url"], "had_abstract": bool(item["abstract"]),
            "with_context": {k: a.get(k) for k in ("technical_insight", "primary_topic", "matched_question_ids",
                                                   "insight_confidence", "insight_basis", "drop_reason")},
            "without_context": {k: b.get(k) for k in ("technical_insight", "primary_topic", "insight_confidence",
                                                      "insight_basis", "drop_reason")},
        })
        print(f"\n   ▸ {item['title'][:90]}")
        print(f"     summary : {item['summary'][:140]}")
        print(f"     context : {a.get('technical_insight') or '(null) ' + (a.get('drop_reason') or '')}"
              f"  [{a.get('primary_topic')}, {', '.join(a.get('matched_question_ids') or [])}, {a.get('insight_confidence')}]")
        print(f"     no ctx  : {b.get('technical_insight') or '(null) ' + (b.get('drop_reason') or '')}")
    LAB.mkdir(parents=True, exist_ok=True)
    out = LAB / f"generate-{args.mode}-{args.lang}.json"
    out.write_text(insights.dumps(rows), encoding="utf-8")
    print(f"\n   saved {out.relative_to(ROOT)}")
    made = sum(1 for r in rows if r["with_context"]["technical_insight"])
    check(len(rows) == len(batch), f"{made}/{len(rows)} items got an insight with context", results)


SAMPLE_INSIGHT = {
    "zh": "示例：JiuwenMemory 已支持按预算展开概要、片段和全文，可在相同 Token 预算下比较该方法与现有方案的证据召回，并记录端侧检索时延。",
    "en": "Sample: JiuwenMemory already expands summaries, snippets and full text within a token budget; compare evidence "
          "recall at the same budget and record on-device retrieval latency.",
}


def preview_report(lang: str) -> Dict[str, Any]:
    path = LAB / f"generate-public-{lang}.json"
    rows = json.loads(path.read_text(encoding="utf-8")) if path.exists() else []
    if not rows:
        cards = pick_items(lang, 4)
        rows = [{"title": c["title"], "summary": c.get("summary", ""), "source_url": c["url"], "category": c["category"],
                 "with_context": {"technical_insight": SAMPLE_INSIGHT[lang] if i % 2 == 0 else None}}
                for i, c in enumerate(cards)]
    grouped: Dict[str, List[Dict[str, Any]]] = {}
    for row in rows:
        ins = row["with_context"]
        grouped.setdefault(row.get("category") or "News", []).append({
            "title": row["title"], "summary": row["summary"], "url": row["source_url"], "tags": ["preview"],
            "technical_insight": ins.get("technical_insight"), "primary_topic": ins.get("primary_topic"),
            "insight_status": "ok" if ins.get("technical_insight") else "null",
            "matched_question_ids": ins.get("matched_question_ids") or [],
        })
    first = next(iter(grouped))
    grouped[first].append({"title": "Legacy item without insight fields (historical data)", "summary": "—",
                           "url": "https://example.com/legacy", "tags": ["legacy"]})
    return {"status": "success", "date": "2099-01-01", "lang": lang, "theme": "blue", "kind": "daily",
            "summary": [r["title"] for r in rows[:3]], "keywords": ["preview"],
            "categories": [{"key": k, "name": k, "icon": "", "items": v} for k, v in grouped.items()]}


def cmd_preview(args, results) -> None:
    banner("zh/en page, weekly and mail previews")
    out_dir = LAB / "site"
    builder = PageBuilder(str(out_dir))
    builder.write_styles()
    alerts = AlertManager(preview_dir=str(LAB / "mail"), recipients_override=["preview@example.com"],
                          report_base_url="https://example.invalid/tomato")
    pages = []
    for lang in ("zh", "en"):
        report, findings = insights.scrub_public_report(preview_report(lang))
        for line in findings:
            print(f"   🔒 {line}")
        pages.append(builder.build_daily(dict(report)))
        weekly = dict(report, kind="weekly", window_start="2098-12-27", window_end="2099-01-01")
        pages.append(builder.build_daily(weekly))
        alerts.notify_success("2099-01-01", 0, mail_locale=lang, report=report)
        html = Path(pages[-2]).read_text(encoding="utf-8")
        label = config.I18N[lang]["insight_label"]
        shown = sum(1 for c in report["categories"] for i in c["items"] if i.get("technical_insight"))
        check(html.count('class="news-insight"') == shown and (label in html) == bool(shown),
              f"{lang}: {shown} insight block(s), null and legacy items render without one", results)
        check(not insights.INTERNAL_QUESTION_ID.search(html) and "P-MEM" not in html,
              f"{lang}: no question ids in page", results)
    for path in pages:
        print(f"   page: {Path(path).relative_to(ROOT)}")
    for path in sorted((LAB / "mail").glob("mail-*.html")):
        print(f"   mail: {path.relative_to(ROOT)}")
    if args.screenshot:
        asyncio.run(screenshots([Path(p) for p in pages[:3:2]] + sorted((LAB / "mail").glob("mail-*.html"))))


async def screenshots(paths: List[Path]) -> None:
    try:
        from playwright.async_api import async_playwright
    except ImportError:
        print("   (playwright not installed; screenshots skipped)")
        return
    shots = LAB / "shots"
    shots.mkdir(parents=True, exist_ok=True)
    async with async_playwright() as p:
        try:
            browser = await p.chromium.launch()
        except Exception:  # noqa: BLE001
            browser = await p.chromium.launch(channel="chrome")
        for path in paths:
            for name, width in (("desktop", 1100), ("mobile", 390)):
                page = await browser.new_page(viewport={"width": width, "height": 900})
                await page.goto(path.resolve().as_uri())
                await page.wait_for_timeout(300)
                target = shots / f"{path.stem}-{name}.png"
                await page.screenshot(path=str(target), full_page=True)
                await page.close()
                print(f"   shot: {target.relative_to(ROOT)}")
        await browser.close()


def internal_segments() -> List[str]:
    """Distinctive text from the cached internal page that is not in the reviewed public context."""
    mode, source, _ = source_for("internal")
    if source is None:
        return []
    raw_path = tc.ContextCache()._dir(source.cache_key) / "raw.md"
    if not raw_path.exists():
        return []
    public_text = (ROOT / config.PUBLIC_CONTEXT_FILE).read_text(encoding="utf-8") if (
        ROOT / config.PUBLIC_CONTEXT_FILE).exists() else ""
    text, _ = tc.clean_inline(raw_path.read_text(encoding="utf-8"))
    pieces = re.split(r"[|\n。；;：:，,、（）()「」“”\"<>]+", text)
    out = set()
    for piece in pieces:
        piece = re.sub(r"\s+", " ", piece).strip(" -*#·　")
        cjk = len(re.findall(r"[\u4e00-\u9fff]", piece))
        if (cjk >= 8 or len(piece) >= 24) and piece not in public_text and not piece.startswith("http"):
            out.add(piece)
    return sorted(out)


def public_outputs() -> List[Path]:
    files = [p for p in DOCS.glob("*") if p.suffix in (".html", ".json", ".css") or p.name == ".index.json"]
    preview = ROOT / config.PREVIEW_DIR
    if preview.exists():
        files += [p for p in preview.rglob("*") if p.suffix in (".html", ".txt") or
                  (p.suffix == ".json" and not p.name.startswith("generate-"))]
    files.append(ROOT / config.PUBLIC_CONTEXT_FILE)
    return [p for p in files if p.is_file()]


def cmd_privacy(args, results) -> None:
    banner("Privacy scan of public outputs (docs/, .preview/, public context)")
    files = public_outputs()
    segments = internal_segments()
    terms = tc.load_denylist()
    raw_ids = [config.NOTION_PAGE_ID.replace("-", "")] if config.NOTION_PAGE_ID else []
    print(f"   {len(files)} files; {len(segments)} internal-only text segments from cache; {len(terms)} denylist terms")
    problems = Counter()
    for path in files:
        text = path.read_text(encoding="utf-8", errors="replace")
        flat = text.replace("-", "")
        reasons = insights.leak_reasons(text, terms)
        if path.suffix in (".html", ".json", ".txt") and insights.INTERNAL_QUESTION_ID.search(text):
            reasons.append("question_id")
        if any(r and r in flat for r in raw_ids):
            reasons.append("notion_page_id")
        hits = sum(1 for s in segments if s in text)
        if hits:
            reasons.append(f"internal_text×{hits}")
        for reason in reasons:
            problems[(str(path.relative_to(ROOT)), reason)] += 1
    for (name, reason), _ in sorted(problems.items()):
        print(f"   ⚠️ {name}: {reason}")
    check(not problems, "no secrets, Notion links/ids, internal question ids, denylist terms or internal text", results)

    tracked = subprocess.run(["git", "ls-files"], cwd=ROOT, capture_output=True, text=True).stdout.split()
    bad = [f for f in tracked if f.startswith((".cache/", ".preview/", "internal_reports/")) or f in (".env", ".privacy_denylist")]
    check(not bad, f"no cache/preview/.env files tracked by git ({bad or 'none'})", results)
    paths = [".env", ".cache/tech_context/x", ".preview/x", "internal_reports/x", ".privacy_denylist",
             "docs/2099-01-01-zh.insights.json"]
    ignored = subprocess.run(["git", "check-ignore", *paths], cwd=ROOT, capture_output=True, text=True).stdout.split()
    check(sorted(ignored) == sorted(paths), "env, caches, previews, internal output and sidecars are gitignored", results)


def cmd_history(args, results) -> None:
    banner("Historical pages")
    builder = PageBuilder(str(DOCS))
    pages = sorted(DOCS.glob("2026-*-*.html"))
    total, broken = 0, []
    for path in pages:
        try:
            cards = builder._read_daily_cards(path)
        except Exception as err:  # noqa: BLE001
            broken.append(f"{path.name}: {err}")
            continue
        total += len(cards)
    check(not broken, f"{len(pages)} published dailies parse ({total} cards)", results)
    with tempfile.TemporaryDirectory() as tmp:
        lab = PageBuilder(tmp, history_roots=[tmp, str(DOCS)])
        latest = pages[-1].name[:10]
        items = lab.collect_week_items("2026-12-12", latest, "zh") or lab.collect_week_items("2026-01-01", latest, "zh")
        report = {"status": "success", "date": latest, "lang": "zh", "kind": "weekly", "theme": "blue",
                  "summary": [items[0]["summary"]] if items else [], "keywords": [],
                  "categories": [{"key": "c", "name": "History", "icon": "", "items": items[:10]}]}
        html = Path(lab.build_daily(report)).read_text(encoding="utf-8")
        check(bool(items) and 'class="news-insight"' not in html,
              f"weekly from {len(items)} past items renders without insight blocks", results)
    dirty = subprocess.run(["git", "status", "--porcelain", "docs", "state"], cwd=ROOT, capture_output=True,
                           text=True).stdout.strip()
    check(not dirty, "docs/ and state/ untouched", results)


COMMANDS = {
    "notion": cmd_notion, "parse": cmd_parse, "match": cmd_match, "cache": cmd_cache,
    "generate": cmd_generate, "preview": cmd_preview, "privacy": cmd_privacy, "history": cmd_history,
}


def main() -> int:
    cli = argparse.ArgumentParser(description="Technical-insight test bench (dry run only)")
    cli.add_argument("command", choices=list(COMMANDS) + ["all"])
    cli.add_argument("--source", choices=["public", "internal"], default="public",
                     help="context for notion/parse/match/cache. internal stays local (never sent to an LLM here)")
    cli.add_argument("--file", help="parse/match a local context Markdown file instead")
    cli.add_argument("--mode", choices=["public", "internal"], default="public",
                     help="generate: internal needs the full internal-mode configuration")
    cli.add_argument("--lang", choices=["zh", "en"], default="zh")
    cli.add_argument("--count", type=int, default=5)
    cli.add_argument("--screenshot", action="store_true")
    cli.add_argument("--skip-llm", action="store_true", help="all: skip generate")
    args = cli.parse_args()

    results: List[tuple] = []
    if args.command == "all":
        steps = ["notion", "parse", "match", "cache"] + ([] if args.skip_llm else ["generate"]) + \
                ["preview", "privacy", "history"]
        for name in steps:
            COMMANDS[name](args, results)
    else:
        COMMANDS[args.command](args, results)

    failed = [label for ok, label in results if not ok]
    banner(f"{len(results) - len(failed)}/{len(results)} checks passed")
    for label in failed:
        print(f"   ❌ {label}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
