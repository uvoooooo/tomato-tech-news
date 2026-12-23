"""
Configuration Module
Contains all settings, theme definitions, and internationalization (I18N) texts.
"""
import os
from typing import Optional, List
from zoneinfo import ZoneInfo
from dotenv import load_dotenv

# Load environment variables from .env file
load_dotenv()

# OpenRouter API (OpenAI-compatible)
OPENROUTER_BASE_URL = os.getenv(
    "OPENROUTER_BASE_URL",
    "https://openrouter.ai/api/v1",
)
OPENROUTER_API_KEY = os.getenv("OPENROUTER_API_KEY")
OPENROUTER_MODEL = os.getenv("OPENROUTER_MODEL", "openai/gpt-6.3-astra")
CLAUDE_MAX_TOKENS = 8192

# RSS Feed Configuration
# Latent Space weekday AINews roundups. The loader keeps entries tagged
# `ainews` (title prefix `[AINews]`) and matches them by publish date.
# That roundup is where company tweets are quoted, with x.com links.
RSS_URL = os.getenv("RSS_URL", "https://latent.space/feed")
RSS_TIMEOUT = 30

# Lab posts and a few low-volume research feeds. These are the posts
# companies also announce on X, plus sources that publish landmark results
# the labs do not. Anthropic, Meta, and xAI still have no news feed; the
# Claude platform release notes are Anthropic's closest official channel.
# Set COMPANY_RSS_URLS to replace this list:
# "OpenAI|https://openai.com/news/rss.xml,Mistral|https://mistral.ai/news/rss"
COMPANY_FEEDS = [
    {"name": "OpenAI", "url": "https://openai.com/news/rss.xml"},
    {"name": "Google DeepMind", "url": "https://deepmind.google/blog/rss.xml"},
    {"name": "Google AI", "url": "https://blog.google/innovation-and-ai/technology/ai/rss/"},
    {"name": "Mistral", "url": "https://mistral.ai/news/rss"},
    {"name": "Hugging Face", "url": "https://huggingface.co/blog/feed.xml"},
    {"name": "Anthropic", "url": "https://platform.claude.com/docs/en/release-notes/feed.xml"},
    {"name": "Ai2", "url": "https://allenai.org/rss.xml"},
    {"name": "Lean", "url": "https://leanprover-community.github.io/blog/rss.xml"},
    {"name": "Xena Project", "url": "https://xenaproject.wordpress.com/feed/"},
]

# Output and Deployment Configuration
OUTPUT_DIR = os.getenv("OUTPUT_DIR", "docs")
GITHUB_PAGES_URL = os.getenv("GITHUB_PAGES_URL", "")

# --- Report calendar (IANA zone name) -----------------------------------------
# Single place to set the default for forks: change DEFAULT_NEWS_DATE_TZ, or set
# the environment variable NEWS_DATE_TZ (e.g. in .env or CI variables). No need
# to edit main.py or workflow defaults.
DEFAULT_NEWS_DATE_TZ = "Europe/London"


def _resolved_news_date_tz() -> str:
    raw = os.getenv("NEWS_DATE_TZ")
    if raw is None:
        return DEFAULT_NEWS_DATE_TZ
    s = str(raw).strip()
    return s or DEFAULT_NEWS_DATE_TZ


NEWS_DATE_TZ = _resolved_news_date_tz()


def get_news_timezone() -> ZoneInfo:
    """Resolve ZoneInfo for NEWS_DATE_TZ; invalid names fall back to DEFAULT_NEWS_DATE_TZ."""
    try:
        return ZoneInfo(NEWS_DATE_TZ)
    except Exception:
        return ZoneInfo(DEFAULT_NEWS_DATE_TZ)

def _get_env_int(key: str, default: int) -> int:
    """Helper to get integer environment variables with a default value"""
    value = os.getenv(key)
    if value is None or value == "":
        return default
    return int(value)


COMPANY_POSTS_PER_FEED = _get_env_int("COMPANY_POSTS_PER_FEED", 4)


