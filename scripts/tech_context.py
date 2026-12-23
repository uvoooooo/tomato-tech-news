"""
Technical context for per-item insights.

One load per pipeline run: resolve the run mode, read the context source once
(Notion page or reviewed public file), parse the markdown into structured
entries, and cache the result. Every item in that run shares the same context.

Privacy model
-------------
public   (default) reads only a reviewed public source. The internal page id is
         never read in this mode, and the parsed context is filtered again
         before use.
internal reads NOTION_PAGE_ID. Allowed only with INTERNAL_CONTEXT_APPROVED=true,
         an internal model, outside GitHub Actions, and with output routed to
         internal channels.

Raw markdown and parsed context live under TECH_CONTEXT_CACHE_DIR, which is
git-ignored. Logs show hashes and counts, never page content or tokens.
"""
import copy
import hashlib
import json
import os
import re
import tempfile
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

import config
from notion_client import NotionError, NotionMarkdownClient, normalize_page_id

PARSER_VERSION = 1
REPO_ROOT = Path(__file__).resolve().parent.parent

# --- Topic taxonomy ------------------------------------------------------------
# strong keywords score 2, weak keywords score 1. Short English keywords match
# whole words only. "prefixes" map question ids such as MEM-91 to a topic.
TOPICS: List[Dict[str, Any]] = [
    {
        "key": "agent_memory",
        "name": "Agent Memory",
        "prefixes": ["MEM"],
        "categories": ["agent_memory"],
        "strong": ["agent memory", "long-term memory", "episodic memory", "memory system", "memory management",
                   "memory retrieval", "personal memory", "forgetting", "revocation", "user profile",
                   "记忆", "遗忘", "画像", "召回"],
        "weak": ["memory", "memories", "retrieval", "rag", "recall", "personaliz", "context management",
                 "knowledge base", "检索", "上下文", "个性化", "长期"],
    },
    {
        "key": "agent_routing",
        "name": "Agent Routing & Efficiency",
        "prefixes": ["ROUTE"],
        "categories": [],
        "strong": ["router", "routing", "model selection", "model cascade", "cascade", "llm routing",
                   "路由", "选模", "多步骤任务"],
        "weak": ["cost", "efficien", "latency", "token budget", "inference cost", "speculative decoding",
                 "early exit", "test-time compute", "compute budget", "throughput",
                 "成本", "时延", "效率", "开销", "预算", "能耗"],
    },
    {
        "key": "proactive_agent",
        "name": "Proactive Agent",
        "prefixes": ["PRO"],
        "categories": [],
        "strong": ["proactive", "anticipat", "reminder", "interrupt", "ambient agent", "always-on",
                   "主动", "提醒", "打扰"],
        "weak": ["notification", "trigger", "schedul", "cron", "context-aware", "定时", "情境", "触发"],
    },
    {
        "key": "device_integration",
        "name": "Device Integration",
        "prefixes": ["DEV"],
        "categories": [],
        "strong": ["smart home", "iot", "gui agent", "computer use", "computer-use", "mobile agent",
                   "phone agent", "cross-device", "harmonyos", "wearable", "device control",
                   "设备", "智能家居", "跨端", "跨设备", "鸿蒙", "手机"],
        "weak": ["device", "on-device", "android", "ios", "mcp", "a2a", "operating system", "desktop",
                 "端侧", "接入", "终端"],
    },
    {
        "key": "agentic_apps",
        "name": "Agentic Applications",
        "prefixes": ["APP"],
        "categories": [],
        "strong": ["app generation", "application generation", "app builder", "web app", "low-code",
                   "no-code", "vibe coding", "workflow automation", "应用生成", "低代码", "工作流"],
        "weak": ["workflow", "application", "artifact", "deploy", "agentic app", "应用", "发布"],
    },
    {
        "key": "coding_agent",
        "name": "Coding Agent",
        "prefixes": ["CODE"],
        "categories": ["coding_agent"],
        "strong": ["coding agent", "code agent", "swe-bench", "swe-agent", "software engineering agent",
                   "terminal-bench", "codex", "claude code", "编程智能体", "代码智能体", "编程"],
        "weak": ["code", "coding", "repository", "pull request", "debugging", "program synthesis", "代码"],
    },
    {
        "key": "agent_rsi",
        "name": "Agent RSI",
        "prefixes": ["RSI"],
        "categories": ["agent_rsi"],
        "strong": ["self-improv", "self improv", "recursive self", "self-evolv", "self evolv",
                   "自我改进", "自我进化", "自主演进", "自进化"],
        "weak": ["self-play", "meta-learning", "skill library", "experience replay", "evolution",
                 "进化", "经验"],
    },
    {
        "key": "physical_ai",
        "name": "Physical AI",
        "prefixes": ["PHY"],
        "categories": [],
        "strong": ["robot", "robotic", "embodied", "manipulation", "humanoid", "vla", "world model",
                   "world-action", "autonomous driving", "机器人", "具身", "物理智能", "物理执行"],
        "weak": ["driving", "sim-to-real", "simulation", "locomotion", "物理", "操控"],
    },
    {
        "key": "ai_math",
        "name": "AI for Math",
        "prefixes": ["MATH"],
        "categories": ["ai_math"],
        "strong": ["theorem", "lean", "proof", "formal verification", "formalization", "minif2f", "putnam",
                   "imo", "olympiad", "conjecture", "定理", "形式化", "数学"],
        "weak": ["math", "mathematical", "verifier", "rlvr", "reasoning", "推理"],
    },
]
TOPIC_BY_KEY = {t["key"]: t for t in TOPICS}
TOPIC_BY_NAME = {t["name"].lower(): t for t in TOPICS}
TOPIC_NAMES = [t["name"] for t in TOPICS]

