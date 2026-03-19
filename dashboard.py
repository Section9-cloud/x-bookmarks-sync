#!/usr/bin/env python3
"""
Bookmarks Dashboard — lightweight web server.

Usage:
    python dashboard.py              # http://localhost:8501
    python dashboard.py --port 8888  # custom port
    python dashboard.py --db path/to/bookmarks.db
"""

import json
import os
import sqlite3
import sys
import webbrowser
from http.server import HTTPServer, SimpleHTTPRequestHandler
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from config import SCRIPT_DIR, get_cutoff_date, get_db_path

from insights import topic_clusters, author_affinity, interest_timeline

CUTOFF_DATE = get_cutoff_date()

# Cache FTS5 availability per db_path (checked once, not per-request)
_fts5_cache: dict[str, bool] = {}


def _has_fts5(db_path: str) -> bool:
    """Check if FTS5 table exists, caching the result."""
    if db_path not in _fts5_cache:
        try:
            conn = sqlite3.connect(db_path, timeout=10)
            conn.execute(
                "SELECT rowid FROM bookmarks_fts LIMIT 1"
            ).fetchall()
            conn.close()
            _fts5_cache[db_path] = True
        except Exception:
            _fts5_cache[db_path] = False
    return _fts5_cache[db_path]


def query_db(db_path: str, sql: str, params: tuple = ()) -> list[dict]:
    conn = sqlite3.connect(db_path, timeout=10)
    conn.row_factory = sqlite3.Row
    try:
        rows = conn.execute(sql, params).fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()