def _get_env_bool(key: str, default: bool = False) -> bool:
    raw = os.getenv(key)
    if raw is None or str(raw).strip() == "":
        return default
    return str(raw).strip().lower() in ("1", "true", "yes", "on")


# --- Technical insights (Notion-driven context) -------------------------------
# CONTEXT_MODE:
#   public   (default) only a reviewed public context is used: NOTION_PUBLIC_PAGE_ID,
#            or PUBLIC_CONTEXT_FILE once its front matter says review_status: approved.
#   internal the internal Notion page (NOTION_PAGE_ID). Needs INTERNAL_CONTEXT_APPROVED=true,
#            an internal model (INTERNAL_LLM_*), and never runs in GitHub Actions.
#            Output goes to INTERNAL_OUTPUT_DIR and INTERNAL_NOTIFICATION_TO only.
#   off      no insights; the summary pipeline runs exactly as before.
CONTEXT_MODE = (os.getenv("CONTEXT_MODE") or "public").strip().lower()
NOTION_TOKEN = os.getenv("NOTION_TOKEN", "")
NOTION_PAGE_ID = os.getenv("NOTION_PAGE_ID", "")
NOTION_PUBLIC_PAGE_ID = os.getenv("NOTION_PUBLIC_PAGE_ID", "")
NOTION_VERSION = os.getenv("NOTION_VERSION", "2026-12-01")
NOTION_TIMEOUT = _get_env_int("NOTION_TIMEOUT", 20)
NOTION_MAX_RETRIES = _get_env_int("NOTION_MAX_RETRIES", 4)
# A truncated page or one with unknown blocks never replaces a valid cache.
# With no cache at all it is only used when this is true.
NOTION_ALLOW_PARTIAL = _get_env_bool("NOTION_ALLOW_PARTIAL", False)

PUBLIC_CONTEXT_FILE = os.getenv("PUBLIC_CONTEXT_FILE", "context/public_context.md")
TECH_CONTEXT_CACHE_DIR = os.getenv("TECH_CONTEXT_CACHE_DIR", ".cache/tech_context")
TECH_CONTEXT_CACHE_WARN_DAYS = _get_env_int("TECH_CONTEXT_CACHE_WARN_DAYS", 14)
INSIGHT_CONTEXT_CHAR_BUDGET = _get_env_int("INSIGHT_CONTEXT_CHAR_BUDGET", 6000)
INSIGHT_MIN_CONFIDENCE = (os.getenv("INSIGHT_MIN_CONFIDENCE") or "medium").strip().lower()

INTERNAL_CONTEXT_APPROVED = _get_env_bool("INTERNAL_CONTEXT_APPROVED", False)
INTERNAL_LLM_BASE_URL = os.getenv("INTERNAL_LLM_BASE_URL", "")
INTERNAL_LLM_API_KEY = os.getenv("INTERNAL_LLM_API_KEY", "")
INTERNAL_LLM_MODEL = os.getenv("INTERNAL_LLM_MODEL", "")
INTERNAL_OUTPUT_DIR = os.getenv("INTERNAL_OUTPUT_DIR", "internal_reports")
INTERNAL_REPORT_BASE_URL = os.getenv("INTERNAL_REPORT_BASE_URL", "")

# Local previews for --dry-run. Never published.
PREVIEW_DIR = os.getenv("PREVIEW_DIR", ".preview")

# Extra terms that must never reach public output (comma-separated), plus an
# optional local file with one term per line. Keep real names out of git.
PRIVACY_DENYLIST = os.getenv("PRIVACY_DENYLIST", "")
PRIVACY_DENYLIST_FILE = os.getenv("PRIVACY_DENYLIST_FILE", ".privacy_denylist")

# Email Notification Configuration (SMTP)
SMTP_HOST = os.getenv("SMTP_HOST")
SMTP_PORT = _get_env_int("SMTP_PORT", 587)
SMTP_USER = os.getenv("SMTP_USER")
SMTP_PASSWORD = os.getenv("SMTP_PASSWORD")
NOTIFICATION_TO = os.getenv("NOTIFICATION_TO")