QUESTION_ID = re.compile(r"\b(?:P-)?[A-Z]{2,6}-\d{1,2}\b")


def _keyword_regex(word: str) -> re.Pattern:
    escaped = re.escape(word.lower())
    if re.search(r"[\u4e00-\u9fff]", word):
        return re.compile(escaped)
    if len(word) <= 4:
        return re.compile(rf"(?<![a-z0-9]){escaped}(?![a-z0-9])")
    return re.compile(rf"(?<![a-z0-9]){escaped}")


_KEYWORD_CACHE: Dict[str, List[Tuple[re.Pattern, int]]] = {}


def _topic_patterns(topic: Dict[str, Any]) -> List[Tuple[re.Pattern, int]]:
    cached = _KEYWORD_CACHE.get(topic["key"])
    if cached is None:
        cached = [(_keyword_regex(w), 2) for w in topic["strong"]] + [(_keyword_regex(w), 1) for w in topic["weak"]]
        _KEYWORD_CACHE[topic["key"]] = cached
    return cached


def topic_for_question_id(qid: str) -> Optional[str]:
    parts = [p for p in qid.upper().split("-") if p.isalpha() and p != "P"]
    for part in parts:
        for topic in TOPICS:
            if part in topic["prefixes"]:
                return topic["key"]
    return None


def topic_key_from_name(name: Any) -> Optional[str]:
    if not name:
        return None
    raw = str(name).strip()
    if raw in TOPIC_BY_KEY:
        return raw
    hit = TOPIC_BY_NAME.get(raw.lower())
    return hit["key"] if hit else None


def match_topics(title: str, body: str = "", category: Optional[str] = None) -> List[Tuple[str, int]]:
    """Keyword scores per topic, best first. Title hits count double."""
    title_l = (title or "").lower()
    body_l = (body or "").lower()
    scores: Dict[str, int] = {}
    for topic in TOPICS:
        score = 0
        for pattern, weight in _topic_patterns(topic):
            if pattern.search(title_l):
                score += weight * 2
            elif body_l and pattern.search(body_l):
                score += weight
        if category and category in topic["categories"]:
            score += 3
        if score:
            scores[topic["key"]] = score
    return sorted(scores.items(), key=lambda kv: (-kv[1], kv[0]))