def api_stats(db_path: str) -> dict:
    conn = sqlite3.connect(db_path, timeout=10)
    conn.row_factory = sqlite3.Row
    _cutoff = CUTOFF_DATE
    try:
        total = conn.execute(
            "SELECT COUNT(*) c FROM bookmarks WHERE bookmarked_at >= ? OR bookmarked_at IS NULL",
            (_cutoff,),
        ).fetchone()["c"]
        with_summary = conn.execute(
            "SELECT COUNT(*) c FROM bookmarks "
            "WHERE (bookmarked_at >= ? OR bookmarked_at IS NULL) AND summary IS NOT NULL",
            (_cutoff,),
        ).fetchone()["c"]
        failed = conn.execute(
            "SELECT COUNT(*) c FROM bookmarks "
            "WHERE (bookmarked_at >= ? OR bookmarked_at IS NULL) AND fetch_failed = 1",
            (_cutoff,),
        ).fetchone()["c"]

        # All tags with counts
        tag_rows = conn.execute(
            "SELECT value as tag, COUNT(*) as cnt "
            "FROM bookmarks, json_each(tags) "
            "WHERE bookmarked_at >= ? OR bookmarked_at IS NULL "
            "GROUP BY value ORDER BY cnt DESC",
            (_cutoff,),
        ).fetchall()
        tags = [{"tag": r["tag"], "count": r["cnt"]} for r in tag_rows]

        # Top authors
        author_rows = conn.execute(
            "SELECT author_handle, author_name, COUNT(*) as cnt "
            "FROM bookmarks WHERE bookmarked_at >= ? OR bookmarked_at IS NULL "
            "GROUP BY author_handle "
            "ORDER BY cnt DESC LIMIT 20",
            (_cutoff,),
        ).fetchall()
        authors = [dict(r) for r in author_rows]

        # Bookmarks over time (by month)
        time_rows = conn.execute(
            "SELECT substr(bookmarked_at, 1, 7) as month, COUNT(*) as cnt "
            "FROM bookmarks WHERE bookmarked_at IS NOT NULL AND bookmarked_at >= ? "
            "GROUP BY month ORDER BY month",
            (_cutoff,),
        ).fetchall()
        timeline = [dict(r) for r in time_rows]

        # Calculate date-based stats (using same cutoff filter as other queries)
        date_stats = conn.execute(
            """
            SELECT
                MIN(bookmarked_at) as oldest,
                MAX(bookmarked_at) as newest,
                julianday(MAX(bookmarked_at)) - julianday(MIN(bookmarked_at)) as days_active
            FROM bookmarks
            WHERE bookmarked_at IS NOT NULL AND (bookmarked_at >= ? OR bookmarked_at IS NULL)
            """,
            (_cutoff,),
        ).fetchone()

        oldest_bookmark = date_stats["oldest"][:10] if date_stats and date_stats["oldest"] else None
        newest_bookmark = date_stats["newest"][:10] if date_stats and date_stats["newest"] else None
        days_active = int(date_stats["days_active"]) if date_stats and date_stats["days_active"] else 0

        # Calculate avg bookmarks per day
        avg_bookmarks_per_day = round(total / days_active, 2) if days_active > 0 else 0.0

        # Extract domains from linked_url
        url_rows = conn.execute(
            "SELECT linked_url FROM bookmarks WHERE linked_url IS NOT NULL"
        ).fetchall()

        domain_counts = {}
        for row in url_rows:
            url = row["linked_url"]
            if url:
                try:
                    domain = urlparse(url).netloc
                    if domain:
                        domain_counts[domain] = domain_counts.get(domain, 0) + 1
                except Exception:
                    pass

        unique_domains = len(domain_counts)
        top_domains = [
            {"domain": domain, "count": count}
            for domain, count in sorted(domain_counts.items(), key=lambda x: -x[1])[:10]
        ]

        # Calculate enrichment progress
        with_article = conn.execute(
            "SELECT COUNT(*) c FROM bookmarks "
            "WHERE (bookmarked_at >= ? OR bookmarked_at IS NULL) AND article_text IS NOT NULL",
            (_cutoff,),
        ).fetchone()["c"]
        
        pending = total - with_summary - failed
        completion_pct = round((with_summary / total) * 100, 1) if total > 0 else 0.0

        return {
            "total": total,
            "with_summary": with_summary,
            "fetch_failed": failed,
            "tags": tags,
            "authors": authors,
            "timeline": timeline,
            "avg_bookmarks_per_day": avg_bookmarks_per_day,
            "days_active": days_active,
            "newest_bookmark": newest_bookmark,
            "oldest_bookmark": oldest_bookmark,
            "unique_domains": unique_domains,
            "top_domains": top_domains,
            "enrichment": {
                "total": total,
                "with_summary": with_summary,
                "with_article": with_article,
                "fetch_failed": failed,
                "pending": pending,
                "completion_pct": completion_pct,
            },
        }
    finally:
        conn.close()


def api_bookmarks(db_path: str, tag: str | None = None,
                  search: str | None = None, author: str | None = None,
                  limit: int = 50, offset: int = 0) -> dict:
    conditions = ["(bookmarked_at >= ? OR bookmarked_at IS NULL)"]
    params = [CUTOFF_DATE]

    if tag:
        conditions.append(
            "EXISTS (SELECT 1 FROM json_each(tags) WHERE value = ?)"
        )
        params.append(tag.lower())

    if author:
        conditions.append("author_handle = ?")
        params.append(author)

    if search:
        like_condition = (
            "(summary LIKE ? OR tweet_text LIKE ? OR article_title LIKE ?)"
        )
        like_params = [f"%{search}%", f"%{search}%", f"%{search}%"]

        if _has_fts5(db_path):
            conditions.append(
                "rowid IN (SELECT rowid FROM bookmarks_fts WHERE bookmarks_fts MATCH ?)"
            )
            params.append(search)
        else:
            conditions.append(like_condition)
            params.extend(like_params)

    where = " AND ".join(conditions)

    count_sql = f"SELECT COUNT(*) c FROM bookmarks WHERE {where}"
    conn = sqlite3.connect(db_path, timeout=10)
    conn.row_factory = sqlite3.Row
    try:
        total = conn.execute(count_sql, tuple(params)).fetchone()["c"]
        rows = conn.execute(
            f"SELECT * FROM bookmarks WHERE {where} "
            f"ORDER BY bookmarked_at DESC NULLS LAST LIMIT ? OFFSET ?",
            (*params, limit, offset),
        ).fetchall()
        bookmarks = []
        for r in rows:
            b = dict(r)
            b["tags"] = json.loads(b["tags"]) if b["tags"] else []
            bookmarks.append(b)
        return {"total": total, "bookmarks": bookmarks}
    finally:
        conn.close()


