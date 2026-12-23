"""
AI Analysis Module
Uses OpenRouter (OpenAI-compatible API) to analyze, classify, and summarize news.
"""
import os
import json
import re
from typing import Dict, Any, List, Optional
from openai import OpenAI
from config import (
    OPENROUTER_BASE_URL,
    OPENROUTER_API_KEY,
    OPENROUTER_MODEL,
    CLAUDE_MAX_TOKENS,
    DEFAULT_THEME,
    FIXED_THEME,
    FOCUS_TOPICS,
    I18N,
    LAB_SECTION,
)
import insights
import tech_context as tc
from arxiv_fetcher import fetch_abstracts

ARXIV_ID = re.compile(r"arxiv\.org/(?:abs|pdf)/(\d{4}\.\d{4,5})", re.I)


class ContentProcessor:
    """Orchestrates AI-driven news analysis and summarization"""
    
    def __init__(self, key: str = None, endpoint: str = None, tech_context=None, mode=None):
        """
        Initialize the processor with API credentials
        Args:
            key: OpenRouter API key. Defaults to config.
            endpoint: API base URL. Defaults to config.
            tech_context: ContextLoad (or parsed context dict) shared by the whole run.
                None keeps the original summary-only prompt.
            mode: tech_context.RunMode. Internal mode uses the internal model.
        """
        self.mode = mode
        internal = bool(mode and mode.internal)
        self.internal = internal
        self.api_key = key or (mode.llm_api_key if internal else OPENROUTER_API_KEY)
        self.api_url = endpoint or (mode.llm_base_url if internal else OPENROUTER_BASE_URL)
        self.engine = mode.llm_model if internal else OPENROUTER_MODEL
        self.token_limit = CLAUDE_MAX_TOKENS
        if isinstance(tech_context, tc.ContextLoad):
            tech_context = tech_context.context
        self.context = tech_context

        if not self.api_key:
            raise EnvironmentError(
                "Missing INTERNAL_LLM_API_KEY" if internal else "Missing OPENROUTER_API_KEY in environment"
            )
            
        try:
            self.api_client = OpenAI(base_url=self.api_url, api_key=self.api_key)
            print(f"✅ AI Engine ready: {self.engine}")
        except Exception as err:
            raise RuntimeError(f"AI Client initialization failed: {err}")

    def rank_week(self, items: List[Dict[str, Any]], date_tag: str, language: str = "zh") -> Dict[str, Any]:
        """Order every daily item by importance. None are dropped."""
        ui = I18N.get(language, I18N["zh"])
        if not items:
            return self._generate_empty_state(
                date_tag,
                ui.get("weekly_empty", "No daily items this week."),
                language,
            )

        catalog = []
        for item in items:
            catalog.append(
                f"{item['id']}. category: {item.get('category', '')}\n"
                f"   title: {item.get('title', '')}\n"
                f"   summary: {item.get('summary', '')}\n"
                f"   url: {item.get('url', '')}\n"
                f"   dailies: {', '.join(item.get('dates') or [])}"
            )
        lang_label = "中文" if language == "zh" else "English"
        ids = ", ".join(item["id"] for item in items)
        instruction = f"""Rank every item below by importance for a weekly brief.
Target Language: {lang_label}. Write highlights and keywords in {lang_label}.

Include every id exactly once. Do not drop, merge, or invent items.
Most important first.

[Items]
{chr(10).join(catalog)}

[Output]
Strict JSON only:
{{
  "summary": ["Up to 5 highlights, each under 40 words, from the most important items"],
  "keywords": ["KW1", "KW2"],
  "order": ["most-important-id", "next-id"]
}}
The order array must contain each of these ids once: {ids}
"""
        print(f"🤖 Ranking {len(items)} daily items ({language})...")
        order: List[str] = []
        summary: List[str] = []
        keywords: List[str] = []
        try:
            chat_response = self.api_client.chat.completions.create(
                model=self.engine,
                max_tokens=self.token_limit,
                temperature=0.2,
                messages=[{"role": "user", "content": instruction}],
            )
            parsed = self._load_json(chat_response.choices[0].message.content)
            order = [str(item_id) for item_id in parsed.get("order") or []]
            summary = [str(line) for line in parsed.get("summary") or [] if str(line).strip()]
            keywords = [str(word) for word in parsed.get("keywords") or [] if str(word).strip()]
        except Exception as err:
            print(f"⚠️ Ranking failed, keeping daily order: {err}")

        rank_of = {}
        for index, item_id in enumerate(order):
            rank_of.setdefault(item_id, index)

        def importance(item: Dict[str, Any]):
            return (rank_of.get(item["id"], len(items) + 1), int(item["id"]))

        grouped: Dict[str, List[Dict[str, Any]]] = {}
        category_order: List[str] = []
        for item in items:
            category = item.get("category") or "News"
            if category not in grouped:
                grouped[category] = []
                category_order.append(category)
            grouped[category].append(item)

        categories = []
        kept = 0
        for category in category_order:
            ordered_items = sorted(grouped[category], key=importance)
            cards = []
            for item in ordered_items:
                tags = list(item.get("dates") or []) + list(item.get("tags") or [])
                card = {
                    "title": item.get("title", ""),
                    "summary": item.get("summary", ""),
                    "url": item.get("url", ""),
                    "tags": tags[:4],
                }
                for key in ("technical_insight", "primary_topic", "insight_status"):
                    if item.get(key):
                        card[key] = item[key]
                cards.append(card)
            kept += len(cards)
            categories.append({
                "key": category,
                "name": category,
                "icon": "",
                "items": cards,
            })

        if not summary:
            top = sorted(items, key=importance)
            summary = [item["summary"] for item in top[:5] if item.get("summary")]

        print(f"✅ Weekly keeps all {kept} items in {len(categories)} sections")
        report = {
            "status": "success",
            "date": date_tag,
            "lang": language,
            "theme": FIXED_THEME or DEFAULT_THEME,
            "summary": summary[:5],
            "keywords": keywords[:8],
            "categories": categories,
        }
        self.fill_missing_insights(report, language)
        return report

    def _chat(self, prompt: str, temperature: float, guard: bool) -> str:
        messages = [{"role": "user", "content": prompt}]
        if guard:
            messages.insert(0, {"role": "system", "content": insights.SYSTEM_GUARD})
        chat_response = self.api_client.chat.completions.create(
            model=self.engine,
            max_tokens=self.token_limit,
            temperature=temperature,
            messages=messages,
        )
        return chat_response.choices[0].message.content or ""

    def generate_insights(
        self,
        items: List[Dict[str, Any]],
        language: str,
        context: Optional[Dict[str, Any]] = "default",
    ) -> List[Dict[str, Any]]:
        """
        One batched request for items that already have a summary.
        items need title, summary, url; abstract is used when present.
        context=None asks for insights without any technical context (for comparison).
        """
        ctx = self.context if context == "default" else context
        batch = []
        for index, item in enumerate(items, 1):
            entry = dict(item)
            entry["id"] = str(index)
            batch.append(entry)
        prompt = insights.batch_prompt(batch, language, ctx, public=not self.internal, internal=self.internal)
        parsed = self._load_json(self._chat(prompt, temperature=0.3, guard=True))
        by_id = {str(e.get("id")): e for e in parsed.get("items") or [] if isinstance(e, dict)}
        known = tc.context_question_ids(ctx)
        results = []
        for entry in batch:
            hint, _ = insights.item_topics(entry.get("title", ""), entry.get("abstract") or entry.get("summary", ""))
            card, reason = insights.finalize_item(
                {k: v for k, v in entry.items() if k not in ("id", "abstract", "category_key")},
                by_id.get(entry["id"]) or {},
                language,
                known,
                hint,
            )
            card["drop_reason"] = reason
            results.append(card)
        return results

    def fill_missing_insights(self, report: Dict[str, Any], language: str, limit: int = 30) -> None:
        """Weekly: generate insights only for items whose dailies never had one."""
        if self.context is None:
            return
        pending = []
        for cat in report.get("categories") or []:
            for item in cat.get("items") or []:
                reused = item.get("technical_insight")
                if reused and insights.reject_reason(reused, item.get("summary", ""), language):
                    item["technical_insight"] = None
                    item["insight_status"] = "null"
                if not item.get("technical_insight") and item.get("insight_status") != "null":
                    pending.append(item)
        if not pending:
            return
        pending = pending[:limit]
        ids = []
        for item in pending:
            match = ARXIV_ID.search(item.get("url") or "")
            if match:
                ids.append(match.group(1))
        abstracts = fetch_abstracts(ids)
        batch = []
        for item in pending:
            match = ARXIV_ID.search(item.get("url") or "")
            batch.append({
                "title": item.get("title", ""),
                "summary": item.get("summary", ""),
                "url": item.get("url", ""),
                "abstract": abstracts.get(match.group(1), "") if match else "",
            })
        print(f"🤖 Generating insights for {len(batch)} weekly items without one ({language})...")
        try:
            results = self.generate_insights(batch, language)
        except Exception as err:
            print(f"⚠️ Weekly insight pass failed, keeping items without insights: {err}")
            return
        made = 0
        for item, card in zip(pending, results):
            for key in insights.INSIGHT_FIELDS:
                if key in card:
                    item[key] = card[key]
            made += 1 if card.get("technical_insight") else 0
        print(f"✅ Weekly insights: {made}/{len(batch)} kept")

    def _load_json(self, text: str) -> Dict[str, Any]:
        clean_text = text.strip()
        for marker in ["```json", "```"]:
            if clean_text.startswith(marker):
                clean_text = clean_text[len(marker):]
            if clean_text.endswith("```"):
                clean_text = clean_text[:-3]
        clean_text = clean_text.strip()
        try:
            return json.loads(clean_text)
        except json.JSONDecodeError:
            start = clean_text.find("{")
            end = clean_text.rfind("}")
            if start >= 0 and end > start:
                return json.loads(clean_text[start:end + 1])
            raise

    def process_news(self, raw_data: Dict[str, Any], date_tag: str, language: str = "zh") -> Dict[str, Any]:
        """
        Perform deep analysis on news content via LLM
        Args:
            raw_data: Input news dictionary
            date_tag: Target date string
            language: Desired output language
        Returns:
            Structured analysis result
        """
        has_roundup = bool(raw_data and (raw_data.get("content") or raw_data.get("company_posts")))
        has_papers = bool(raw_data and raw_data.get("papers"))
        if not has_roundup and not has_papers:
            return self._generate_empty_state(
                date_tag,
                I18N.get(language, I18N["zh"]).get("empty_focus", "No content provided"),
                language,
            )

        print(f"🤖 Requesting AI analysis ({language})...")
        if self.context is not None:
            try:
                return self._analyze(raw_data, date_tag, language, with_insights=True)
            except Exception as err:
                # Insights are optional: fall back to the original summary-only request.
                print(f"⚠️ Analysis with insights failed ({err}); retrying without insights.")
        try:
            return self._analyze(raw_data, date_tag, language, with_insights=False)
        except Exception as err:
            print(f"❌ AI processing error: {err}")
            return self._create_emergency_fallback(raw_data, date_tag)

    def _analyze(self, raw_data: Dict[str, Any], date_tag: str, language: str, with_insights: bool) -> Dict[str, Any]:
        instruction = self._compose_instruction(raw_data, date_tag, language, with_insights)
        raw_output = self._chat(instruction, temperature=0.25, guard=with_insights)
        print(f"✅ AI analysis complete ({len(raw_output)} chars)")
        parsed, raw_items = self._decode_ai_output(raw_output, date_tag, language)
        parsed = self._keep_known_lab_urls(parsed, raw_data)
        if with_insights and parsed.get("status") == "success":
            counts = insights.attach_insights(parsed, raw_items, language, self.context)
            print(f"💡 Insights: {counts['ok']} kept, {counts['null']} null ({counts['dropped']} dropped by checks)")
        return parsed

    def _compose_instruction(self, data: Dict[str, Any], date: str, lang: str, with_insights: bool = False) -> str:
        """Build the structured prompt for the AI"""
        lang_label = "中文" if lang == "zh" else "English"
        topic_list = "\n".join([
            f"- {topic['key']} {topic['icon']} {topic['name']['en']}: "
            f"{topic['description'].get(lang, topic['description']['en'])}"
            for topic in FOCUS_TOPICS
        ])
        keys = " / ".join(topic["key"] for topic in FOCUS_TOPICS)
        papers = self._format_papers(data.get("papers") or [], hints=with_insights)
        posts = self._format_posts(data.get("company_posts") or [], hints=with_insights)
        recap = (data.get("content") or "").strip() or "(none)"
        insight_context = ""
        insight_task = ""
        item_extra = ""
        if with_insights:
            insight_context = "\n" + insights.context_section(self._daily_context_block(data)) + "\n"
            insight_task = "\n" + insights.insight_rules(lang, public=not self.internal) + "\n"
            item_extra = (
                ',\n          "primary_topic": "Agent Memory",'
                '\n          "related_topics": [],'
                '\n          "matched_question_ids": ["<ids of matching Open questions, if any>"],'
                '\n          "technical_insight": "One technical judgement, or null",'
                '\n          "insight_confidence": "medium",'
                '\n          "insight_basis": "analysis"'
            )
        lab = LAB_SECTION
        highlight_rule = (
            "2. summary: up to 5 highlights, each under 50 words, drawn only from kept items. "
            "When both papers and lab news are kept, include at least one of each. Do not pad."
        )
        keep_rule = (
            "When a topic's shortlist has clear papers, keep 3 to 4 of the strongest. "
            "Do not drop a topic because another topic has more papers."
        )

        return f"""You write a research brief plus a short lab-news section.
Target Language: {lang_label}. Write titles, summaries, highlights, and keywords in {lang_label}. Keep topic keys and proper nouns as given.

[Research topics]
{topic_list}

A paper goes in one of these topics only when it is clearly about that topic.
Do not put a company post or a tweet into a research topic.

[Lab news]
key: {lab['key']} {lab['icon']} {lab['name']['en']}: {lab['description'].get(lang, lab['description']['en'])}
Keep a launch, a major research claim, a new model or product, a safety update, or a landmark result from a subscribed source, including a certified proof or a formal-verification result.
Drop hiring, events, tutorials, bootcamps, opinion essays, customer stories, and minor changelog notes.
Keep at most 5, one item per announcement. If several sources describe the same news, keep one.
Copy the url from the source. A tweet must use its x.com status url. An official post must use that post's url.

[Target Date]
{date}
Paper window: {data.get('window_start', date)} through {data.get('window_end', date)}
Lab posts: {data.get('company_start', date)} through {data.get('company_end', date)}

[arXiv papers]
{papers}

[Lab posts]
{posts}

[AI Twitter Recap]
{recap}
{insight_context}
---

[Tasks]
1. status is "success" when you keep at least one item, otherwise "empty".
{highlight_rule}
3. categories: one bucket per research topic that has clear papers, plus {lab['key']} when lab news is kept.
   Research keys must be one of: {keys}. The lab key is {lab['key']}.
   Judge each research topic on its own. {keep_rule}
   Omit a research topic only when nothing in its shortlist is actually about it.
   A paper goes in exactly one research bucket, the best fit among its topic hints.
   Each item needs title, summary (under 60 words), url copied from the source, and up to 3 tags.
   Tag arXiv items "arXiv". Tag a tweet "X" plus the company or author. Tag an official post with its source name.
   Do not invent papers, titles, or URLs.
4. keywords: 5-8 specific terms that appear in the kept items.
5. theme: "blue".
{insight_task}
[Output Format]
Strict JSON only:
```json
{{
  "status": "success",
  "date": "{date}",
  "lang": "{lang}",
  "theme": "blue",
  "summary": ["Point 1", "Point 2"],
  "keywords": ["KW1", "KW2"],
  "categories": [
    {{
      "key": "coding_agent",
      "name": "Coding Agent",
      "icon": "💻",
      "items": [
        {{
          "title": "Short Title",
          "summary": "Brief summary",
          "url": "https://arxiv.org/abs/0000.00000",
          "tags": ["arXiv", "SWE-bench"]{item_extra}
        }}
      ]
    }}
  ]
}}
```
"""

    def _shortlist(self, papers: list, per_topic: int = 5) -> list:
        chosen = []
        seen = set()
        for topic in FOCUS_TOPICS:
            kept = 0
            for paper in papers:
                if paper.get("id") in seen or topic["key"] not in (paper.get("topics") or []):
                    continue
                seen.add(paper.get("id"))
                chosen.append(paper)
                kept += 1
                if kept >= per_topic:
                    break
        return chosen

    def _daily_context_block(self, data: Dict[str, Any]) -> str:
        """Only the context for directions that today's candidates touch."""
        candidates = []
        for paper in self._shortlist(data.get("papers") or []):
            topics = paper.get("topics") or []
            candidates.append((paper.get("title", ""), (paper.get("summary") or "")[:400], topics[0] if topics else None))
        for post in data.get("company_posts") or []:
            candidates.append((post.get("title", ""), post.get("summary", ""), None))
        recap = (data.get("content") or "").strip()
        if recap:
            candidates.append(("", recap, None))
        topics = insights.rank_topics(candidates) or ["agent_memory"]
        probe = " ".join(title for title, _, _ in candidates if title)
        return insights.render_context_block(self.context, topics, probe, internal=self.internal)

    def _format_papers(self, papers: list, per_topic: int = 5, hints: bool = False) -> str:
        """Render a balanced arXiv shortlist, capped per topic."""
        if not papers:
            return "(none)"
        blocks = []
        for index, paper in enumerate(self._shortlist(papers, per_topic), 1):
            topics = ", ".join(paper.get("topics") or [])
            abstract = (paper.get("summary") or "")[:400]
            hint = ""
            if hints:
                hint = insights.candidate_hint(paper.get("title", ""), abstract, (paper.get("topics") or [None])[0])
            blocks.append(
                f"{index}. topics: {topics}\n"
                f"   title: {paper.get('title', '')}\n"
                f"   published: {paper.get('published', '')}\n"
                f"   url: {paper.get('url', '')}\n"
                f"   abstract: {abstract}"
                + (f"\n   insight directions: {hint}" if hint else "")
            )
        return "\n\n".join(blocks)

    def _format_posts(self, posts: list, hints: bool = False) -> str:
        """Render official lab posts for the prompt."""
        if not posts:
            return "(none)"
        blocks = []
        for index, post in enumerate(posts, 1):
            hint = insights.candidate_hint(post.get("title", ""), post.get("summary", "")) if hints else ""
            blocks.append(
                f"{index}. source: {post.get('source', '')}\n"
                f"   date: {post.get('date', '')}\n"
                f"   title: {post.get('title', '')}\n"
                f"   url: {post.get('url', '')}\n"
                f"   summary: {post.get('summary', '')}"
                + (f"\n   insight directions: {hint}" if hint else "")
            )
        return "\n\n".join(blocks)

    def _decode_ai_output(self, text: str, date: str, language: str = "zh"):
        """
        Parse and validate the JSON returned by AI. Raises on invalid JSON.
        Returns (report, raw_items) where raw_items maps (category key, title) to the
        model's item, so optional insight fields survive _clean_items.
        """
        try:
            parsed = self._load_json(text or "")
        except json.JSONDecodeError as err:
            print(f"❌ JSON decoding failed: {err}")
            raise
        raw_items = {}
        for category in parsed.get("categories") or []:
            for item in category.get("items") or []:
                if isinstance(item, dict):
                    raw_items[(category.get("key"), str(item.get("title") or "").strip())] = item
        # Default value injection
        parsed.setdefault("status", "success")
        if parsed.get("date") and parsed.get("date") != date:
            print(f"⚠️ Model date {parsed.get('date')!r} ignored; using pipeline date {date!r}")
        parsed["date"] = date
        parsed["lang"] = language
        parsed["theme"] = FIXED_THEME or parsed.get("theme", DEFAULT_THEME)
        parsed.setdefault("summary", [])
        parsed.setdefault("keywords", [])
        parsed.setdefault("categories", [])
        parsed = self._keep_focus_topics(parsed, language)

        print(f"✅ Data verified: {len(parsed['summary'])} highlights, {len(parsed['categories'])} sections")
        return parsed, raw_items

    def _clean_items(self, category: Dict[str, Any]) -> List[Dict[str, Any]]:
        items = []
        for item in category.get("items") or []:
            title = str(item.get("title") or "").strip()
            if not title:
                continue
            tags = [str(tag).strip() for tag in (item.get("tags") or []) if str(tag).strip()]
            items.append({
                "title": title,
                "summary": str(item.get("summary") or "").strip(),
                "url": str(item.get("url") or "").strip(),
                "tags": tags[:3],
            })
        return items

    def _keep_focus_topics(self, parsed: Dict[str, Any], language: str) -> Dict[str, Any]:
        """Keep the research topics and the lab-news section. Drop anything else."""
        allowed = {topic["key"] for topic in FOCUS_TOPICS}
        allowed.add(LAB_SECTION["key"])
        by_key = {}
        for category in parsed.get("categories") or []:
            key = category.get("key")
            if key in by_key or key not in allowed:
                continue
            items = self._clean_items(category)
            if items:
                by_key[key] = items

        ordered = []
        lab_items = by_key.get(LAB_SECTION["key"])
        if lab_items:
            ordered.append({
                "key": LAB_SECTION["key"],
                "name": LAB_SECTION["name"].get(language, LAB_SECTION["name"]["en"]),
                "icon": LAB_SECTION["icon"],
                "items": lab_items[:5],
            })
        for topic in FOCUS_TOPICS:
            items = by_key.get(topic["key"])
            if not items:
                continue
            label = topic["name"].get(language, topic["name"]["en"])
            ordered.append({
                "key": topic["key"],
                "name": label,
                "icon": topic["icon"],
                "items": items,
            })

        parsed["categories"] = ordered
        if not ordered:
            parsed["status"] = "empty"
            parsed["summary"] = []
            parsed["keywords"] = []
            parsed["reason"] = I18N.get(language, I18N["zh"]).get(
                "empty_focus",
                "No items matched the focus topics.",
            )
        else:
            parsed["status"] = "success"
        return parsed

    def _keep_known_lab_urls(self, parsed: Dict[str, Any], raw_data: Dict[str, Any]) -> Dict[str, Any]:
        """Drop lab items whose link was not in a lab feed or the tweet recap."""
        allowed = self._source_urls(raw_data)
        if not allowed:
            return parsed
        kept_categories = []
        for category in parsed.get("categories") or []:
            if category.get("key") != LAB_SECTION["key"]:
                kept_categories.append(category)
                continue
            items = []
            for item in category.get("items") or []:
                if self._url_known(item.get("url") or "", allowed):
                    items.append(item)
                else:
                    print(f"⚠️ Dropped lab item with unknown url: {item.get('url')}")
            if items:
                category = dict(category)
                category["items"] = items
                kept_categories.append(category)
        parsed["categories"] = kept_categories
        if not kept_categories:
            language = parsed.get("lang") or "zh"
            parsed["status"] = "empty"
            parsed["summary"] = []
            parsed["keywords"] = []
            parsed["reason"] = I18N.get(language, I18N["zh"]).get(
                "empty_focus",
                "No items matched the focus topics.",
            )
        return parsed

    def _source_urls(self, raw_data: Dict[str, Any]) -> set:
        found = set()
        for post in raw_data.get("company_posts") or []:
            norm = self._norm_url(post.get("url") or "")
            if norm:
                found.add(norm)
        blob = "\n".join([
            raw_data.get("content") or "",
            raw_data.get("link") or "",
        ])
        for match in re.findall(r"https?://[^\s<>\"]+", blob):
            norm = self._norm_url(match)
            if norm:
                found.add(norm)
        return found

    def _url_known(self, url: str, allowed: set) -> bool:
        norm = self._norm_url(url)
        if not norm:
            return False
        if norm in allowed:
            return True
        tail = norm.rsplit("/", 1)[-1]
        if len(tail) < 8:
            return False
        return any(known.endswith("/" + tail) for known in allowed)

    def _norm_url(self, url: str) -> str:
        url = str(url or "").strip().rstrip(").,;")
        url = re.sub(r"[?#].*$", "", url)
        url = url.rstrip("/")
        url = url.replace("http://", "https://").replace("://twitter.com/", "://x.com/")
        return url

    def _generate_empty_state(self, date: str, msg: str, lang: str) -> Dict[str, Any]:
        """Standardized response for missing data"""
        return {
            "status": "empty",
            "date": date,
            "lang": lang,
            "theme": FIXED_THEME or DEFAULT_THEME,
            "summary": [],
            "keywords": [],
            "categories": [],
            "reason": msg
        }

    def _create_emergency_fallback(self, data: Dict[str, Any], date: str) -> Dict[str, Any]:
        """Minimal result when AI fails completely"""
        return {
            "status": "empty",
            "date": date,
            "theme": DEFAULT_THEME,
            "summary": [],
            "keywords": [],
            "categories": [],
            "reason": "AI processing failed",
            "lang": "en",
        }

def analyze_content(content: Dict[str, Any], target_date: str) -> Dict[str, Any]:
    """Legacy helper for backward compatibility"""
    proc = ContentProcessor()
    return proc.process_news(content, target_date)

# LLMAnalyzer alias for compatibility
class LLMAnalyzer(ContentProcessor):
    def analyze(self, content, date, lang="zh"):
        return self.process_news(content, date, lang)
