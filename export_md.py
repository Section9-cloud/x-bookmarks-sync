#!/usr/bin/env python3
"""
Export bookmarks from SQLite to organized Markdown files.

Creates a browsable folder structure — useful for AI agents or any tool
that reads files, and far more efficient than scraping x.com.

Output structure:
    bookmarks/
        INDEX.md              # Master index: stats + all bookmarks by tag
        tags/
            ai.md             # All bookmarks tagged "ai"
            crypto.md         # All bookmarks tagged "crypto"
            ...
        tweets/
            {tweet_id}.md     # Individual bookmark files (full detail)

Usage:
    python export_md.py                    # Export to ./bookmarks/
    python export_md.py --out ~/bookmarks  # Custom output dir
    python export_md.py --db path/to/db    # Custom DB path
"""

import json
import re
import sqlite3
import sys
from datetime import datetime
from pathlib import Path

from config import SCRIPT_DIR, get_cutoff_date, get_db_path

CUTOFF_DATE = get_cutoff_date()


def load_bookmarks(db_path: str) -> list[dict]:
    conn = sqlite3.connect(db_path, timeout=10)
    conn.row_factory = sqlite3.Row
    try:
        rows = conn.execute(
            "SELECT * FROM bookmarks WHERE bookmarked_at >= ? OR bookmarked_at IS NULL "
            "ORDER BY bookmarked_at DESC NULLS LAST",
            (CUTOFF_DATE,),
        ).fetchall()
        bookmarks = []
        for r in rows:
            b = dict(r)
            b["tags"] = json.loads(b["tags"]) if b["tags"] else []
            bookmarks.append(b)
        return bookmarks
    finally:
        conn.close()


def safe_filename(s: str) -> str:
    """Sanitize a string for use as a filename."""
    return re.sub(r'[^\w\-]', '_', s).strip('_')


def generate_tweet_md(b: dict) -> str:
    """Generate a full Markdown file for a single bookmark (inspired by save_tweet.py)."""
    tags_str = ", ".join(b["tags"]) if b["tags"] else "none"
    date_str = b["bookmarked_at"] or "Unknown"
    tweet_url = f"https://x.com/{b['author_handle']}/status/{b['tweet_id']}"

    md = f"""# @{b['author_handle']}: {_first_line(b['tweet_text'], 80)}

## Metadata
- **Author**: {b['author_name'] or b['author_handle']} (@{b['author_handle']})
- **Date**: {date_str}
- **Tweet ID**: {b['tweet_id']}
- **Link**: [{tweet_url}]({tweet_url})
- **Tags**: {tags_str}

## Content

{b['tweet_text']}
"""

    if b.get("article_title") or b.get("article_text") or b.get("linked_url"):
        md += "\n## Linked Article\n"

    if b.get("article_title"):
        md += f"\n**{b['article_title']}**\n"

    if b.get("linked_url"):
        md += f"\n- URL: [{b['linked_url']}]({b['linked_url']})\n"

    if b.get("article_text"):
        md += f"\n{b['article_text']}\n"

    if b.get("summary"):
        md += f"\n## Summary\n\n{b['summary']}\n"

    md += f"\n---\n*Exported {datetime.now().strftime('%Y-%m-%d %H:%M')} from X-dex*\n"
    return md


def generate_tag_md(tag: str, bookmarks: list[dict]) -> str:
    """Generate a tag index Markdown file listing all bookmarks with that tag."""
    md = f"# Tag: {tag} ({len(bookmarks)} bookmarks)\n\n"

    for b in bookmarks:
        date_str = b["bookmarked_at"][:10] if b["bookmarked_at"] else "????"
        first_line = _first_line(b["tweet_text"], 100)
        tweet_url = f"https://x.com/{b['author_handle']}/status/{b['tweet_id']}"
        local_path = f"../tweets/{b['tweet_id']}.md"

        md += f"### @{b['author_handle']} ({date_str})\n"
        md += f"{first_line}\n"
        if b.get("summary"):
            md += f"> {b['summary']}\n"
        md += f"- [Local file]({local_path}) | [View on X]({tweet_url})\n\n"

    return md