def api_insights(db_path: str) -> dict:
    """Return insights data: clusters, author_affinity, interest_timeline."""
    clusters = topic_clusters(db_path)
    authors = author_affinity(db_path)
    timeline = interest_timeline(db_path)

    return {
        "clusters": clusters,
        "author_affinity": authors,
        "interest_timeline": timeline,
    }


class DashboardHandler(SimpleHTTPRequestHandler):
    db_path: str = ""

    def log_message(self, format, *args):
        # Quiet logging — only errors
        if args and str(args[0]).startswith("4"):
            super().log_message(format, *args)

    def _json_response(self, data: dict, status: int = 200):
        body = json.dumps(data, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        parsed = urlparse(self.path)
        path = parsed.path
        qs = parse_qs(parsed.query)

        if path == "/api/health":
            try:
                db_path = self.db_path
                db_exists = Path(db_path).exists()
                db_size_bytes = os.path.getsize(db_path) if db_exists else 0
                
                conn = sqlite3.connect(db_path, timeout=10)
                conn.row_factory = sqlite3.Row
                try:
                    bookmark_count = conn.execute("SELECT COUNT(*) c FROM bookmarks").fetchone()["c"]
                finally:
                    conn.close()
                
                self._json_response({
                    "status": "ok",
                    "db_exists": db_exists,
                    "db_size_bytes": db_size_bytes,
                    "bookmark_count": bookmark_count,
                })
            except Exception as e:
                self._json_response({"status": "error", "error": str(e)}, 500)

        elif path == "/api/stats":
            try:
                data = api_stats(self.db_path)
                self._json_response(data)
            except Exception as e:
                self._json_response({"error": str(e)}, 500)

        elif path == "/api/bookmarks":
            try:
                tag = qs.get("tag", [None])[0]
                search = qs.get("search", [None])[0]
                author = qs.get("author", [None])[0]
                limit = int(qs.get("limit", [50])[0])
                offset = int(qs.get("offset", [0])[0])
                data = api_bookmarks(self.db_path, tag, search, author, limit, offset)
                self._json_response(data)
            except Exception as e:
                self._json_response({"error": str(e)}, 500)

        elif path == "/api/insights":
            try:
                data = api_insights(self.db_path)
                self._json_response(data)
            except Exception as e:
                self._json_response({"error": str(e)}, 500)

        elif path.startswith("/md/"):
            # Serve local markdown file for a tweet
            tweet_id = path[4:].strip("/")
            # Sanitize: only digits allowed
            if not tweet_id.isdigit():
                self.send_error(400, "Invalid tweet ID")
                return
            md_path = SCRIPT_DIR / "bookmarks" / "tweets" / f"{tweet_id}.md"
            if not md_path.exists():
                self.send_error(404, "Markdown file not found. Run export_md.py first.")
                return
            try:
                md_content = md_path.read_text(encoding="utf-8")
                # Render as a simple styled HTML page
                html = self._render_md_page(tweet_id, md_content)
                body = html.encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            except Exception as e:
                self._json_response({"error": str(e)}, 500)

        elif path == "/" or path == "/index.html":
            html_path = SCRIPT_DIR / "dashboard.html"
            body = html_path.read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        else:
            self.send_error(404)

    @staticmethod
    def _render_md_page(tweet_id: str, md_content: str) -> str:
        """Convert markdown content to a simple styled HTML page."""
        import html as html_mod
        import re

        def process_inline(text: str) -> str:
            """Process inline markdown (bold, links, bare URLs) with proper escaping."""
            # First, extract markdown links and bare URLs, escape everything else
            parts = []
            pos = 0
            # Match markdown links [text](url) or bare URLs
            pattern = re.compile(
                r'(\[([^\]]+)\]\((https?://[^\)]+)\))'  # markdown link
                r'|(https?://[^\s\)]+)'                   # bare URL
                r'|(\*\*(.+?)\*\*)'                       # bold
            )
            for m in pattern.finditer(text):
                # Escape text before this match
                if m.start() > pos:
                    parts.append(html_mod.escape(text[pos:m.start()]))
                if m.group(2) and m.group(3):
                    # Markdown link: [text](url)
                    link_text = html_mod.escape(m.group(2))
                    link_url = html_mod.escape(m.group(3))
                    parts.append(
                        f'<a href="{link_url}" target="_blank" rel="noopener">{link_text}</a>'
                    )
                elif m.group(4):
                    # Bare URL
                    url = html_mod.escape(m.group(4))
                    parts.append(
                        f'<a href="{url}" target="_blank" rel="noopener">{url}</a>'
                    )
                elif m.group(6):
                    # Bold
                    parts.append(f'<strong>{html_mod.escape(m.group(6))}</strong>')
                pos = m.end()
            # Escape remaining text
            if pos < len(text):
                parts.append(html_mod.escape(text[pos:]))
            return "".join(parts)

        lines = md_content.split("\n")
        html_lines = []
        for line in lines:
            if line.startswith("## "):
                html_lines.append(f'<h2>{process_inline(line[3:])}</h2>')
            elif line.startswith("# "):
                html_lines.append(f'<h1>{process_inline(line[2:])}</h1>')
            elif line.strip() == "---":
                html_lines.append("<hr>")
            elif line.startswith("- "):
                html_lines.append(f"<li>{process_inline(line[2:])}</li>")
            elif line.strip() == "":
                html_lines.append("<br>")
            else:
                html_lines.append(f"<p>{process_inline(line)}</p>")
        body = "\n".join(html_lines)

        return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>Bookmark {tweet_id}</title>
<style>
  body {{
    font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, sans-serif;
    background: #0f1117; color: #e4e4e7; line-height: 1.7;
    max-width: 800px; margin: 0 auto; padding: 32px 24px;
  }}
  a {{ color: #3b82f6; text-decoration: none; }}
  a:hover {{ text-decoration: underline; }}
  h1 {{ font-size: 22px; margin-bottom: 16px; color: #fff; }}
  h2 {{ font-size: 17px; color: #9ca3af; margin-top: 24px; margin-bottom: 8px;
        text-transform: uppercase; letter-spacing: 0.5px; }}
  p {{ margin: 2px 0; }}
  li {{ margin-left: 20px; color: #93c5fd; }}
  strong {{ color: #e4e4e7; }}
  hr {{ border: none; border-top: 1px solid #2a2d3a; margin: 24px 0; }}
  .back {{ display: inline-block; margin-bottom: 20px; color: #3b82f6;
           font-size: 14px; }}
  .back:hover {{ text-decoration: underline; }}
</style>
</head>
<body>
  <a class="back" href="/">&larr; Back to Dashboard</a>
  {body}
</body>
</html>"""


def main():
    import argparse
    parser = argparse.ArgumentParser(description="Bookmarks Dashboard")
    parser.add_argument("--port", type=int, default=8501)
    parser.add_argument("--db", default=None)
    parser.add_argument("--no-open", action="store_true",
                        help="Don't auto-open browser")
    args = parser.parse_args()

    db_path = get_db_path(args.db)
    if not Path(db_path).exists():
        print(f"Database not found: {db_path}")
        sys.exit(1)

    DashboardHandler.db_path = db_path

    server = HTTPServer(("127.0.0.1", args.port), DashboardHandler)
    url = f"http://localhost:{args.port}"
    print(f"Dashboard: {url}")
    print(f"Database:  {db_path}")
    print("Press Ctrl+C to stop.\n")

    if not args.no_open:
        webbrowser.open(url)

    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nStopped.")
        server.server_close()


if __name__ == "__main__":
    main()