def _parse_email_list(raw: Optional[str]) -> List[str]:
    """Split comma/semicolon-separated emails into a stripped list."""
    if not raw or not str(raw).strip():
        return []
    return [p.strip() for p in str(raw).replace(";", ",").split(",") if p.strip()]


# Legacy single list (used when NOTIFICATION_TO_ZH / _EN are both unset)
NOTIFICATION_RECIPIENTS = _parse_email_list(NOTIFICATION_TO)
# Split lists: if either is non-empty in env, routing uses language-specific templates + report links
NOTIFICATION_TO_ZH = _parse_email_list(os.getenv("NOTIFICATION_TO_ZH"))
NOTIFICATION_TO_EN = _parse_email_list(os.getenv("NOTIFICATION_TO_EN"))
# Internal mode mails only these addresses, never the public lists above.
INTERNAL_NOTIFICATION_TO = _parse_email_list(os.getenv("INTERNAL_NOTIFICATION_TO"))
# Manual test sends: when set, every email goes only here and nothing is recorded as sent.
TEST_RECIPIENTS = _parse_email_list(os.getenv("TEST_RECIPIENT"))


def use_split_notification_recipients() -> bool:
    """True when at least one split list has addresses (empty env in CI is not split mode)."""
    return bool(NOTIFICATION_TO_ZH or NOTIFICATION_TO_EN)


def languages_for_pipeline(cli_language: str) -> List[str]:
    """
    Which report languages to generate. Split mode: one pass per non-empty recipient list.
    Legacy mode: single cli_language.
    """
    if use_split_notification_recipients():
        out: List[str] = []
        if NOTIFICATION_TO_ZH:
            out.append("zh")
        if NOTIFICATION_TO_EN:
            out.append("en")
        return out if out else [cli_language]
    return [cli_language]

# Theme Definitions for the generated HTML
THEMES = {
    "blue": {
        "name": "Tech Blue",
        "description": "Minimalist tech style, suitable for AI news",
        "glow_start": "#1e3a8a",
        "glow_end": "#1e40af",
        "title": "#1e293b",
        "text": "#475569",
        "accent": "#3b82f6",
        "secondary": "#64748b",
        "gradient": "linear-gradient(135deg, #eff6ff 0%, #dbeafe 100%)"
    }
}

# Internationalization (I18N) Texts
I18N = {
    "zh": {
        "title": "Tomato AI Daily",
        "subtitle": "Agent Memory · Agent RSI · AI for Math · Coding Agent",
        "focus": "关注 Agent Memory、Agent RSI、AI for Math、Coding Agent · arXiv 近 {n} 日 · 实验室公告与重要推文",
        "highlights": "Today's Highlights",
        "weekly_title": "Tomato AI Weekly",
        "weekly_highlights": "This Week",
        "weekly_empty": "这一周的日报里没有条目。",
        "keywords": "Keywords",
        "read_more": "Read More",
        "insight_label": "💡 技术洞见",
        "empty_title": "No News Today",
        "empty_focus": "这一窗口里没有和关注话题相关的条目。",
        "back_to_home": "返回首页",
        "archive": "归档",
        "archive_count": "{n} 期",
        "archive_empty": "还没有已发布的日报。",
        "footer_text": "By Tomato AI News",
        "date_format": "%Y-%m-%d",
        "weekdays": ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"],
        "categories": {
            "agent_memory": "Agent Memory",
            "agent_rsi": "Agent RSI",
            "ai_math": "AI for Math",
            "coding_agent": "Coding Agent",
            "lab_news": "Lab News",
        }
    },
    "en": {
        "title": "Tomato AI Daily",
        "subtitle": "Agent Memory · Agent RSI · AI for Math · Coding Agent",
        "focus": "Focus: Agent Memory, Agent RSI, AI for Math, Coding Agent · arXiv last {n} days · lab posts and notable tweets",
        "highlights": "Highlights",
        "weekly_title": "Tomato AI Weekly",
        "weekly_highlights": "This Week",
        "weekly_empty": "The dailies in this week had no items.",
        "keywords": "Keywords",
        "read_more": "Read More",
        "insight_label": "💡 Technical Insight",
        "empty_title": "No News Today",
        "empty_focus": "No items in this window matched the focus topics.",
        "back_to_home": "Back to Home",
        "archive": "Archive",
        "archive_count": "{n} issues",
        "archive_empty": "No issues published yet.",
        "footer_text": "By Tomato AI News",
        "date_format": "%B %d, %Y",
        "weekdays": ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"],
        "categories": {
            "agent_memory": "Agent Memory",
            "agent_rsi": "Agent RSI",
            "ai_math": "AI for Math",
            "coding_agent": "Coding Agent",
            "lab_news": "Lab News",
        }
    }
}