def generate_index_md(bookmarks: list[dict], tag_counts: dict[str, int]) -> str:
    """Generate the master INDEX.md with stats and full tag listing."""
    total = len(bookmarks)
    with_summary = sum(1 for b in bookmarks if b.get("summary"))
    authors = len(set(b["author_handle"] for b in bookmarks))

    # Date range
    dates = [b["bookmarked_at"] for b in bookmarks if b.get("bookmarked_at")]
    date_range = f"{min(dates)[:10]} to {max(dates)[:10]}" if dates else "unknown"

    md = f"""# X Bookmarks Index

## Stats
- **Total bookmarks**: {total}
- **With summaries**: {with_summary}
- **Unique authors**: {authors}
- **Unique tags**: {len(tag_counts)}
- **Date range**: {date_range}
- **Last export**: {datetime.now().strftime('%Y-%m-%d %H:%M')}

## How to browse
- Browse by tag: read `tags/<tag-name>.md` for a list of bookmarks with that tag
- Read full bookmark: read `tweets/<tweet_id>.md` for full content + summary
- Search: grep across `tweets/` folder for keywords

## Tags (by count)

| Tag | Count | File |
|-----|-------|------|
"""

    for tag, count in sorted(tag_counts.items(), key=lambda x: -x[1]):
        safe = safe_filename(tag)
        md += f"| {tag} | {count} | [tags/{safe}.md](tags/{safe}.md) |\n"

    md += f"\n## Top Authors\n\n"
    author_counts: dict[str, int] = {}
    for b in bookmarks:
        h = b["author_handle"]
        author_counts[h] = author_counts.get(h, 0) + 1

    md += "| Author | Bookmarks |\n|--------|----------|\n"
    for author, cnt in sorted(author_counts.items(), key=lambda x: -x[1])[:25]:
        md += f"| @{author} | {cnt} |\n"

    md += f"\n## Recent Bookmarks (latest 30)\n\n"
    for b in bookmarks[:30]:
        date_str = b["bookmarked_at"][:10] if b["bookmarked_at"] else "????"
        first_line = _first_line(b["tweet_text"], 90)
        tags_str = ", ".join(b["tags"][:5]) if b["tags"] else ""
        md += f"- **@{b['author_handle']}** ({date_str}): {first_line}"
        if tags_str:
            md += f" `[{tags_str}]`"
        md += f" — [full](tweets/{b['tweet_id']}.md)\n"

    return md


def _first_line(text: str, max_len: int = 80) -> str:
    """Extract the first line/sentence, truncated to max_len."""
    line = text.split("\n")[0].strip()
    if len(line) > max_len:
        line = line[:max_len - 3] + "..."
    return line


def _extract_domain(url: str | None) -> str | None:
    """Extract domain from URL for linking patterns."""
    if not url:
        return None
    try:
        from urllib.parse import urlparse
        parsed = urlparse(url)
        return parsed.netloc if parsed.netloc else None
    except Exception:
        return None


