"""
Sent ledger: remembers which reports were already emailed.

GitHub Actions runners are ephemeral, so the ledger lives in the repo
(state/sent.json) and the workflow commits it after each run. A scheduled
run that fires twice, or a manual re-run, then sees the earlier send and
skips instead of mailing the same issue again.

Key format: "<kind>:<day>:<lang>", e.g. "daily:2026-12-15:zh".
"""
import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict

LEDGER_PATH = Path(__file__).resolve().parent.parent / "state" / "sent.json"


def make_key(kind: str, day: str, lang: str) -> str:
    return f"{kind}:{day}:{lang}"


def _load() -> Dict[str, str]:
    try:
        data = json.loads(LEDGER_PATH.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (FileNotFoundError, ValueError):
        return {}


def was_sent(kind: str, day: str, lang: str) -> bool:
    return make_key(kind, day, lang) in _load()


def mark_sent(kind: str, day: str, lang: str) -> None:
    ledger = _load()
    ledger[make_key(kind, day, lang)] = datetime.now(timezone.utc).strftime(
        "%Y-%m-%dT%H:%M:%SZ"
    )
    LEDGER_PATH.parent.mkdir(parents=True, exist_ok=True)
    LEDGER_PATH.write_text(
        json.dumps(ledger, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