# Company announcements and notable tweets. Not an arXiv query.
LAB_SECTION = {
    "key": "lab_news",
    "icon": "📣",
    "name": {"zh": "Lab News", "en": "Lab News"},
    "description": {
        "zh": "AI 实验室的重要公告，以及订阅源里的重大结果：模型发布、重大研究、产品与安全更新、形式化证明的确认",
        "en": "Important lab posts and subscribed-source landmarks: launches, major research, product and safety updates, and certified proofs",
    },
}

# Topics the daily keeps. Anything outside this list is dropped.
# arXiv queries use the API's search_query syntax.
FOCUS_LOOKBACK_DAYS = _get_env_int("FOCUS_LOOKBACK_DAYS", 7)
# Inclusive length of a weekend weekly. 7 ends on Friday and starts the Saturday before.
WEEKLY_WINDOW_DAYS = _get_env_int("WEEKLY_WINDOW_DAYS", 7)
ARXIV_API_URL = os.getenv("ARXIV_API_URL", "https://export.arxiv.org/api/query")
ARXIV_MAX_RESULTS = _get_env_int("ARXIV_MAX_RESULTS", 12)
ARXIV_TIMEOUT = _get_env_int("ARXIV_TIMEOUT", 25)
FOCUS_TOPICS = [
    {
        "key": "agent_memory",
        "icon": "🧠",
        "name": {"zh": "Agent Memory", "en": "Agent Memory"},
        "description": {
            "zh": "智能体记忆：长期记忆、情景记忆、记忆检索、上下文与状态",
            "en": "Agent memory: long-term memory, episodic memory, retrieval, context and state",
        },
        "queries": [
            'all:"agent memory"',
            'all:"memory agent"',
            'all:"long-term memory" AND all:agent',
            'all:"episodic memory" AND all:agent',
        ],
    },
    {
        "key": "agent_rsi",
        "icon": "🔁",
        "name": {"zh": "Agent RSI", "en": "Agent RSI"},
        "description": {
            "zh": "递归自我改进、自我改进智能体、自我进化",
            "en": "Recursive self-improvement and self-improving agents",
        },
        "queries": [
            'all:"recursive self-improvement"',
            'all:"self-improving agent"',
            'all:"self-improving agents"',
            'all:"self improving agent"',
        ],
    },
    {
        "key": "ai_math",
        "icon": "📐",
        "name": {"zh": "AI for Math", "en": "AI for Math"},
        "description": {
            "zh": "数学推理、定理证明、形式化、AI for Math",
            "en": "Mathematical reasoning, theorem proving, and formalization",
        },
        "queries": [
            'all:"theorem proving"',
            'all:"mathematical reasoning"',
            'all:"AI for math"',
            'all:"formal mathematics"',
            'all:miniF2F',
        ],
    },
    {
        "key": "coding_agent",
        "icon": "💻",
        "name": {"zh": "Coding Agent", "en": "Coding Agent"},
        "description": {
            "zh": "编程智能体、软件工程智能体、代码代理、SWE-bench",
            "en": "Coding agents, software-engineering agents, and SWE-bench",
        },
        "queries": [
            'all:"coding agent"',
            'all:"coding agents"',
            'all:"code agent"',
            'all:"software engineering agent"',
            'all:"SWE-bench"',
            'all:"SWE-agent"',
        ],
    },
]