def generate_summary_report(conn: sqlite3.Connection, output_dir: Path) -> str:
    """Generate a summary report with top topics, authors, domains, and activity.
    
    Args:
        conn: SQLite connection to the bookmarks database.
        output_dir: Directory to write REPORT.md
    """
    conn.row_factory = sqlite3.Row

    # Overview stats
    total = conn.execute("SELECT COUNT(*) FROM bookmarks").fetchone()[0]
    with_summary = conn.execute(
        "SELECT COUNT(*) FROM bookmarks WHERE summary IS NOT NULL AND summary != ''"
    ).fetchone()[0]
    
    # Date range
    date_range_row = conn.execute(
        "SELECT MIN(bookmarked_at), MAX(bookmarked_at) FROM bookmarks WHERE bookmarked_at IS NOT NULL"
    ).fetchone()
    date_range = f"{date_range_row[0][:10]} to {date_range_row[1][:10]}" if date_range_row[0] else "unknown"
    
    # Unique authors
    unique_authors = conn.execute("SELECT COUNT(DISTINCT author_handle) FROM bookmarks").fetchone()[0]

    # Top 15 Topics (tags)
    # Need to parse the JSON tags column
    tag_rows = conn.execute(
        "SELECT tags FROM bookmarks WHERE tags IS NOT NULL AND tags != '[]'"
    ).fetchall()
    tag_counts: dict[str, int] = {}
    for row in tag_rows:
        try:
            tags = json.loads(row[0]) if isinstance(row[0], str) else []
            for tag in tags:
                tag_counts[tag] = tag_counts.get(tag, 0) + 1
        except (json.JSONDecodeError, TypeError):
            continue
    
    top_tags = sorted(tag_counts.items(), key=lambda x: -x[1])[:15]

    # Top 10 Authors with their top tags
    author_rows = conn.execute(
        "SELECT author_handle, tags FROM bookmarks"
    ).fetchall()
    author_data: dict[str, dict] = {}
    for row in author_rows:
        handle = row[0]
        if handle not in author_data:
            author_data[handle] = {"count": 0, "tags": {}}
        author_data[handle]["count"] += 1
        try:
            tags = json.loads(row[1]) if row[1] and isinstance(row[1], str) else []
            for tag in tags:
                author_data[handle]["tags"][tag] = author_data[handle]["tags"].get(tag, 0) + 1
        except (json.JSONDecodeError, TypeError):
            continue
    
    top_authors = []
    for handle, data in sorted(author_data.items(), key=lambda x: -x[1]["count"])[:10]:
        top_author_tags = sorted(data["tags"].items(), key=lambda x: -x[1])[:3]
        top_authors.append({
            "handle": handle,
            "count": data["count"],
            "top_tags": [t[0] for t in top_author_tags]
        })

    # Monthly activity — single query, aggregate in Python
    monthly_raw = conn.execute(
        "SELECT substr(bookmarked_at, 1, 7) as month, tags "
        "FROM bookmarks WHERE bookmarked_at IS NOT NULL "
        "ORDER BY month DESC"
    ).fetchall()
    monthly_agg: dict[str, dict] = {}  # month -> {count, tags: {tag: count}}
    for row in monthly_raw:
        month = row[0]
        if month not in monthly_agg:
            monthly_agg[month] = {"count": 0, "tags": {}}
        monthly_agg[month]["count"] += 1
        try:
            tags = json.loads(row[1]) if row[1] and isinstance(row[1], str) else []
            for t in tags:
                monthly_agg[month]["tags"][t] = monthly_agg[month]["tags"].get(t, 0) + 1
        except (json.JSONDecodeError, TypeError):
            continue
    monthly_data = []
    for month in sorted(monthly_agg.keys(), reverse=True):
        data = monthly_agg[month]
        top_month_tag = max(data["tags"].items(), key=lambda x: x[1])[0] if data["tags"] else "-"
        monthly_data.append({"month": month, "count": data["count"], "top_tag": top_month_tag})

    # Top linked domains
    domain_rows = conn.execute(
        "SELECT linked_url FROM bookmarks WHERE linked_url IS NOT NULL AND linked_url != ''"
    ).fetchall()
    domain_counts: dict[str, int] = {}
    for row in domain_rows:
        domain = _extract_domain(row[0])
        if domain:
            domain_counts[domain] = domain_counts.get(domain, 0) + 1
    
    top_domains = sorted(domain_counts.items(), key=lambda x: -x[1])[:10]

    # Generate markdown
    summary_pct = (with_summary / total * 100) if total > 0 else 0
    
    md = f"""# Bookmark Collection Report
Generated: {datetime.now().strftime('%Y-%m-%d')}

## Overview
- **Total bookmarks**: {total}
- **Date range**: {date_range}
- **Unique authors**: {unique_authors}
- **With summaries**: {with_summary} ({summary_pct:.1f}%)

## Top 15 Topics
| Tag | Count | % |
|-----|-------|---|
"""
    for tag, count in top_tags:
        pct = (count / total * 100) if total > 0 else 0
        md += f"| {tag} | {count} | {pct:.1f}% |\n"

    md += """
## Top 10 Authors
| Author | Bookmarks | Top Tags |
|--------|-----------|----------|
"""
    for author in top_authors:
        tags_str = ", ".join(author["top_tags"]) if author["top_tags"] else "-"
        md += f"| @{author['handle']} | {author['count']} | {tags_str} |\n"

    md += """
## Monthly Activity
| Month | Bookmarks | Top Tag |
|-------|-----------|---------|
"""
    for m in monthly_data:
        md += f"| {m['month']} | {m['count']} | {m['top_tag']} |\n"

    md += """
## Top Linked Domains
| Domain | Links |
|--------|-------|
"""
    for domain, count in top_domains:
        md += f"| {domain} | {count} |\n"

    # Write the report
    output_dir.mkdir(parents=True, exist_ok=True)
    report_path = output_dir / "REPORT.md"
    report_path.write_text(md, encoding="utf-8")
    
    return str(report_path)


