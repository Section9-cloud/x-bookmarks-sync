#!/usr/bin/env python3
"""
X/Twitter Bookmarks Sync — Import exported bookmarks, summarize with AI, store in SQLite.

Supports multiple LLM providers: OpenAI, Anthropic (Claude), Ollama (local/free),
or any OpenAI-compatible endpoint (MiniMax, OpenRouter, LMStudio, etc.)

Export your bookmarks for free using one of these browser tools:
  - Twitter Web Exporter (Tampermonkey): github.com/prinsss/twitter-web-exporter
  - X Bookmarks Exporter (Chrome): chrome web store
  - Console script (gd3kr gist): paste in browser DevTools on bookmarks page

Then import and summarize:
    python bookmarks_sync.py --import bookmarks.json
    python bookmarks_sync.py --import bookmarks.json --limit 5
    python bookmarks_sync.py --import bookmarks.json --dry-run
    python bookmarks_sync.py --retry-failed
"""

import argparse
import html as html_module
import json
import os
import re
import sqlite3
import sys
import tempfile
import time
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlparse

import httpx
from bs4 import BeautifulSoup
from dotenv import load_dotenv

from config import SCRIPT_DIR, get_cutoff_date, get_db_path

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

ARTICLE_FETCH_TIMEOUT = 10.0
ARTICLE_MAX_CHARS = 4000
LLM_MAX_ARTICLE_CHARS = 3000
CUTOFF_DATE = get_cutoff_date()

# Supported LLM providers:
#   openai       — OpenAI API (gpt-4o-mini, gpt-4o, etc.)
#   anthropic    — Anthropic Claude (claude-haiku-4-5, claude-sonnet-4-5, etc.)
#   ollama       — Local models via Ollama (llama3, mistral, etc.) — FREE, no API key
#   openai-compat — Any OpenAI-compatible endpoint (MiniMax, OpenRouter, LMStudio, etc.)
SUPPORTED_PROVIDERS = {"openai", "anthropic", "ollama", "openai-compat"}

# ---------------------------------------------------------------------------
# Database
# ---------------------------------------------------------------------------


def init_db(db_path: str) -> sqlite3.Connection:
    conn = sqlite3.connect(db_path, timeout=10)
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    conn.row_factory = sqlite3.Row

    conn.executescript("""
        CREATE TABLE IF NOT EXISTS bookmarks (
            tweet_id        TEXT PRIMARY KEY,
            author_handle   TEXT NOT NULL,
            author_name     TEXT,
            tweet_text      TEXT NOT NULL,
            linked_url      TEXT,
            article_title   TEXT,
            article_text    TEXT,
            summary         TEXT,
            tags            TEXT,
            bookmarked_at   TEXT,
            synced_at       TEXT NOT NULL,
            fetch_failed    INTEGER DEFAULT 0
        );

        CREATE INDEX IF NOT EXISTS idx_tags ON bookmarks(tags);
        CREATE INDEX IF NOT EXISTS idx_synced_at ON bookmarks(synced_at);
        CREATE INDEX IF NOT EXISTS idx_author ON bookmarks(author_handle);

        CREATE TABLE IF NOT EXISTS meta (
            key   TEXT PRIMARY KEY,
            value TEXT NOT NULL
        );
    """)

    # Migrate: add article_text column if missing (safe for existing DBs)
    cols = {row[1] for row in conn.execute("PRAGMA table_info(bookmarks)").fetchall()}
    if "article_text" not in cols:
        conn.execute("ALTER TABLE bookmarks ADD COLUMN article_text TEXT")

    # Migrate: add fetch_error column if missing (safe for existing DBs)
    if "fetch_error" not in cols:
        try:
            conn.execute("ALTER TABLE bookmarks ADD COLUMN fetch_error TEXT")
        except sqlite3.OperationalError:
            pass  # Column may already exist

    # Normalize existing tags (idempotent — runs fast on already-normalized data)
    rows = conn.execute("SELECT tweet_id, tags FROM bookmarks WHERE tags IS NOT NULL").fetchall()
    for row in rows:
        tags = json.loads(row["tags"]) if row["tags"] else []
        normalized = _normalize_tags(tags)
        if tags != normalized:
            conn.execute("UPDATE bookmarks SET tags = ? WHERE tweet_id = ?",
                         (json.dumps(normalized), row["tweet_id"]))

    # FTS5 virtual table for ranked full-text search
    conn.executescript("""
        CREATE VIRTUAL TABLE IF NOT EXISTS bookmarks_fts USING fts5(
            tweet_text, summary, article_title, article_text,
            content=bookmarks, content_rowid=rowid
        );

        CREATE TRIGGER IF NOT EXISTS bookmarks_fts_ai AFTER INSERT ON bookmarks BEGIN
            INSERT INTO bookmarks_fts(rowid, tweet_text, summary, article_title, article_text)
            VALUES (new.rowid, new.tweet_text, new.summary, new.article_title, new.article_text);
        END;

        CREATE TRIGGER IF NOT EXISTS bookmarks_fts_ad AFTER DELETE ON bookmarks BEGIN
            INSERT INTO bookmarks_fts(bookmarks_fts, rowid, tweet_text, summary, article_title, article_text)
            VALUES ('delete', old.rowid, old.tweet_text, old.summary, old.article_title, old.article_text);
        END;

        CREATE TRIGGER IF NOT EXISTS bookmarks_fts_au AFTER UPDATE ON bookmarks BEGIN
            INSERT INTO bookmarks_fts(bookmarks_fts, rowid, tweet_text, summary, article_title, article_text)
            VALUES ('delete', old.rowid, old.tweet_text, old.summary, old.article_title, old.article_text);
            INSERT INTO bookmarks_fts(rowid, tweet_text, summary, article_title, article_text)
            VALUES (new.rowid, new.tweet_text, new.summary, new.article_title, new.article_text);
        END;
    """)

    # Rebuild FTS index to sync with current data
    conn.execute("INSERT INTO bookmarks_fts(bookmarks_fts) VALUES('rebuild')")

    conn.commit()
    return conn