# News categories follow the focus topics, plus the lab-news section.
CATEGORIES = {
    topic["key"]: {
        "name": topic["name"]["en"],
        "icon": topic["icon"],
        "description": topic["description"]["en"],
    }
    for topic in FOCUS_TOPICS
}
CATEGORIES[LAB_SECTION["key"]] = {
    "name": LAB_SECTION["name"]["en"],
    "icon": LAB_SECTION["icon"],
    "description": LAB_SECTION["description"]["en"],
}

# Mapping categories to themes (currently all blue)
CATEGORY_THEME_MAP = {key: "blue" for key in CATEGORIES}

DEFAULT_THEME = "blue"
FIXED_THEME = "blue"

# Metadata for the generated website
SITE_META = {
    "title": "AI Daily",
    "subtitle": "AI News Daily",
    "description": "Daily brief on agent memory, agent RSI, AI for math, coding agents, and lab announcements",
    "author": "",
    "keywords": ["Agent Memory", "Agent RSI", "AI for Math", "Coding Agent", "arXiv", "Lab News", "Daily"]
}

HTML_TEMPLATE_CONFIG = {
    "lang": "zh-CN",
    "charset": "UTF-8",
    "viewport": "width=device-width, initial-scale=1.0"
}

# Firefly API (for image generation, optional)
FIREFLY_API_URL = os.getenv("FIREFLY_API_URL", "https://fireflycard-api.302ai.cn/api/saveImg")
FIREFLY_API_KEY = os.getenv("FIREFLY_API_KEY", "")                
FIREFLY_DEFAULT_CONFIG = {
    "font": "SourceHanSerifCN_Bold",
    "align": "left",
    "width": 400,
    "height": 533,
    "fontScale": 1.2,
    "ratio": "3:4",
    "padding": 30,
    "switchConfig": {
        "showIcon": False,
        "showTitle": False,
        "showContent": True,
        "showTranslation": False,
        "showAuthor": False,
        "showQRCode": False,
        "showSignature": False,
        "showQuotes": False,
        "showWatermark": False
    },
    "temp": "tempBlackSun",
    "fonts": {
        "title": 2.1329337874720125,
        "content": 1.9079435748084854,
        "translate": 1.1415042034904328,
        "author": 0.801229782035275
    },
    "textColor": "rgba(0,0,0,0.8)",
    "subTempId": "tempBlackSun",
    "borderRadius": 15,
    "color": "pure-ray-1",
    "useFont": "SourceHanSerifCN_Bold",
    "useLoadingFont": True
}

ENABLE_IMAGE_GENERATION = os.getenv("ENABLE_IMAGE_GENERATION", "false").lower() == "true"

def get_theme(theme_name: str) -> dict:
    """Get configuration for a specific theme"""
    return THEMES.get(theme_name, THEMES[DEFAULT_THEME])

def get_category_info(category_key: str) -> dict:
    """Get information for a specific news category"""
    fallback = next(iter(CATEGORIES.values()))
    return CATEGORIES.get(category_key, fallback)


def focus_topic(key: str) -> Optional[dict]:
    """Return one focus topic by key, or None."""
    for topic in FOCUS_TOPICS:
        if topic["key"] == key:
            return topic
    return None

def guess_theme_from_content(content_analysis: dict) -> str:
    """Determine the best theme based on the content analysis (e.g., dominant category)"""
    if not content_analysis or "categories" not in content_analysis:
        return DEFAULT_THEME
    categories = content_analysis.get("categories", [])
    if not categories:
        return DEFAULT_THEME
    # Find the category with the most news items
    max_category = max(categories, key=lambda x: len(x.get("items", [])))
    category_key = max_category.get("key", "")
    return CATEGORY_THEME_MAP.get(category_key, DEFAULT_THEME)
