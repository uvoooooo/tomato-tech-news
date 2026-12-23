"""
Notion REST client for one endpoint: retrieve a page as markdown.

GET https://api.notion.com/v1/pages/{page_id}/markdown
https://developers.notion.com/reference/retrieve-page-markdown

The token never appears in logs, exceptions, or repr(). Page content is
returned to the caller and never printed here.
"""
import random
import re
import time
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

import requests

NOTION_API_BASE = "https://api.notion.com/v1"
# Notion documents these as transient. 529 is service_overload.
RETRYABLE_STATUS = {429, 500, 502, 503, 504, 529}
MAX_RETRY_AFTER = 30.0

_DASHED_UUID = re.compile(
    r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}"
)
_BARE_UUID = re.compile(r"(?<![0-9a-fA-F])([0-9a-fA-F]{32})(?![0-9a-fA-F])")


class NotionError(Exception):
    """API or transport failure. Carries only status and Notion's error code."""

    def __init__(self, message: str, status: Optional[int] = None, code: str = "", retryable: bool = False):
        super().__init__(message)
        self.status = status
        self.code = code
        self.retryable = retryable


@dataclass
class PageMarkdown:
    page_id: str
    markdown: str
    truncated: bool
    unknown_block_ids: List[str] = field(default_factory=list)
    warnings: List[Dict[str, Any]] = field(default_factory=list)
    request_id: str = ""

    @property
    def complete(self) -> bool:
        """False when Notion could not load part of the page."""
        return not self.truncated and not self.unknown_block_ids


def normalize_page_id(raw: str) -> str:
    """Accept a dashed id, a bare 32-char id, or a Notion page URL."""
    value = (raw or "").strip().split("?")[0].split("#")[0]
    dashed = _DASHED_UUID.search(value)
    if dashed:
        hex_id = dashed.group(0).replace("-", "").lower()
    else:
        bare = _BARE_UUID.findall(value)
        if not bare:
            raise ValueError("NOTION page id is missing or malformed")
        hex_id = bare[-1].lower()
    return f"{hex_id[:8]}-{hex_id[8:12]}-{hex_id[12:16]}-{hex_id[16:20]}-{hex_id[20:]}"


class NotionMarkdownClient:
    """Thin wrapper with timeout, retry with backoff, and Retry-After handling."""

    def __init__(
        self,
        token: str,
        version: str = "2026-12-01",
        timeout: float = 20,
        max_retries: int = 4,
        session: Optional[requests.Session] = None,
        base_url: str = NOTION_API_BASE,
        sleep=time.sleep,
    ):
        if not token:
            raise NotionError("NOTION_TOKEN is not set", code="missing_token")
        self._token = token
        self.version = version
        self.timeout = timeout
        self.max_retries = max(0, int(max_retries))
        self.session = session or requests.Session()
        self.base_url = base_url.rstrip("/")
        self._sleep = sleep

    def __repr__(self) -> str:
        return f"NotionMarkdownClient(version={self.version!r}, token=***)"

    def _headers(self) -> Dict[str, str]:
        return {
            "Authorization": f"Bearer {self._token}",
            "Notion-Version": self.version,
            "Accept": "application/json",
            "User-Agent": "TomatoNews/2.0 (+tech-insights)",
        }

    def _backoff(self, attempt: int, retry_after: Optional[str]) -> float:
        if retry_after:
            try:
                return min(float(retry_after), MAX_RETRY_AFTER)
            except ValueError:
                pass
        return min(2 ** attempt, 16) + random.uniform(0, 0.5)

    def retrieve_page_markdown(self, page_id: str) -> PageMarkdown:
        pid = normalize_page_id(page_id)
        url = f"{self.base_url}/pages/{pid}/markdown"
        last_error: Optional[NotionError] = None
        for attempt in range(self.max_retries + 1):
            try:
                resp = self.session.get(url, headers=self._headers(), timeout=self.timeout)
            except (requests.Timeout, requests.ConnectionError) as err:
                last_error = NotionError(
                    f"network error: {type(err).__name__}", code="network_error", retryable=True
                )
            else:
                if resp.status_code == 200:
                    return self._parse(resp, pid)
                last_error = self._error_from(resp)
                if not last_error.retryable:
                    raise last_error
                if attempt < self.max_retries:
                    wait = self._backoff(attempt, resp.headers.get("Retry-After"))
                    print(
                        f"⚠️ Notion {last_error.status} {last_error.code}; "
                        f"retry {attempt + 1}/{self.max_retries} in {wait:.1f}s"
                    )
                    self._sleep(wait)
                    continue
                break
            if attempt < self.max_retries:
                wait = self._backoff(attempt, None)
                print(f"⚠️ Notion {last_error.code}; retry {attempt + 1}/{self.max_retries} in {wait:.1f}s")
                self._sleep(wait)
        raise last_error or NotionError("request failed", code="unknown")

    def _error_from(self, resp: requests.Response) -> NotionError:
        code = ""
        try:
            body = resp.json()
            code = str(body.get("code") or "")
        except ValueError:
            pass
        status = resp.status_code
        return NotionError(
            f"Notion API returned {status} {code}".strip(),
            status=status,
            code=code or "http_error",
            retryable=status in RETRYABLE_STATUS,
        )

    def _parse(self, resp: requests.Response, pid: str) -> PageMarkdown:
        try:
            body = resp.json()
        except ValueError:
            raise NotionError("response is not JSON", status=resp.status_code, code="invalid_response")
        if body.get("object") != "page_markdown" or not isinstance(body.get("markdown"), str):
            raise NotionError("unexpected response shape", status=resp.status_code, code="invalid_response")
        unknown = body.get("unknown_block_ids") or []
        return PageMarkdown(
            page_id=str(body.get("id") or pid),
            markdown=body["markdown"],
            truncated=bool(body.get("truncated")),
            unknown_block_ids=[str(x) for x in unknown] if isinstance(unknown, list) else [],
            warnings=body.get("warnings") or [],
            request_id=str(body.get("request_id") or ""),
        )