def bookmark_exists(conn: sqlite3.Connection, tweet_id: str) -> bool:
    row = conn.execute(
        "SELECT 1 FROM bookmarks WHERE tweet_id = ? AND summary IS NOT NULL",
        (tweet_id,),
    ).fetchone()
    return row is not None


# ---------------------------------------------------------------------------
# JSON Import — Auto-detect format
# ---------------------------------------------------------------------------

# Supported formats:
#
# Format A — "twitter-web-exporter" (prinsss) with metadata:
#   { "rest_id": "...", "core": { "user_results": { "result": { "legacy": { "screen_name": "...", "name": "..." } } } },
#     "legacy": { "full_text": "...", "created_at": "...", "entities": { "urls": [...] } } }
#
# Format B — Simple (gd3kr gist, various extensions):
#   { "text": "...", "url": "https://x.com/user/status/123" }
#
# Format C — Extension exports (sahil-lalani, X Bookmarks Exporter, etc.):
#   { "tweet_id": "...", "text": "...", "author": "...", "url": "...", "created_at": "..." }
#   or: { "id": "...", "full_text": "...", "user": { "screen_name": "..." }, ... }


def _extract_tweet_id_from_url(url: str) -> str | None:
    """Extract tweet ID from a twitter.com or x.com status URL."""
    if not url:
        return None
    # Match patterns like /user/status/1234567890
    m = re.search(r"/status/(\d+)", url)
    return m.group(1) if m else None


def _extract_author_from_url(url: str) -> str | None:
    """Extract username from a twitter.com or x.com URL."""
    if not url:
        return None
    m = re.search(r"(?:twitter\.com|x\.com)/(\w+)/status/", url)
    return m.group(1) if m else None


def _resolve_tco_url(short_url: str) -> str | None:
    """Resolve a t.co shortlink to its destination URL via HEAD redirect."""
    try:
        resp = httpx.head(
            short_url,
            follow_redirects=True,
            timeout=10.0,
            headers={"User-Agent": "Mozilla/5.0 (compatible; BookmarkSync/1.0)"},
        )
        final_url = str(resp.url)
        parsed = urlparse(final_url)
        if parsed.hostname and parsed.hostname not in (
            "twitter.com", "x.com", "t.co", "mobile.twitter.com",
            "pic.twitter.com", "pbs.twimg.com",
        ):
            return final_url
    except Exception:
        pass
    return None


def _extract_external_url_from_text(text: str) -> str | None:
    """Extract the first non-twitter URL from tweet text.
    Resolves t.co shortlinks to their destination URLs."""
    urls = re.findall(r"https?://[^\s]+", text)
    for url in urls:
        # Clean trailing punctuation
        url = url.rstrip(".,;:!?)\"'")
        parsed = urlparse(url)
        # Resolve t.co shortlinks
        if parsed.hostname == "t.co":
            resolved = _resolve_tco_url(url)
            if resolved:
                return resolved
            continue
        if parsed.hostname and parsed.hostname not in (
            "twitter.com", "x.com", "mobile.twitter.com",
            "pic.twitter.com", "pbs.twimg.com",
        ):
            return url
    return None


def _extract_external_url_from_entities(entities: dict) -> str | None:
    """Extract the first non-twitter URL from tweet entities."""
    urls = entities.get("urls", [])
    for url_obj in urls:
        expanded = url_obj.get("expanded_url", "") or url_obj.get("url", "")
        parsed = urlparse(expanded)
        if parsed.hostname and parsed.hostname not in (
            "twitter.com", "x.com", "t.co", "mobile.twitter.com",
            "pic.twitter.com", "pbs.twimg.com",
        ):
            return expanded
    return None


def normalize_bookmark(raw: dict) -> dict | None:
    """
    Normalize a bookmark from any supported JSON format into a standard dict:
    { tweet_id, author_handle, author_name, tweet_text, linked_url, bookmarked_at }

    Returns None if the entry can't be parsed.
    """

    # --- Format A: twitter-web-exporter (GraphQL intercept) ---
    if "rest_id" in raw and "legacy" in raw:
        legacy = raw["legacy"]
        tweet_id = raw["rest_id"]
        tweet_text = legacy.get("full_text", "")
        bookmarked_at = legacy.get("created_at")

        # Author from core.user_results.result.legacy
        author_handle = "unknown"
        author_name = ""
        try:
            user_legacy = raw["core"]["user_results"]["result"]["legacy"]
            author_handle = user_legacy.get("screen_name", "unknown")
            author_name = user_legacy.get("name", "")
        except (KeyError, TypeError):
            pass

        # External URL from entities
        entities = legacy.get("entities", {})
        linked_url = _extract_external_url_from_entities(entities)
        if not linked_url:
            linked_url = _extract_external_url_from_text(tweet_text)

        return {
            "tweet_id": tweet_id,
            "author_handle": author_handle,
            "author_name": author_name,
            "tweet_text": tweet_text,
            "linked_url": linked_url,
            "bookmarked_at": bookmarked_at,
        }

    # --- Format B: Simple { text, url } (gd3kr gist) ---
    if "text" in raw and "url" in raw and "rest_id" not in raw:
        tweet_url = raw["url"]
        tweet_id = _extract_tweet_id_from_url(tweet_url)
        if not tweet_id:
            return None

        author_handle = _extract_author_from_url(tweet_url) or "unknown"
        tweet_text = raw["text"]
        linked_url = _extract_external_url_from_text(tweet_text)

        return {
            "tweet_id": tweet_id,
            "author_handle": author_handle,
            "author_name": "",
            "tweet_text": tweet_text,
            "linked_url": linked_url,
            "bookmarked_at": raw.get("time") or raw.get("created_at"),
        }

    # --- Format C: Extension exports with explicit fields ---
    tweet_id = raw.get("tweet_id") or raw.get("id") or raw.get("id_str")
    if not tweet_id and raw.get("url"):
        tweet_id = _extract_tweet_id_from_url(raw["url"])

    if not tweet_id:
        return None

    tweet_text = (
        raw.get("text")
        or raw.get("full_text")
        or raw.get("tweet_text")
        or raw.get("content")
        or ""
    )

    author_handle = (
        raw.get("author")
        or raw.get("username")
        or raw.get("screen_name")
        or raw.get("author_handle")
        or (raw.get("user", {}).get("screen_name") if isinstance(raw.get("user"), dict) else None)
        or _extract_author_from_url(raw.get("url", ""))
        or "unknown"
    )

    author_name = (
        raw.get("author_name")
        or raw.get("name")
        or (raw.get("user", {}).get("name") if isinstance(raw.get("user"), dict) else None)
        or ""
    )

    # Try to find an external URL
    linked_url = raw.get("linked_url")
    if not linked_url:
        entities = raw.get("entities", {})
        if entities:
            linked_url = _extract_external_url_from_entities(entities)
    if not linked_url:
        linked_url = _extract_external_url_from_text(tweet_text)

    bookmarked_at = raw.get("created_at") or raw.get("time") or raw.get("bookmarked_at")

    return {
        "tweet_id": str(tweet_id),
        "author_handle": author_handle,
        "author_name": author_name,
        "tweet_text": tweet_text,
        "linked_url": linked_url,
        "bookmarked_at": bookmarked_at,
    }