def primary_and_related(matches: List[Tuple[str, int]], min_score: int = 2) -> Tuple[Optional[str], List[str]]:
    if not matches or matches[0][1] < min_score:
        return None, []
    top_key, top_score = matches[0]
    floor = max(min_score, top_score // 2)
    related = [key for key, score in matches[1:] if score >= floor][:2]
    return top_key, related


# --- Markdown parsing ------------------------------------------------------------
_LINK = re.compile(r"\[([^\]]*)\]\((https?://[^)\s]+)\)")
_BOLD_LABEL = re.compile(r"^\s*(?:<b>|\*\*)(.+?)(?:</b>|\*\*)\s*(.*)$")
_SECTION_RULES = [
    ("excluded", re.compile(r"访谈|附录|interview|appendix", re.I)),
    ("capabilities", re.compile(r"技术现状|现状|capabilit|current state", re.I)),
    ("priorities", re.compile(r"选题依据|优先级|priorit|rationale", re.I)),
    ("questions", re.compile(r"关键问题|问题库|open question", re.I)),
    ("constraints", re.compile(r"技术约束|约束|constraint", re.I)),
    ("previous_insights", re.compile(r"历史洞察|验证记录|previous insight|history", re.I)),
    ("rules", re.compile(r"洞见生成|生成与维护|规则|rule|guideline", re.I)),
]
_SECTION_BY_NUMBER = {
    "01": "capabilities", "02": "priorities", "03": "questions", "04": "constraints",
    "05": "previous_insights", "06": "rules", "07": "excluded",
}
_SKIP_RULE_GROUP = re.compile(r"维护|模板|template|maintenance", re.I)
_META_LABEL = re.compile(r"来源|source", re.I)


def clean_inline(text: str) -> Tuple[str, List[str]]:
    """Markdown/Notion inline markup to plain text. Returns (text, urls)."""
    urls = [u for _, u in _LINK.findall(text or "")]
    out = _LINK.sub(r"\1", text or "")
    out = re.sub(r"<[^>]+>", "", out)
    out = re.sub(r"\*\*(.+?)\*\*", r"\1", out)
    for src, dst in (("\\$", "$"), ("\\_", "_"), ("\\*", "*"), ("\\|", "|"), ("\\#", "#"), ("\u3000", " ")):
        out = out.replace(src, dst)
    out = re.sub(r"\s+", " ", out).strip()
    return out, urls


def _split_row(line: str) -> List[str]:
    body = line.strip()
    if body.startswith("|"):
        body = body[1:]
    if body.endswith("|") and not body.endswith("\\|"):
        body = body[:-1]
    cells = re.split(r"(?<!\\)\|", body)
    return [c.strip() for c in cells]


def _is_separator(cells: List[str]) -> bool:
    return bool(cells) and all(re.fullmatch(r":?-{2,}:?", c.replace(" ", "")) for c in cells if c)


def iter_blocks(lines: List[str]):
    """Yield (kind, payload) blocks: heading, table, bullet, numbered, para."""
    i = 0
    while i < len(lines):
        line = lines[i]
        stripped = line.strip()
        if not stripped or re.fullmatch(r"<[a-z-]+[^>]*/>", stripped):
            i += 1
            continue
        heading = re.match(r"^(#{1,6})\s+(.*)$", stripped)
        if heading:
            yield "heading", (len(heading.group(1)), heading.group(2).strip())
            i += 1
            continue
        if stripped.startswith("|"):
            rows = []
            while i < len(lines) and lines[i].strip().startswith("|"):
                cells = _split_row(lines[i])
                if not _is_separator(cells):
                    rows.append(cells)
                i += 1
            if rows:
                yield "table", rows
            continue
        bullet = re.match(r"^[-*+]\s+(.*)$", stripped)
        if bullet:
            yield "bullet", bullet.group(1)
            i += 1
            continue
        numbered = re.match(r"^\d+[.)]\s+(.*)$", stripped)
        if numbered:
            yield "numbered", numbered.group(1)
            i += 1
            continue
        yield "para", stripped
        i += 1


def _split_sections(markdown: str) -> List[Tuple[str, str, List[str]]]:
    """[(kind, heading, lines)] split at level-2 headings. The preamble is 'overview'."""
    sections: List[Tuple[str, str, List[str]]] = []
    kind, heading, buf = "overview", "", []
    for line in markdown.splitlines():
        match = re.match(r"^##\s+(.*)$", line.strip())
        if match and not line.strip().startswith("###"):
            sections.append((kind, heading, buf))
            heading = match.group(1).strip()
            kind = classify_section(heading)
            buf = []
        else:
            buf.append(line)
    sections.append((kind, heading, buf))
    return sections


def classify_section(heading: str) -> str:
    for kind, pattern in _SECTION_RULES:
        if pattern.search(heading):
            return kind
    number = re.match(r"^\s*(\d{2})\b", heading)
    if number and number.group(1) in _SECTION_BY_NUMBER:
        return _SECTION_BY_NUMBER[number.group(1)]
    return "other"


def _ids_in(text: str) -> List[str]:
    seen: List[str] = []
    for qid in QUESTION_ID.findall(text or ""):
        if topic_for_question_id(qid) and qid not in seen:
            seen.append(qid)
    return seen


def _topics_for(text: str, ids: List[str], fallback: List[str]) -> List[str]:
    """Question ids win; then the subsection's topics; then a strict keyword match."""
    keys: List[str] = []
    for qid in ids:
        key = topic_for_question_id(qid)
        if key and key not in keys:
            keys.append(key)
    if keys:
        return keys
    matches = match_topics(text)
    if fallback:
        keys = list(fallback)
        if matches and matches[0][1] >= 6 and matches[0][0] not in keys:
            keys.append(matches[0][0])
        return keys
    primary, related = primary_and_related(matches, min_score=2)
    if not primary:
        return []
    scores = dict(matches)
    return [primary] + [k for k in related if scores[k] >= max(4, scores[primary] * 0.6)]


_STATUS_RULES = [
    ("community_report", re.compile(r"issue|社区反馈|用户反馈|报告指出|PR\s*!?\d|评审中|#\d{3,}", re.I)),
    ("public_disclosure", re.compile(r"介绍|转载|文章|报告值|披露|演示|blog|announc|disclos|article", re.I)),
    ("open_source", re.compile(r"源码|源代码|仓库|SDK|README|模块说明|内核|API|pyproject|source code|repo", re.I)),
    ("release_notes", re.compile(r"版本|release|v\d+\.\d+", re.I)),
    ("product", re.compile(r"产品|真机|量产|deployed|shipping", re.I)),
]
_UNVERIFIED = re.compile(r"未复现|未独立复现|待确认|未核验|未做真机|not reproduced|unverified|to be confirmed", re.I)


def evidence_status(text: str) -> str:
    label = "analysis"
    for name, pattern in _STATUS_RULES:
        if pattern.search(text or ""):
            label = name
            break
    if _UNVERIFIED.search(text or ""):
        label += ",unverified"
    return label


def _row_text(headers: List[str], cells: List[str]) -> Tuple[str, str, List[str]]:
    """(subject, detail, urls) for a table row, keeping column meaning in the detail."""
    urls: List[str] = []
    clean_cells = []
    for cell in cells:
        text, found = clean_inline(cell)
        clean_cells.append(text)
        urls.extend(found)
    clean_headers = [clean_inline(h)[0] for h in headers]
    subject = clean_cells[0] if clean_cells else ""
    parts = []
    for idx, value in enumerate(clean_cells[1:], 1):
        if not value:
            continue
        head = clean_headers[idx] if idx < len(clean_headers) else ""
        parts.append(f"{head}：{value}" if head else value)
    return subject, "；".join(parts), urls


def parse_context(markdown: str) -> Dict[str, Any]:
    """Structured context from the Technical Context page (or a file with the same layout)."""
    ctx: Dict[str, Any] = {
        "schema": PARSER_VERSION,
        "version_line": "",
        "topic": {"principles": [], "directions": []},
        "existing_capabilities": [],
        "open_questions": [],
        "technical_constraints": [],
        "evidence_sources": [],
        "previous_insights": [],
        "insight_generation_rules": [],
        "insight_examples": [],
        "topic_priorities": [],
        "notes": [],
        "sections": [],
        "excluded_sections": [],
        "warnings": [],
    }
    if "<unknown" in (markdown or ""):
        ctx["warnings"].append("unknown_blocks_in_markdown")
    sources: List[str] = []

    for kind, heading, lines in _split_sections(markdown or ""):
        ctx["sections"].append({"kind": kind, "heading": clean_inline(heading)[0]})
        if kind == "excluded":
            ctx["excluded_sections"].append(clean_inline(heading)[0])
            continue
        handler = {
            "overview": _parse_overview,
            "capabilities": _parse_capabilities,
            "priorities": _parse_priorities,
            "questions": _parse_questions,
            "constraints": _parse_constraints,
            "previous_insights": _parse_previous,
            "rules": _parse_rules,
        }.get(kind)
        if handler:
            handler(lines, ctx, sources)

    seen = set()
    ctx["evidence_sources"] = [u for u in sources if not (u in seen or seen.add(u))]
    for idx, cap in enumerate(ctx["existing_capabilities"], 1):
        cap["id"] = f"cap-{idx}"
    return ctx


def _parse_overview(lines, ctx, sources):
    for kind, payload in iter_blocks(lines):
        if kind == "para":
            label_match = _BOLD_LABEL.match(payload)
            text, urls = clean_inline(payload)
            if re.match(r"^V\d", text):
                ctx["version_line"] = text[:80]
                continue
            if label_match and _META_LABEL.search(clean_inline(label_match.group(1))[0]):
                ctx["notes"].append({"section": "overview", "text": text})
                continue
            if label_match:
                label = clean_inline(label_match.group(1))[0]
                body = clean_inline(label_match.group(2))[0]
                ctx["topic"]["principles"].append(f"{label}：{body}" if body else label)
            elif text:
                ctx["topic"]["principles"].append(text)
            sources.extend(urls)
        elif kind == "table":
            headers, rows = payload[0], payload[1:]
            for cells in rows:
                subject, detail, urls = _row_text(headers, cells)
                sources.extend(urls)
                ctx["topic"]["directions"].append({
                    "direction": subject,
                    "detail": detail,
                    "topic_keys": _topics_for(subject, [], []),
                    "evidence_sources": urls,
                })


def _parse_capabilities(lines, ctx, sources):
    subsection = ""
    default_topics: List[str] = []
    for kind, payload in iter_blocks(lines):
        if kind == "heading":
            subsection = clean_inline(payload[1])[0]
            ids = _ids_in(subsection)
            default_topics = _topics_for(subsection, ids, [])
            continue
        if kind == "table":
            headers, rows = payload[0], payload[1:]
            header_urls = [u for h in headers for u in clean_inline(h)[1]]
            for cells in rows:
                subject, detail, urls = _row_text(headers, cells)
                if not subject and not detail:
                    continue
                urls = header_urls + urls
                ids = _ids_in(subject) or _ids_in(subsection)
                text = f"{subject} {detail}"
                ctx["existing_capabilities"].append({
                    "section": subsection,
                    "subject": subject,
                    "detail": detail,
                    "question_ids": ids,
                    "topic_keys": _topics_for(text, ids, default_topics),
                    "evidence_sources": urls,
                    "evidence_status": evidence_status(text + " " + " ".join(urls)),
                })
                sources.extend(urls)
            continue
        if kind in ("para", "bullet", "numbered"):
            label_match = _BOLD_LABEL.match(payload)
            if label_match:
                subject = clean_inline(label_match.group(1))[0]
                detail, urls = clean_inline(label_match.group(2))
            else:
                subject = ""
                detail, urls = clean_inline(payload)
            if not detail and not subject:
                continue
            if not subsection:
                # Section-wide guidance (e.g. how to read the evidence) goes with the rules.
                ctx["insight_generation_rules"].append(
                    {"group": "evidence", "text": f"{subject}：{detail}" if subject else detail}
                )
                sources.extend(urls)
                continue
            text = f"{subject} {detail}"
            ids = _ids_in(text) or _ids_in(subsection)
            ctx["existing_capabilities"].append({
                "section": subsection,
                "subject": subject or subsection,
                "detail": detail,
                "question_ids": ids,
                "topic_keys": _topics_for(text, ids, default_topics),
                "evidence_sources": urls,
                "evidence_status": evidence_status(text + " " + " ".join(urls)),
            })
            sources.extend(urls)


def _parse_priorities(lines, ctx, sources):
    for kind, payload in iter_blocks(lines):
        if kind == "table":
            headers, rows = payload[0], payload[1:]
            for cells in rows:
                subject, detail, urls = _row_text(headers, cells)
                ctx["topic_priorities"].append({
                    "direction": subject,
                    "detail": detail,
                    "topic_keys": _topics_for(subject, [], []),
                })
        elif kind in ("para", "bullet", "numbered"):
            ctx["notes"].append({"section": "priorities", "text": clean_inline(payload)[0]})


def _parse_questions(lines, ctx, sources):
    for kind, payload in iter_blocks(lines):
        if kind == "table":
            headers, rows = payload[0], payload[1:]
            clean_headers = [clean_inline(h)[0] for h in headers]
            for cells in rows:
                first = clean_inline(cells[0])[0] if cells else ""
                ids = _ids_in(first)
                if not ids:
                    continue
                values = [clean_inline(c)[0] for c in cells]
                urls = [u for c in cells for u in clean_inline(c)[1]]
                sources.extend(urls)
                entry = {
                    "id": ids[0],
                    "question": values[1] if len(values) > 1 else "",
                    "compare": values[2] if len(values) > 2 else "",
                    "metrics": values[3] if len(values) > 3 else "",
                    "labels": clean_headers[:4],
                    "topic_keys": _topics_for(" ".join(values), ids, []),
                }
                ctx["open_questions"].append(entry)
        elif kind in ("para", "bullet", "numbered"):
            ctx["notes"].append({"section": "questions", "text": clean_inline(payload)[0]})


def _parse_constraints(lines, ctx, sources):
    for kind, payload in iter_blocks(lines):
        if kind in ("bullet", "numbered", "para"):
            label_match = _BOLD_LABEL.match(payload)
            if label_match:
                label = clean_inline(label_match.group(1))[0]
                body, urls = clean_inline(label_match.group(2))
                text = f"{label}：{body}" if body else label
            else:
                text, urls = clean_inline(payload)
            if text:
                ctx["technical_constraints"].append(text)
                sources.extend(urls)
        elif kind == "table":
            headers, rows = payload[0], payload[1:]
            for cells in rows:
                subject, detail, urls = _row_text(headers, cells)
                ctx["technical_constraints"].append(f"{subject}：{detail}" if detail else subject)


def _parse_previous(lines, ctx, sources):
    for kind, payload in iter_blocks(lines):
        if kind != "table":
            continue
        headers, rows = payload[0], payload[1:]
        for cells in rows:
            values = [clean_inline(c)[0] for c in cells]
            urls = [u for c in cells for u in clean_inline(c)[1]]
            ids = _ids_in(" ".join(values[:2]))
            ctx["previous_insights"].append({
                "source": values[0] if values else "",
                "question_ids": ids,
                "observation": values[2] if len(values) > 2 else "",
                "status": values[3] if len(values) > 3 else "",
                "topic_keys": _topics_for(" ".join(values), ids, []),
                "evidence_sources": urls,
            })


def _parse_rules(lines, ctx, sources):
    group = ""
    for kind, payload in iter_blocks(lines):
        if kind == "heading":
            group = clean_inline(payload[1])[0]
            continue
        if kind == "table":
            headers, rows = payload[0], payload[1:]
            head_text = " ".join(clean_inline(h)[0] for h in headers)
            if re.search(r"洞见|insight", head_text, re.I):
                for cells in rows:
                    values = [clean_inline(c)[0] for c in cells]
                    if len(values) < 2 or not values[1]:
                        continue
                    ids = _ids_in(values[0])
                    ctx["insight_examples"].append({
                        "news": values[0],
                        "insight": values[1],
                        "question_ids": ids,
                        "topic_keys": _topics_for(values[0], ids, []),
                    })
            continue
        label_match = _BOLD_LABEL.match(payload) if kind == "para" else None
        if label_match:
            group = clean_inline(label_match.group(1))[0]
            body = clean_inline(label_match.group(2))[0]
            if body and not _SKIP_RULE_GROUP.search(group):
                ctx["insight_generation_rules"].append({"group": group, "text": body})
            continue
        if _SKIP_RULE_GROUP.search(group):
            continue
        text = clean_inline(payload)[0]
        if text:
            ctx["insight_generation_rules"].append({"group": group, "text": text})


def context_stats(ctx: Optional[Dict[str, Any]]) -> Dict[str, int]:
    if not ctx:
        return {}
    return {
        "capabilities": len(ctx.get("existing_capabilities") or []),
        "questions": len(ctx.get("open_questions") or []),
        "constraints": len(ctx.get("technical_constraints") or []),
        "previous_insights": len(ctx.get("previous_insights") or []),
        "rules": len(ctx.get("insight_generation_rules") or []),
        "examples": len(ctx.get("insight_examples") or []),
        "sources": len(ctx.get("evidence_sources") or []),
    }


def is_usable(ctx: Optional[Dict[str, Any]]) -> bool:
    return bool(ctx) and bool(ctx.get("existing_capabilities") or ctx.get("open_questions"))


# --- Public filtering ------------------------------------------------------------
GENERIC_INTERNAL_MARKERS = [
    "会议纪要", "会议记录", "会议反馈", "会议交办", "会议明确", "访谈", "内部研发", "内部规划", "内部版本",
    "内部测试", "未公开", "未发布计划", "机密", "internal only", "confidential", "meeting notes",
    "notion.so", "notion.site", "app.notion.com",
]


def load_denylist() -> List[str]:
    terms = [t.strip() for t in (config.PRIVACY_DENYLIST or "").split(",") if t.strip()]
    path = Path(config.PRIVACY_DENYLIST_FILE)
    if not path.is_absolute():
        path = REPO_ROOT / path
    if path.exists():
        for line in path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line and not line.startswith("#"):
                terms.append(line)
    return terms


def _has_marker(text: str, terms: List[str]) -> bool:
    low = (text or "").lower()
    return any(t.lower() in low for t in terms if t)


def public_view(ctx: Dict[str, Any], extra_terms: Optional[List[str]] = None) -> Dict[str, Any]:
    """Copy of ctx with internal-only parts removed. Applied to every public source."""
    terms = GENERIC_INTERNAL_MARKERS + list(extra_terms or []) + load_denylist()
    out = copy.deepcopy(ctx)
    out["topic_priorities"] = []
    out["previous_insights"] = []
    out["notes"] = []
    out["excluded_sections"] = []

    def keep(entry: Any) -> bool:
        return not _has_marker(json.dumps(entry, ensure_ascii=False), terms)

    out["topic"]["principles"] = [p for p in out["topic"]["principles"] if keep(p)]
    out["topic"]["directions"] = [d for d in out["topic"]["directions"] if keep(d)]
    for key in ("existing_capabilities", "open_questions", "technical_constraints",
                "insight_generation_rules", "insight_examples"):
        out[key] = [entry for entry in out.get(key) or [] if keep(entry)]
    out["evidence_sources"] = [u for u in out.get("evidence_sources") or [] if keep(u)]
    out["public_filtered"] = True
    return out


# --- Run mode --------------------------------------------------------------------
class ModeError(RuntimeError):
    """Internal mode was requested without the required approvals."""


@dataclass
class RunMode:
    name: str = "public"
    llm_base_url: str = ""
    llm_api_key: str = ""
    llm_model: str = ""
    output_dir: str = ""
    recipients_override: Optional[List[str]] = None
    report_base_url: str = ""

    @property
    def internal(self) -> bool:
        return self.name == "internal"

    @property
    def enabled(self) -> bool:
        return self.name in ("public", "internal")


def resolve_run_mode(raw: Optional[str] = None, env: Optional[Dict[str, str]] = None) -> RunMode:
    env = os.environ if env is None else env
    name = (raw or config.CONTEXT_MODE or "public").strip().lower()
    if name in ("", "default"):
        name = "public"
    if name not in ("public", "internal", "off"):
        raise ModeError(f"CONTEXT_MODE must be public, internal or off (got {name!r})")
    if name != "internal":
        return RunMode(name=name, output_dir=config.OUTPUT_DIR)

    missing = []
    if str(env.get("GITHUB_ACTIONS", "")).lower() == "true":
        raise ModeError("internal context mode is not allowed in GitHub Actions")
    if not config.INTERNAL_CONTEXT_APPROVED:
        missing.append("INTERNAL_CONTEXT_APPROVED=true")
    for key, value in (
        ("INTERNAL_LLM_BASE_URL", config.INTERNAL_LLM_BASE_URL),
        ("INTERNAL_LLM_API_KEY", config.INTERNAL_LLM_API_KEY),
        ("INTERNAL_LLM_MODEL", config.INTERNAL_LLM_MODEL),
        ("NOTION_PAGE_ID", config.NOTION_PAGE_ID),
        ("NOTION_TOKEN", config.NOTION_TOKEN),
    ):
        if not value:
            missing.append(key)
    out_dir = Path(config.INTERNAL_OUTPUT_DIR).resolve()
    if out_dir == Path(config.OUTPUT_DIR).resolve():
        missing.append("INTERNAL_OUTPUT_DIR different from OUTPUT_DIR")
    if missing:
        raise ModeError("internal context mode needs: " + ", ".join(missing))
    return RunMode(
        name="internal",
        llm_base_url=config.INTERNAL_LLM_BASE_URL,
        llm_api_key=config.INTERNAL_LLM_API_KEY,
        llm_model=config.INTERNAL_LLM_MODEL,
        output_dir=config.INTERNAL_OUTPUT_DIR,
        recipients_override=list(config.INTERNAL_NOTIFICATION_TO),
        report_base_url=config.INTERNAL_REPORT_BASE_URL,
    )


# --- Sources and cache -----------------------------------------------------------
@dataclass
class ContextSource:
    kind: str  # notion | file
    ident: str
    mode: str

    @property
    def label(self) -> str:
        if self.kind == "notion":
            return f"notion:…{self.ident.replace('-', '')[-4:]}"
        return f"file:{self.ident}"

    @property
    def cache_key(self) -> str:
        digest = hashlib.sha256(f"{self.kind}:{self.ident}".encode()).hexdigest()[:12]
        return f"{self.mode}-{self.kind}-{digest}"


def _same_page(a: str, b: str) -> bool:
    try:
        return normalize_page_id(a) == normalize_page_id(b)
    except ValueError:
        return False


def resolve_source(mode: RunMode) -> Tuple[Optional[ContextSource], str]:
    if not mode.enabled:
        return None, "insights disabled (CONTEXT_MODE=off)"
    if mode.internal:
        return ContextSource("notion", config.NOTION_PAGE_ID, "internal"), ""
    if config.NOTION_PUBLIC_PAGE_ID:
        if config.NOTION_PAGE_ID and _same_page(config.NOTION_PUBLIC_PAGE_ID, config.NOTION_PAGE_ID):
            return None, "NOTION_PUBLIC_PAGE_ID points at the internal page; refusing to use it publicly"
        if not config.NOTION_TOKEN:
            return None, "NOTION_PUBLIC_PAGE_ID is set but NOTION_TOKEN is missing"
        return ContextSource("notion", config.NOTION_PUBLIC_PAGE_ID, "public"), ""
    path = Path(config.PUBLIC_CONTEXT_FILE)
    if not path.is_absolute():
        path = REPO_ROOT / path
    if path.exists():
        return ContextSource("file", str(path.relative_to(REPO_ROOT)) if path.is_relative_to(REPO_ROOT) else str(path), "public"), ""
    return None, "no reviewed public context (set NOTION_PUBLIC_PAGE_ID or PUBLIC_CONTEXT_FILE)"


def split_front_matter(text: str) -> Tuple[Dict[str, str], str]:
    match = re.match(r"^---\s*\n(.*?)\n---\s*\n", text or "", re.S)
    if not match:
        return {}, text or ""
    meta = {}
    for line in match.group(1).splitlines():
        if ":" in line:
            key, value = line.split(":", 1)
            meta[key.strip().lower()] = value.strip()
    return meta, text[match.end():]


@dataclass
class ContextLoad:
    context: Optional[Dict[str, Any]]
    status: str
    mode: str
    source_label: str = ""
    content_hash: str = ""
    synced_at: str = ""
    reason: str = ""
    stats: Dict[str, int] = field(default_factory=dict)

    @property
    def available(self) -> bool:
        return self.context is not None


class ContextCache:
    def __init__(self, root: Optional[str] = None):
        base = Path(root or config.TECH_CONTEXT_CACHE_DIR)
        self.root = base if base.is_absolute() else REPO_ROOT / base

    def _dir(self, key: str) -> Path:
        return self.root / key

    def read(self, key: str) -> Tuple[Optional[Dict[str, Any]], Optional[Dict[str, Any]]]:
        folder = self._dir(key)
        try:
            meta = json.loads((folder / "meta.json").read_text(encoding="utf-8"))
            ctx = json.loads((folder / "context.json").read_text(encoding="utf-8"))
        except (FileNotFoundError, ValueError):
            return None, None
        if meta.get("parser_version") != PARSER_VERSION or not is_usable(ctx):
            return meta, None
        return meta, ctx

    def write(self, key: str, raw: str, ctx: Dict[str, Any], meta: Dict[str, Any]) -> None:
        folder = self._dir(key)
        folder.mkdir(parents=True, exist_ok=True)
        try:
            os.chmod(self.root, 0o700)
            os.chmod(folder, 0o700)
        except OSError:
            pass
        self._write_private(folder / "raw.md", raw)
        self._write_private(folder / "context.json", json.dumps(ctx, ensure_ascii=False, indent=1))
        self._write_private(folder / "meta.json", json.dumps(meta, ensure_ascii=False, indent=1))

    def touch(self, key: str, **updates) -> None:
        folder = self._dir(key)
        path = folder / "meta.json"
        try:
            meta = json.loads(path.read_text(encoding="utf-8"))
        except (FileNotFoundError, ValueError):
            return
        meta.update(updates)
        try:
            self._write_private(path, json.dumps(meta, ensure_ascii=False, indent=1))
        except OSError as err:
            print(f"⚠️ Could not update context cache metadata: {type(err).__name__}")

    def _write_private(self, path: Path, text: str) -> None:
        # Unique temp name so concurrent runs never rename each other's file.
        fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=path.name + ".", suffix=".tmp")
        try:
            os.fchmod(fd, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                handle.write(text)
            os.replace(tmp, path)
        except BaseException:
            Path(tmp).unlink(missing_ok=True)
            raise


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def content_hash(text: str) -> str:
    return hashlib.sha256((text or "").encode("utf-8")).hexdigest()


def _cache_age_days(stamp: str) -> Optional[float]:
    try:
        then = datetime.strptime(stamp, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    except (TypeError, ValueError):
        return None
    return (datetime.now(timezone.utc) - then).total_seconds() / 86400


def load_context(
    mode: RunMode,
    *,
    source: Optional[ContextSource] = None,
    cache: Optional[ContextCache] = None,
    client_factory: Optional[Callable[[], NotionMarkdownClient]] = None,
    allow_draft: bool = False,
    quiet: bool = False,
) -> ContextLoad:
    """Read the context once for this run, falling back to the last valid cache."""

    def log(msg: str):
        if not quiet:
            print(msg)

    if source is None:
        source, reason = resolve_source(mode)
        if source is None:
            log(f"🧭 Technical insights off: {reason}")
            return ContextLoad(None, "disabled", mode.name, reason=reason)
    cache = cache or ContextCache()
    key = source.cache_key
    cached_meta, cached_ctx = cache.read(key)

    def finish(ctx: Dict[str, Any], status: str, digest: str, synced: str, reason: str = "") -> ContextLoad:
        view = public_view(ctx) if mode.name == "public" else ctx
        stats = context_stats(view)
        log(
            f"🧭 Tech context [{mode.name}] {source.label}: {status} "
            f"(hash {digest[:8]}, {stats.get('capabilities', 0)} capabilities, "
            f"{stats.get('questions', 0)} questions, synced {synced})"
            + (f" — {reason}" if reason else "")
        )
        if not is_usable(view):
            log("⚠️ Technical context has no usable entries after filtering; insights skipped.")
            return ContextLoad(None, "unusable", mode.name, source.label, digest, synced, reason or "empty after filtering")
        return ContextLoad(view, status, mode.name, source.label, digest, synced, reason, stats)

    def fallback(reason: str) -> ContextLoad:
        cache.touch(key, last_attempt=_now(), last_error=reason)
        if cached_ctx is not None:
            synced = (cached_meta or {}).get("last_success_sync", "")
            age = _cache_age_days(synced)
            if age is not None and age > config.TECH_CONTEXT_CACHE_WARN_DAYS:
                log(f"⚠️ Cached technical context is {age:.0f} days old.")
            return finish(cached_ctx, "cache_fallback", (cached_meta or {}).get("content_hash", ""), synced, reason)
        log(f"⚠️ Technical context unavailable ({reason}) and no cache; insights skipped.")
        return ContextLoad(None, "unavailable", mode.name, source.label, reason=reason)

    complete = True
    try:
        if source.kind == "notion":
            factory = client_factory or (lambda: NotionMarkdownClient(
                config.NOTION_TOKEN,
                version=config.NOTION_VERSION,
                timeout=config.NOTION_TIMEOUT,
                max_retries=config.NOTION_MAX_RETRIES,
            ))
            page = factory().retrieve_page_markdown(source.ident)
            raw = page.markdown
            complete = page.complete
            if not complete:
                log(
                    f"⚠️ Notion page incomplete: truncated={page.truncated}, "
                    f"unknown_block_ids={len(page.unknown_block_ids)}"
                )
        else:
            path = Path(source.ident)
            path = path if path.is_absolute() else REPO_ROOT / path
            meta, raw = split_front_matter(path.read_text(encoding="utf-8"))
            status = (meta.get("review_status") or "").lower()
            if status != "approved" and not allow_draft:
                log(f"🧭 Technical insights off: {source.label} has review_status={status or 'missing'}, needs approved")
                return ContextLoad(None, "disabled", mode.name, source.label, reason="public context not approved")
    except NotionError as err:
        return fallback(f"notion {err.status or ''} {err.code}".strip())
    except (OSError, ValueError) as err:
        return fallback(type(err).__name__)

    digest = content_hash(raw)
    if not complete:
        if cached_ctx is not None:
            return fallback("incomplete page; kept previous cache")
        if not config.NOTION_ALLOW_PARTIAL:
            return fallback("incomplete page and NOTION_ALLOW_PARTIAL is off")
        ctx = parse_context(raw)
        ctx["warnings"].append("partial_page")
        return finish(ctx, "partial", digest, _now(), "partial page, not cached")

    synced = _now()
    if cached_ctx is not None and (cached_meta or {}).get("content_hash") == digest:
        cache.touch(key, last_success_sync=synced, last_attempt=synced, last_error="")
        return finish(cached_ctx, "unchanged", digest, synced)

    ctx = parse_context(raw)
    if not is_usable(ctx):
        return fallback("parsed context is empty; kept previous cache")
    meta = {
        "source_kind": source.kind,
        "source_label": source.label,
        "mode": mode.name,
        "content_hash": digest,
        "parser_version": PARSER_VERSION,
        "last_success_sync": synced,
        "last_attempt": synced,
        "last_error": "",
        "chars": len(raw),
    }
    cache.write(key, raw, ctx, meta)
    return finish(ctx, "fresh", digest, synced)


def context_question_ids(ctx: Optional[Dict[str, Any]]) -> List[str]:
    if not ctx:
        return []
    return [q["id"] for q in ctx.get("open_questions") or [] if q.get("id")]