def export(db_path: str, out_dir: Path):
    print(f"[*] Loading bookmarks from {db_path}...")
    bookmarks = load_bookmarks(db_path)
    print(f"[+] Loaded {len(bookmarks)} bookmarks")

    # Create output dirs
    tweets_dir = out_dir / "tweets"
    tags_dir = out_dir / "tags"
    tweets_dir.mkdir(parents=True, exist_ok=True)
    tags_dir.mkdir(parents=True, exist_ok=True)

    # Build tag -> bookmarks mapping
    tag_map: dict[str, list[dict]] = {}
    for b in bookmarks:
        for tag in b["tags"]:
            tag_map.setdefault(tag, []).append(b)

    tag_counts = {tag: len(bks) for tag, bks in tag_map.items()}

    # 1. Write individual tweet files
    print(f"[*] Writing {len(bookmarks)} tweet files...")
    for b in bookmarks:
        md = generate_tweet_md(b)
        path = tweets_dir / f"{b['tweet_id']}.md"
        path.write_text(md, encoding="utf-8")

    # 2. Write tag index files
    print(f"[*] Writing {len(tag_map)} tag files...")
    for tag, bks in tag_map.items():
        md = generate_tag_md(tag, bks)
        path = tags_dir / f"{safe_filename(tag)}.md"
        path.write_text(md, encoding="utf-8")

    # 3. Write master INDEX.md
    print(f"[*] Writing INDEX.md...")
    index_md = generate_index_md(bookmarks, tag_counts)
    (out_dir / "INDEX.md").write_text(index_md, encoding="utf-8")

    # Stats
    total_files = len(bookmarks) + len(tag_map) + 1
    total_size = sum(f.stat().st_size for f in out_dir.rglob("*.md"))
    print(f"\n[OK] Export complete:")
    print(f"     {len(bookmarks)} tweet files in tweets/")
    print(f"     {len(tag_map)} tag files in tags/")
    print(f"     1 INDEX.md")
    print(f"     {total_files} files total, {total_size / 1024:.0f} KB")
    print(f"     Output: {out_dir}")


def main():
    import argparse
    parser = argparse.ArgumentParser(description="Export bookmarks to Markdown")
    parser.add_argument("--db", default=None, help="Path to SQLite database")
    parser.add_argument("--out", default=None,
                        help="Output directory (default: ./bookmarks/)")
    parser.add_argument("--summary-report", action="store_true",
                        help="Generate a summary report (REPORT.md) only")
    args = parser.parse_args()

    db_path = get_db_path(args.db)
    if not Path(db_path).exists():
        print(f"Database not found: {db_path}")
        sys.exit(1)

    out_dir = Path(args.out) if args.out else SCRIPT_DIR / "bookmarks"
    
    if args.summary_report:
        print(f"[*] Generating summary report from {db_path}...")
        conn = sqlite3.connect(db_path, timeout=10)
        try:
            report_path = generate_summary_report(conn, out_dir)
            print(f"[+] Summary report written to {report_path}")
        finally:
            conn.close()
    else:
        export(db_path, out_dir)


if __name__ == "__main__":
    main()