def load_bookmarks_json(file_path: str) -> list[dict]:
    """Load and normalize bookmarks from a JSON file."""
    path = Path(file_path)
    if not path.exists():
        print(f"File not found: {file_path}")
        sys.exit(1)

    with open(path, "r", encoding="utf-8") as f:
        data = json.load(f)

    if not isinstance(data, list):
        print(f"Expected a JSON array, got {type(data).__name__}")
        sys.exit(1)

    bookmarks = []
    skipped = 0
    for raw in data:
        normalized = normalize_bookmark(raw)
        if normalized and normalized["tweet_text"]:
            bookmarks.append(normalized)
        else:
            skipped += 1

    print(f"Loaded {len(bookmarks)} bookmarks from {path.name}")
    if skipped:
        print(f"  Skipped {skipped} entries (could not parse)")

    # Detect format for user info
    if data and "rest_id" in data[0]:
        print("  Detected format: twitter-web-exporter (full metadata)")
    elif data and "text" in data[0] and "url" in data[0] and len(data[0]) <= 3:
        print("  Detected format: simple {text, url}")
    else:
        print("  Detected format: extension export")

    return bookmarks


# ---------------------------------------------------------------------------
# Article fetching
# ---------------------------------------------------------------------------


def fetch_article(url: str) -> tuple[str | None, str | None, str | None]:
    """Fetch and parse article. Returns (title, text, error) or (None, None, error) on failure."""
    error = None
    try:
        resp = httpx.get(
            url,
            timeout=ARTICLE_FETCH_TIMEOUT,
            follow_redirects=True,
            headers={"User-Agent": "Mozilla/5.0 (compatible; BookmarkSync/1.0)"},
        )
        resp.raise_for_status()

        soup = BeautifulSoup(resp.text, "html.parser")

        # Remove noise
        for tag in soup(["script", "style", "nav", "footer", "header", "aside"]):
            tag.decompose()

        title = None
        if soup.title and soup.title.string:
            title = soup.title.string.strip()

        # Prefer <article>, fall back to <body>
        article = soup.find("article")
        container = article or soup.body
        text = container.get_text(separator="\n", strip=True) if container else ""

        text = text[:ARTICLE_MAX_CHARS]
        return title, text, None

    except httpx.TimeoutException:
        error = f"Timeout after {ARTICLE_FETCH_TIMEOUT}s"
        print(f"  Failed to fetch {url}: {error}")
        return None, None, error
    except httpx.HTTPStatusError as e:
        error = f"HTTP {e.response.status_code} {e.response.reason_phrase}"
        print(f"  Failed to fetch {url}: {error}")
        return None, None, error
    except httpx.RequestError as e:
        error = f"{type(e).__name__}: {str(e)[:100]}"
        print(f"  Failed to fetch {url}: {error}")
        return None, None, error
    except Exception as e:
        error = f"{type(e).__name__}: {str(e)[:100]}"
        print(f"  Failed to fetch {url}: {error}")
        return None, None, error


# ---------------------------------------------------------------------------
# Full tweet fetching (syndication -> Nitter -> Selenium fallback chain)
# ---------------------------------------------------------------------------


def _fetch_via_syndication(tweet_id: str) -> dict | None:
    """Free syndication API — gets date + stats but may truncate long tweets."""
    url = f"https://cdn.syndication.twimg.com/tweet-result?id={tweet_id}&token=0"
    try:
        req = urllib.request.Request(url, headers={
            "User-Agent": "Mozilla/5.0 (compatible; BookmarkSync/1.0)"
        })
        with urllib.request.urlopen(req, timeout=15) as response:
            data = json.loads(response.read().decode("utf-8"))

            # Check for note_tweet (long-form) — syndication may have it
            content = data.get("text", "")
            note = data.get("note_tweet", {}).get("note_tweet_results", {}).get("result", {})
            if note.get("text"):
                content = note["text"]

            return {
                "username": data.get("user", {}).get("screen_name", ""),
                "display_name": data.get("user", {}).get("name", ""),
                "content": content,
                "date": data.get("created_at", ""),
            }
    except Exception:
        return None


def _fetch_via_nitter(username: str, tweet_id: str) -> dict | None:
    """Try Nitter instances for full content (no truncation)."""
    instances = ["nitter.poast.org", "nitter.privacydev.net", "nitter.1d4.us"]

    for instance in instances:
        try:
            url = f"https://{instance}/{username}/status/{tweet_id}"
            req = urllib.request.Request(url, headers={
                "User-Agent": "Mozilla/5.0 (compatible; BookmarkSync/1.0)"
            })
            with urllib.request.urlopen(req, timeout=10) as response:
                html = response.read().decode("utf-8")

                content_match = re.search(
                    r'<div class="tweet-content[^"]*"[^>]*>(.*?)</div>', html, re.DOTALL
                )
                if not content_match:
                    continue

                content = content_match.group(1)
                content = re.sub(r'<a[^>]*>([^<]*)</a>', r'\1', content)
                content = re.sub(r'<br\s*/?>', '\n', content)
                content = re.sub(r'<[^>]+>', '', content)
                content = html_module.unescape(content).strip()

                if content:
                    return {
                        "username": username,
                        "display_name": username,
                        "content": content,
                        "date": "",
                    }
        except Exception:
            continue
    return None


def _get_headless_options():
    """Build shared headless Chromium options (works for both Chrome and Edge)."""
    args = [
        "--headless=new",
        "--disable-gpu",
        "--no-sandbox",
        "--disable-dev-shm-usage",
        "--window-size=1920,1080",
        "--disable-blink-features=AutomationControlled",
        "--disable-extensions",
        "--disable-background-networking",
        "--disable-sync",
        "--no-first-run",
        "--disable-default-apps",
        "--log-level=3",
        "--silent",
        "--disable-logging",
        "user-agent=Mozilla/5.0 (X11; Linux x86_64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
    ]
    return args


def _create_webdriver(temp_dir: str):
    """Auto-detect browser: try Chrome first, then Edge. Returns driver or None."""
    try:
        from selenium import webdriver
    except ImportError:
        print("  Selenium not installed, skipping browser fallback")
        return None

    headless_args = _get_headless_options()

    # Try Chrome first (most common cross-platform)
    try:
        from selenium.webdriver.chrome.options import Options as ChromeOptions
        from selenium.webdriver.chrome.service import Service as ChromeService

        options = ChromeOptions()
        for arg in headless_args:
            options.add_argument(arg)
        options.add_argument(f"--user-data-dir={temp_dir}")
        options.add_experimental_option(
            "excludeSwitches", ["enable-logging", "enable-automation"]
        )

        service = ChromeService(log_output=os.devnull)
        driver = webdriver.Chrome(options=options, service=service)
        return driver
    except Exception:
        pass

    # Fall back to Edge (Windows default)
    try:
        from selenium.webdriver.edge.options import Options as EdgeOptions
        from selenium.webdriver.edge.service import Service as EdgeService

        options = EdgeOptions()
        for arg in headless_args:
            options.add_argument(arg)
        options.add_argument(f"--user-data-dir={temp_dir}")
        options.add_experimental_option(
            "excludeSwitches", ["enable-logging", "enable-automation"]
        )

        service = EdgeService(log_output=os.devnull)
        driver = webdriver.Edge(options=options, service=service)
        return driver
    except Exception:
        pass

    print("  No supported browser found (tried Chrome, Edge)")
    return None


def _fetch_via_selenium(url: str, username: str, tweet_id: str) -> dict | None:
    """Headless browser fallback — most reliable but slowest. Auto-detects Chrome/Edge."""
    try:
        from selenium.webdriver.common.by import By
        from selenium.webdriver.support import expected_conditions as EC
        from selenium.webdriver.support.ui import WebDriverWait
    except ImportError:
        print("  Selenium not installed, skipping browser fallback")
        return None

    driver = None
    with tempfile.TemporaryDirectory(prefix="bookmarks_selenium_") as temp_dir:
        try:
            driver = _create_webdriver(temp_dir)
            if not driver:
                return None

            try:
                driver.execute_cdp_cmd("Page.addScriptToEvaluateOnNewDocument", {
                    "source": 'Object.defineProperty(navigator, "webdriver", {get: () => undefined})'
                })
            except Exception:
                pass

            driver.get(url)
            time.sleep(4)

            # Dismiss cookie banner
            try:
                for btn in driver.find_elements(By.CSS_SELECTOR, "button"):
                    txt = btn.text.lower()
                    if "refuse" in txt or "reject" in txt:
                        btn.click()
                        time.sleep(1)
                        break
            except Exception:
                pass

            wait = WebDriverWait(driver, 15)
            content = ""

            # Try standard tweet text selectors
            selectors = ['[data-testid="tweetText"]', 'article div[lang]']
            for selector in selectors:
                try:
                    elements = wait.until(
                        EC.presence_of_all_elements_located((By.CSS_SELECTOR, selector))
                    )
                    if elements:
                        all_texts = []
                        for elem in elements[:20]:
                            text = elem.text.strip()
                            if text and text not in all_texts:
                                all_texts.append(text)
                        if all_texts:
                            content = "\n\n".join(all_texts)
                            break
                except Exception:
                    continue

            if content:
                return {
                    "username": username,
                    "display_name": username,
                    "content": content,
                    "date": "",
                }

        except Exception as e:
            print(f"  Selenium error: {e}")
        finally:
            if driver:
                driver.quit()

    return None


def fetch_full_tweet(tweet_url: str, tweet_id: str, author_handle: str,
                     existing_text: str = "") -> dict | None:
    """
    Fetch full tweet content + date using the syndication -> Nitter -> Selenium chain.
    Returns {"content": "...", "date": "...", "display_name": "..."} or None.

    If existing_text is provided and syndication returns text of similar length
    (likely truncated), continues trying Nitter/Selenium for longer content.
    """
    original_url = f"https://x.com/{author_handle}/status/{tweet_id}"
    best_result = None

    # 1. Syndication API (fast, free, has date)
    result = _fetch_via_syndication(tweet_id)
    if result and result.get("content"):
        content = result["content"]
        # If syndication text is significantly longer than what we have, use it
        if not existing_text or len(content) > len(existing_text) * 1.2:
            return result
        # Otherwise, save it as fallback but try harder for thread content
        best_result = result
        print(f"    Syndication: {len(content)} chars (similar to existing {len(existing_text)}), trying harder...")

    # 2. Nitter (full text, no auth, often has thread content)
    result = _fetch_via_nitter(author_handle, tweet_id)
    if result and result.get("content"):
        content = result["content"]
        if best_result and best_result.get("date"):
            result["date"] = best_result["date"]
        if not existing_text or len(content) > len(existing_text) * 1.2:
            return result
        if not best_result or len(content) > len(best_result.get("content", "")):
            best_result = result

    # 3. Selenium (slowest but most reliable — gets full thread text)
    result = _fetch_via_selenium(original_url, author_handle, tweet_id)
    if result and result.get("content"):
        content = result["content"]
        if best_result and best_result.get("date"):
            result["date"] = best_result["date"]
        if not best_result or len(content) > len(best_result.get("content", "")):
            best_result = result

    return best_result


# ---------------------------------------------------------------------------
# LLM summarization (multi-provider)
# ---------------------------------------------------------------------------

_llm_client = None
_llm_provider = None
_llm_model = None


def init_llm(provider: str, api_key: str | None, base_url: str | None, model: str):
    """Initialize the LLM client for the configured provider."""
    global _llm_client, _llm_provider, _llm_model

    if provider not in SUPPORTED_PROVIDERS:
        print(f"Unsupported LLM_PROVIDER: {provider}")
        print(f"Supported: {', '.join(sorted(SUPPORTED_PROVIDERS))}")
        sys.exit(1)

    _llm_provider = provider
    _llm_model = model

    if provider == "anthropic":
        import anthropic
        kwargs = {"api_key": api_key}
        if base_url:
            kwargs["base_url"] = base_url
        _llm_client = anthropic.Anthropic(**kwargs)

    elif provider in ("openai", "ollama", "openai-compat"):
        from openai import OpenAI
        kwargs = {}
        if provider == "ollama":
            kwargs["api_key"] = "ollama"
            kwargs["base_url"] = base_url or "http://localhost:11434/v1"
        else:
            kwargs["api_key"] = api_key
            if base_url:
                kwargs["base_url"] = base_url
        _llm_client = OpenAI(**kwargs)

    print(f"LLM: {provider} / {model}" + (f" @ {base_url}" if base_url else ""))


def _call_llm(system_prompt: str, user_content: str) -> str:
    """Call the LLM and return the text response. Provider-agnostic."""
    if _llm_provider == "anthropic":
        response = _llm_client.messages.create(
            model=_llm_model,
            max_tokens=1024,
            system=system_prompt,
            messages=[{"role": "user", "content": user_content}],
        )
        # Handle thinking models (ThinkingBlock + TextBlock)
        for block in response.content:
            if getattr(block, "type", None) == "text":
                return block.text.strip()
        return ""

    else:
        # OpenAI, Ollama, and OpenAI-compat all share the same API
        response = _llm_client.chat.completions.create(
            model=_llm_model,
            max_tokens=1024,
            messages=[
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_content},
            ],
        )
        return (response.choices[0].message.content or "").strip()


# ---------------------------------------------------------------------------
# Tag normalization
# ---------------------------------------------------------------------------

CANONICAL_TAGS = {
    "agents": "agent", "bots": "bot", "tools": "tool",
    "startups": "startup", "models": "model", "apps": "app",
    "markets": "market", "investors": "investor",
    "prompts": "prompt", "tweets": "tweet",
}

JUNK_TAGS = {"insufficient_content", "none", "n/a", "na", "unknown"}


def _normalize_tags(tags: list[str]) -> list[str]:
    """Normalize LLM-generated tags: lowercase, dehyphenate spaces, depluralize, dedup."""
    seen = set()
    out = []
    for tag in tags:
        tag = tag.lower().strip().replace(" ", "-")
        # Skip junk
        if tag in JUNK_TAGS or tag.isdigit() or len(tag) < 2:
            continue
        # Canonical form (depluralize common suffixes)
        tag = CANONICAL_TAGS.get(tag, tag)
        if tag not in seen:
            seen.add(tag)
            out.append(tag)
    return out


SUMMARIZE_SYSTEM_PROMPT = (
    "You are a bookmark summarizer. Given a tweet and optionally a linked article, "
    "produce a JSON object with exactly two keys:\n"
    '- "summary": a 2-3 sentence summary of the main point\n'
    '- "tags": a JSON array of 2-5 lowercase single-word tags '
    '(e.g. ["ai", "startup", "funding"])\n\n'
    "Respond with ONLY the JSON object, no markdown fences, no explanation."
)


def summarize_and_tag(
    tweet_text: str,
    article_title: str | None,
    article_text: str | None,
) -> dict:
    """Returns {"summary": "...", "tags": ["ai", "startup"]} or fallback on error."""
    parts = [f"Tweet: {tweet_text}"]
    if article_title:
        parts.append(f"Article title: {article_title}")
    if article_text:
        parts.append(f"Article excerpt:\n{article_text[:LLM_MAX_ARTICLE_CHARS]}")

    content = "\n\n".join(parts)

    for attempt in range(2):
        try:
            text = _call_llm(SUMMARIZE_SYSTEM_PROMPT, content)

            if not text:
                print("  Empty LLM response, retrying...")
                if attempt == 0:
                    time.sleep(2)
                    continue
                return {"summary": None, "tags": []}

            # Handle possible markdown fences
            if text.startswith("```"):
                text = re.sub(r"^```(?:json)?\n?", "", text)
                text = re.sub(r"\n?```$", "", text)

            result = json.loads(text)
            if "summary" in result and "tags" in result:
                result["tags"] = _normalize_tags(result["tags"])
                return result

            print(f"  Unexpected LLM response structure: {text[:200]}")
            return {"summary": text[:500], "tags": []}

        except json.JSONDecodeError:
            print(f"  LLM returned invalid JSON: {text[:200]}")
            if attempt == 0:
                time.sleep(2)
                continue
            return {"summary": None, "tags": []}
        except Exception as e:
            print(f"  LLM API error ({_llm_provider}): {e}")
            if attempt == 0:
                time.sleep(2)
                continue
            return {"summary": None, "tags": []}

    return {"summary": None, "tags": []}


# ---------------------------------------------------------------------------
# Import + process logic
# ---------------------------------------------------------------------------


def import_bookmarks(conn: sqlite3.Connection, bookmarks: list[dict],
                     dry_run: bool = False, limit: int | None = None,
                     delay: float = 1.0):
    total_new = 0
    total_tweet_fetched = 0
    total_article_fetched = 0
    total_summarized = 0
    total_skipped = 0
    total_too_old = 0

    for bm in bookmarks:
        tweet_id = bm["tweet_id"]

        if bookmark_exists(conn, tweet_id):
            total_skipped += 1
            continue

        # Skip bookmarks before cutoff date
        bm_date = bm.get("bookmarked_at") or ""
        if bm_date and bm_date[:10] < CUTOFF_DATE:
            total_too_old += 1
            continue

        if limit is not None and total_new >= limit:
            print(f"Reached limit of {limit} new bookmarks.")
            break

        author_handle = bm["author_handle"]
        author_name = bm["author_name"]
        tweet_text = bm["tweet_text"]
        linked_url = bm["linked_url"]
        bookmarked_at = bm["bookmarked_at"]

        # Step 1: Fetch full tweet content + date via syndication/nitter/selenium
        tweet_url = f"https://x.com/{author_handle}/status/{tweet_id}"
        print(f"  [{total_new + 1}] Fetching tweet {tweet_id} (@{author_handle})...")
        tweet_data = fetch_full_tweet(tweet_url, tweet_id, author_handle)

        if tweet_data:
            total_tweet_fetched += 1
            # Use full content if it's longer than the truncated browser export
            if len(tweet_data.get("content", "")) > len(tweet_text):
                tweet_text = tweet_data["content"]
            # Use the tweet date if we don't have one
            if not bookmarked_at and tweet_data.get("date"):
                bookmarked_at = tweet_data["date"]
            # Use display name if we don't have one
            if not author_name and tweet_data.get("display_name"):
                author_name = tweet_data["display_name"]
            print(f"    Full text: {len(tweet_text)} chars, date: {bookmarked_at or 'unknown'}")

            # Re-check cutoff now that we may have a date from the API
            if bookmarked_at and bookmarked_at[:10] < CUTOFF_DATE:
                print(f"    Skipping: too old ({bookmarked_at[:10]} < {CUTOFF_DATE})")
                total_too_old += 1
                continue
        else:
            print(f"    Could not fetch full tweet, using browser export text")

        # Step 2: Fetch linked article if present
        article_title = None
        article_text = None
        fetch_failed = 0
        fetch_error = None

        if linked_url:
            print(f"    Fetching article: {linked_url[:80]}...")
            article_title, article_text, fetch_error = fetch_article(linked_url)
            total_article_fetched += 1
            if article_title is None and article_text is None:
                fetch_failed = 1
                # Store error details if available
                if fetch_error:
                    conn.execute(
                        "UPDATE bookmarks SET fetch_error = ? WHERE tweet_id = ?",
                        (fetch_error, tweet_id),
                    )

        if dry_run:
            print(f"  [DRY RUN] @{author_handle}: {tweet_text[:80]}...")
            total_new += 1
            continue

        # Step 3: Summarize with LLM
        print(f"    Summarizing...")
        result = summarize_and_tag(tweet_text, article_title, article_text)
        if result["summary"]:
            total_summarized += 1

        # Rate limiting: wait after LLM call (skip if delay <= 0)
        if delay > 0:
            print(f"  Rate limit: waiting {delay}s...")
            time.sleep(delay)

        tags_json = json.dumps(result["tags"]) if result["tags"] else "[]"
        now = datetime.now(timezone.utc).isoformat()

        conn.execute(
            """INSERT OR REPLACE INTO bookmarks
               (tweet_id, author_handle, author_name, tweet_text, linked_url,
                article_title, article_text, summary, tags, bookmarked_at, synced_at, fetch_failed, fetch_error)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (tweet_id, author_handle, author_name, tweet_text, linked_url,
             article_title, article_text, result["summary"], tags_json, bookmarked_at, now, fetch_failed, fetch_error if fetch_failed else None),
        )
        conn.commit()
        total_new += 1

    mode = "[DRY RUN] " if dry_run else ""
    print(f"\n{mode}Import complete:")
    print(f"  New bookmarks processed: {total_new}")
    print(f"  Already in DB (skipped): {total_skipped}")
    print(f"  Too old (< {CUTOFF_DATE}): {total_too_old}")
    print(f"  Tweets fetched (full):   {total_tweet_fetched}")
    print(f"  Articles fetched:        {total_article_fetched}")
    print(f"  Summaries generated:     {total_summarized}")


def retry_failed(conn: sqlite3.Connection, limit: int | None = None):
    rows = conn.execute(
        "SELECT * FROM bookmarks WHERE fetch_failed = 1"
    ).fetchall()

    if not rows:
        print("No failed bookmarks to retry.")
        return

    # Apply limit if specified
    if limit:
        rows = rows[:limit]

    print(f"Retrying {len(rows)} failed bookmarks ...")
    fixed = 0
    skipped_permanent = 0

    # Permanent HTTP errors that shouldn't be retried
    PERMANENT_ERRORS = {403, 404, 410}

    for i, row in enumerate(rows):
        tweet_id = row["tweet_id"]
        url = row["linked_url"]
        prev_error = row["fetch_error"] if row["fetch_error"] else ""

        if not url:
            continue

        # Check for permanent errors in previous error message
        is_permanent = False
        if prev_error:
            for err_code in PERMANENT_ERRORS:
                if f"HTTP {err_code}" in prev_error:
                    print(f"  [{i+1}/{len(rows)}] {tweet_id} (error: {prev_error[:50]}) — skipping (permanent error)")
                    is_permanent = True
                    break

        if is_permanent:
            skipped_permanent += 1
            continue

        print(f"  [{i+1}/{len(rows)}] {tweet_id} — retrying...")
        article_title, article_text, fetch_error = fetch_article(url)

        if article_title is None and article_text is None:
            print(f"  [{i+1}/{len(rows)}] {tweet_id} — still failing: {fetch_error}")
            # Update error details
            conn.execute(
                "UPDATE bookmarks SET fetch_error = ? WHERE tweet_id = ?",
                (fetch_error, tweet_id),
            )
            conn.commit()
            continue

        print(f"  [{i+1}/{len(rows)}] {tweet_id} — SUCCESS (fetched {len(article_text or '')} chars)")

        result = summarize_and_tag(row["tweet_text"], article_title, article_text)
        tags_json = json.dumps(result["tags"]) if result["tags"] else "[]"
        now = datetime.now(timezone.utc).isoformat()

        conn.execute(
            """UPDATE bookmarks SET article_title = ?, article_text = ?, summary = ?, tags = ?,
               synced_at = ?, fetch_failed = 0, fetch_error = NULL WHERE tweet_id = ?""",
            (article_title, article_text, result["summary"], tags_json, now, tweet_id),
        )
        conn.commit()
        fixed += 1

    print(f"Fixed {fixed} of {len(rows)} failed bookmarks.")
    if skipped_permanent:
        print(f"Skipped {skipped_permanent} permanent errors (403, 404, 410).")


def reprocess_bookmarks(conn: sqlite3.Connection, limit: int | None = None,
                        dry_run: bool = False):
    """Re-process existing bookmarks: resolve t.co URLs, fetch full tweets,
    fetch linked articles, and re-summarize with richer context."""

    # Target bookmarks that have t.co links in text but no linked_url,
    # OR bookmarks with short tweet text (likely truncated)
    rows = conn.execute("""
        SELECT * FROM bookmarks
        WHERE (linked_url IS NULL OR linked_url = '')
           OR length(tweet_text) < 300
        ORDER BY bookmarked_at DESC
    """).fetchall()

    if not rows:
        print("No bookmarks need reprocessing.")
        return

    if limit:
        rows = rows[:limit]

    print(f"Reprocessing {len(rows)} bookmarks (resolve URLs, fetch full tweets & articles)...")
    print()

    updated = 0
    urls_resolved = 0
    tweets_expanded = 0
    articles_fetched = 0

    for i, row in enumerate(rows):
        tweet_id = row["tweet_id"]
        author_handle = row["author_handle"]
        tweet_text = row["tweet_text"]
        original_text_len = len(tweet_text)

        print(f"  [{i + 1}/{len(rows)}] @{author_handle} ({tweet_id})")

        # Step 1: Fetch full tweet content (may be longer than truncated version)
        tweet_url = f"https://x.com/{author_handle}/status/{tweet_id}"
        tweet_data = fetch_full_tweet(tweet_url, tweet_id, author_handle,
                                      existing_text=tweet_text)

        new_text = tweet_text
        new_author_name = row["author_name"]
        new_bookmarked_at = row["bookmarked_at"]

        if tweet_data and tweet_data.get("content"):
            fetched_text = tweet_data["content"]
            if len(fetched_text) > len(tweet_text):
                new_text = fetched_text
                tweets_expanded += 1
                print(f"    Tweet expanded: {original_text_len} -> {len(new_text)} chars")
            else:
                print(f"    Tweet unchanged ({len(tweet_text)} chars)")

            if not new_author_name and tweet_data.get("display_name"):
                new_author_name = tweet_data["display_name"]
            if not new_bookmarked_at and tweet_data.get("date"):
                new_bookmarked_at = tweet_data["date"]
        else:
            print(f"    Could not fetch full tweet, keeping existing text")

        # Step 2: Resolve t.co URLs from the (possibly expanded) tweet text
        linked_url = row["linked_url"]
        if not linked_url:
            linked_url = _extract_external_url_from_text(new_text)
            if linked_url:
                urls_resolved += 1
                print(f"    URL resolved: {linked_url[:80]}")
            else:
                print(f"    No external URL found")

        # Step 3: Fetch linked article if we have a URL
        article_title = row["article_title"]
        article_text = row["article_text"]
        fetch_failed = row["fetch_failed"]
        fetch_error = None

        if linked_url and (not article_title or not article_text):
            print(f"    Fetching article: {linked_url[:80]}...")
            article_title, article_text, fetch_error = fetch_article(linked_url)
            if article_title or article_text:
                articles_fetched += 1
                print(f"    Article: {article_title or '(no title)'} ({len(article_text or '')} chars)")
            else:
                fetch_failed = 1
                print(f"    Article fetch failed: {fetch_error or 'unknown'}")

        if dry_run:
            print(f"    [DRY RUN] Would update")
            continue

        # Step 4: Re-summarize with richer context
        print(f"    Re-summarizing...")
        result = summarize_and_tag(new_text, article_title, article_text)
        tags_json = json.dumps(result["tags"]) if result["tags"] else "[]"
        now = datetime.now(timezone.utc).isoformat()

        conn.execute(
            """UPDATE bookmarks SET
                author_name = ?, tweet_text = ?, linked_url = ?,
                article_title = ?, article_text = ?, summary = ?, tags = ?,
                bookmarked_at = ?, synced_at = ?, fetch_failed = ?,
                fetch_error = ?
               WHERE tweet_id = ?""",
            (new_author_name, new_text, linked_url,
             article_title, article_text, result["summary"], tags_json,
             new_bookmarked_at, now, fetch_failed,
             fetch_error if fetch_failed else None, tweet_id),
        )
        conn.commit()
        updated += 1
        print(f"    Updated (summary: {len(result.get('summary') or '')} chars, "
              f"tags: {result.get('tags', [])})")
        print()

    print(f"\nReprocess complete:")
    print(f"  Bookmarks processed: {len(rows)}")
    print(f"  Updated:             {updated}")
    print(f"  URLs resolved:       {urls_resolved}")
    print(f"  Tweets expanded:     {tweets_expanded}")
    print(f"  Articles fetched:    {articles_fetched}")


# ---------------------------------------------------------------------------
# Health report
# ---------------------------------------------------------------------------


def health_report(conn: sqlite3.Connection):
    """Print a data-quality summary of the bookmarks database."""
    total = conn.execute("SELECT COUNT(*) FROM bookmarks").fetchone()[0]
    with_summary = conn.execute(
        "SELECT COUNT(*) FROM bookmarks WHERE summary IS NOT NULL"
    ).fetchone()[0]
    failed = conn.execute(
        "SELECT COUNT(*) FROM bookmarks WHERE fetch_failed = 1"
    ).fetchone()[0]

    # Article coverage
    with_article_url = conn.execute(
        "SELECT COUNT(*) FROM bookmarks WHERE linked_url IS NOT NULL"
    ).fetchone()[0]
    with_article_title = conn.execute(
        "SELECT COUNT(*) FROM bookmarks WHERE article_title IS NOT NULL"
    ).fetchone()[0]
    with_article_text = conn.execute(
        "SELECT COUNT(*) FROM bookmarks WHERE article_text IS NOT NULL AND article_text != ''"
    ).fetchone()[0]
    need_article_text = conn.execute(
        "SELECT COUNT(*) FROM bookmarks WHERE article_title IS NOT NULL AND "
        "(article_text IS NULL OR article_text = '')"
    ).fetchone()[0]

    # Unresolved t.co URLs
    tco_in_text = conn.execute(
        "SELECT COUNT(*) FROM bookmarks WHERE tweet_text LIKE '%t.co/%' "
        "AND (linked_url IS NULL OR linked_url = '')"
    ).fetchone()[0]

    # Short tweets (possible truncation)
    short_tweets = conn.execute(
        "SELECT COUNT(*) FROM bookmarks WHERE LENGTH(tweet_text) < 50"
    ).fetchone()[0]

    # Tag stats
    tag_rows = conn.execute(
        "SELECT value as tag, COUNT(*) as cnt "
        "FROM bookmarks, json_each(tags) "
        "GROUP BY value ORDER BY cnt DESC"
    ).fetchall()
    unique_tags = len(tag_rows)

    print("=" * 60)
    print("  BOOKMARKS HEALTH REPORT")
    print("=" * 60)

    print(f"\n  Overview")
    print(f"    Total bookmarks:       {total}")
    print(f"    With summary:          {with_summary}")
    print(f"    Fetch failed:          {failed}")

    print(f"\n  Articles")
    print(f"    With linked URL:       {with_article_url}")
    print(f"    With article title:    {with_article_title}")
    print(f"    With article text:     {with_article_text}")
    print(f"    Need article text:     {need_article_text}  (have title, missing text)")

    print(f"\n  Data Quality")
    print(f"    Unresolved t.co URLs:  {tco_in_text}  (t.co in tweet_text, no linked_url)")
    print(f"    Short tweets (<50ch):  {short_tweets}")

    print(f"\n  Tags")
    print(f"    Unique tags:           {unique_tags}")
    if tag_rows:
        print(f"    Top 10:")
        for r in tag_rows[:10]:
            print(f"      {r['cnt']:4d}  {r['tag']}")

    print()
    print("=" * 60)


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def main():
    parser = argparse.ArgumentParser(
        description="Import X/Twitter bookmarks from JSON, summarize with AI, store in SQLite"
    )
    parser.add_argument("--import", dest="import_file", metavar="FILE",
                        help="Path to exported bookmarks JSON file")
    parser.add_argument("--db", default=None,
                        help="Path to SQLite database (overrides DB_PATH from .env)")
    parser.add_argument("--dry-run", action="store_true",
                        help="Parse and fetch articles but don't call LLM or write to DB")
    parser.add_argument("--retry-failed", action="store_true",
                        help="Re-attempt article fetch for previously failed bookmarks")
    parser.add_argument("--retry-limit", type=int, default=None,
                        help="Max number of failed bookmarks to retry (default: all)")
    parser.add_argument("--reprocess", action="store_true",
                        help="Re-process existing bookmarks: resolve t.co URLs, "
                             "fetch full tweets, fetch linked articles, re-summarize")
    parser.add_argument("--limit", type=int, default=None,
                        help="Max number of new bookmarks to process")
    parser.add_argument("--health", action="store_true",
                        help="Print data-quality health report and exit")
    parser.add_argument("--delay", type=float, default=1.0,
                        help="Seconds to wait between LLM API calls (default: 1.0, use 0 to disable)")
    args = parser.parse_args()

    if not args.import_file and not args.retry_failed and not args.reprocess and not args.health:
        parser.print_help()
        print("\nExport your bookmarks first using a free browser tool, then:")
        print("  python bookmarks_sync.py --import bookmarks.json")
        sys.exit(0)

    # .env is loaded by config.py at import time
    env_path = SCRIPT_DIR / ".env"
    if not env_path.exists():
        print(f"Missing .env file at {env_path}")
        print("Copy .env.example to .env and configure your LLM provider.")
        sys.exit(1)

    db_path = get_db_path(args.db)

    # --health: no LLM needed, just read DB and report
    if args.health:
        conn = init_db(db_path)
        try:
            health_report(conn)
        finally:
            conn.close()
        return

    # --- LLM configuration ---
    provider = os.getenv("LLM_PROVIDER", "").strip().lower()
    api_key = os.getenv("LLM_API_KEY", "").strip() or None
    base_url = os.getenv("LLM_BASE_URL", "").strip() or None
    model = os.getenv("LLM_MODEL", "").strip() or None

    # Defaults
    if not provider:
        provider = "openai"
    if not model:
        defaults = {
            "openai": "gpt-4o-mini",
            "anthropic": "claude-haiku-4-5-20241022",
            "ollama": "llama3",
            "openai-compat": "gpt-4o-mini",
        }
        model = defaults.get(provider, "gpt-4o-mini")

    if not args.dry_run:
        # Validate: API key required for all providers except Ollama
        if provider != "ollama" and not api_key:
            print(f"Missing LLM_API_KEY in .env (required for provider '{provider}')")
            print("See .env.example for configuration options.")
            sys.exit(1)

        init_llm(provider, api_key, base_url, model)

    conn = init_db(db_path)

    try:
        if args.reprocess:
            reprocess_bookmarks(conn, limit=args.limit, dry_run=args.dry_run)
        elif args.retry_failed:
            retry_failed(conn, limit=args.retry_limit)
        elif args.import_file:
            bookmarks = load_bookmarks_json(args.import_file)
            import_bookmarks(conn, bookmarks,
                             dry_run=args.dry_run, limit=args.limit, delay=args.delay)
    except KeyboardInterrupt:
        print("\nInterrupted. Data committed up to last complete bookmark.")
    finally:
        conn.close()


if __name__ == "__main__":
    main()
