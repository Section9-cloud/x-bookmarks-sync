#!/usr/bin/env python3
"""
Query helpers for the X-dex database.

Usage as module:
    from query import BookmarkDB
    db = BookmarkDB("bookmarks.db")
    results = db.query_by_tag("ai")
    results = db.search_summary("large language model")
    results = db.recent(20)
    stats = db.stats()

Usage from CLI:
    python query.py --tag ai
    python query.py --search "large language model"
    python query.py --recent 20
    python query.py --stats
    python query.py --tags-list
    python query.py --export

    Add --json for structured JSON output (for programmatic use):
    python query.py --tag ai --json --limit 10
"""

import csv
import json
import sqlite3
import sys
from dataclasses import dataclass
from pathlib import Path

from config import get_cutoff_date, get_db_path

CUTOFF_DATE = get_cutoff_date()


@dataclass
class Bookmark:
    tweet_id: str
    author_handle: str
    author_name: str | None
    tweet_text: str
    linked_url: str | None
    article_title: str | None
    summary: str | None
    tags: list[str]
    bookmarked_at: str | None
    synced_at: str


class BookmarkDB:
    def __init__(self, db_path: str | Path):
        self.db_path = str(db_path)

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path, timeout=10)
        conn.row_factory = sqlite3.Row
        return conn

    def _row_to_bookmark(self, row: sqlite3.Row) -> Bookmark:
        return Bookmark(
            tweet_id=row["tweet_id"],
            author_handle=row["author_handle"],
            author_name=row["author_name"],
            tweet_text=row["tweet_text"],
            linked_url=row["linked_url"],
            article_title=row["article_title"],
            summary=row["summary"],
            tags=json.loads(row["tags"]) if row["tags"] else [],
            bookmarked_at=row["bookmarked_at"],
            synced_at=row["synced_at"],
        )

    def query_by_tag(self, tag: str, limit: int | None = None, offset: int = 0) -> list[Bookmark]:
        """Find bookmarks containing a specific tag."""
        conn = self._connect()
        try:
            if limit is not None:
                rows = conn.execute(
                    "SELECT * FROM bookmarks WHERE EXISTS "
                    "(SELECT 1 FROM json_each(tags) WHERE value = ?) "
                    "ORDER BY synced_at DESC LIMIT ? OFFSET ?",
                    (tag.lower(), limit, offset),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM bookmarks WHERE EXISTS "
                    "(SELECT 1 FROM json_each(tags) WHERE value = ?) "
                    "ORDER BY synced_at DESC",
                    (tag.lower(),),
                ).fetchall()
            return [self._row_to_bookmark(r) for r in rows]
        finally:
            conn.close()

    def search_summary(self, query: str, limit: int | None = None, offset: int = 0) -> list[Bookmark]:
        """Full-text search across summary, tweet_text, article_title, article_text."""
        conn = self._connect()
        try:
            # Try FTS5 first (ranked search)
            try:
                if limit is not None:
                    rows = conn.execute(
                        "SELECT b.* FROM bookmarks b "
                        "JOIN bookmarks_fts ON b.rowid = bookmarks_fts.rowid "
                        "WHERE bookmarks_fts MATCH ? "
                        "ORDER BY rank LIMIT ? OFFSET ?",
                        (query, limit, offset),
                    ).fetchall()
                else:
                    rows = conn.execute(
                        "SELECT b.* FROM bookmarks b "
                        "JOIN bookmarks_fts ON b.rowid = bookmarks_fts.rowid "
                        "WHERE bookmarks_fts MATCH ? "
                        "ORDER BY rank",
                        (query,),
                    ).fetchall()
            except Exception:
                # Fall back to LIKE if FTS table doesn't exist
                pattern = f"%{query}%"
                if limit is not None:
                    rows = conn.execute(
                        "SELECT * FROM bookmarks WHERE "
                        "summary LIKE ? OR tweet_text LIKE ? OR article_title LIKE ? "
                        "ORDER BY synced_at DESC LIMIT ? OFFSET ?",
                        (pattern, pattern, pattern, limit, offset),
                    ).fetchall()
                else:
                    rows = conn.execute(
                        "SELECT * FROM bookmarks WHERE "
                        "summary LIKE ? OR tweet_text LIKE ? OR article_title LIKE ? "
                        "ORDER BY synced_at DESC",
                        (pattern, pattern, pattern),
                    ).fetchall()
            return [self._row_to_bookmark(r) for r in rows]
        finally:
            conn.close()

    def recent(self, limit: int = 20) -> list[Bookmark]:
        """Get the N most recently synced bookmarks."""
        conn = self._connect()
        try:
            rows = conn.execute(
                "SELECT * FROM bookmarks ORDER BY synced_at DESC LIMIT ?",
                (limit,),
            ).fetchall()
            return [self._row_to_bookmark(r) for r in rows]
        finally:
            conn.close()

    def stats(self) -> dict:
        """Return summary statistics."""
        conn = self._connect()
        try:
            total = conn.execute("SELECT COUNT(*) FROM bookmarks").fetchone()[0]
            with_summary = conn.execute(
                "SELECT COUNT(*) FROM bookmarks WHERE summary IS NOT NULL"
            ).fetchone()[0]
            with_url = conn.execute(
                "SELECT COUNT(*) FROM bookmarks WHERE linked_url IS NOT NULL"
            ).fetchone()[0]
            failed = conn.execute(
                "SELECT COUNT(*) FROM bookmarks WHERE fetch_failed = 1"
            ).fetchone()[0]

            tag_rows = conn.execute(
                "SELECT value as tag, COUNT(*) as cnt "
                "FROM bookmarks, json_each(tags) "
                "GROUP BY value ORDER BY cnt DESC LIMIT 10"
            ).fetchall()
            top_tags = {r["tag"]: r["cnt"] for r in tag_rows}

            return {
                "total_bookmarks": total,
                "with_summary": with_summary,
                "with_linked_url": with_url,
                "fetch_failed": failed,
                "top_tags": top_tags,
            }
        finally:
            conn.close()

    def list_tags(self) -> list[dict]:
        """Return all tags with their counts."""
        conn = self._connect()
        try:
            rows = conn.execute(
                "SELECT value as tag, COUNT(*) as cnt "
                "FROM bookmarks, json_each(tags) "
                "GROUP BY value ORDER BY cnt DESC"
            ).fetchall()
            return [{"tag": r["tag"], "count": r["cnt"]} for r in rows]
        finally:
            conn.close()

    def query_by_author(self, handle: str, limit: int | None = None) -> list[Bookmark]:
        """Find bookmarks from a specific author handle (case-insensitive)."""
        # Strip leading @ if present
        handle = handle.lstrip("@")
        conn = self._connect()
        try:
            if limit is not None:
                rows = conn.execute(
                    "SELECT * FROM bookmarks WHERE LOWER(author_handle) = LOWER(?) "
                    "ORDER BY synced_at DESC LIMIT ?",
                    (handle, limit),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM bookmarks WHERE LOWER(author_handle) = LOWER(?) "
                    "ORDER BY synced_at DESC",
                    (handle,),
                ).fetchall()
            return [self._row_to_bookmark(r) for r in rows]
        finally:
            conn.close()

    def list_authors(self) -> list[dict]:
        """Return all authors with their bookmark counts, sorted by count desc."""
        conn = self._connect()
        try:
            rows = conn.execute(
                "SELECT author_handle, COUNT(*) as cnt "
                "FROM bookmarks "
                "GROUP BY LOWER(author_handle) "
                "ORDER BY cnt DESC"
            ).fetchall()
            return [{"author_handle": r["author_handle"], "count": r["cnt"]} for r in rows]
        finally:
            conn.close()

    def export_json(self) -> str:
        """Export all bookmarks as JSON."""
        conn = self._connect()
        try:
            rows = conn.execute(
                "SELECT * FROM bookmarks ORDER BY synced_at DESC"
            ).fetchall()
            bookmarks = [dict(r) for r in rows]
            for b in bookmarks:
                b["tags"] = json.loads(b["tags"]) if b["tags"] else []
            return json.dumps(bookmarks, indent=2)
        finally:
            conn.close()

    def export_csv(self, output_path: str | None = None) -> str:
        """Export all bookmarks as CSV. Returns CSV string if no path given, writes to file otherwise."""
        conn = self._connect()
        try:
            rows = conn.execute(
                "SELECT tweet_id, author_handle, author_name, tweet_text, "
                "linked_url, article_title, summary, tags, bookmarked_at, synced_at "
                "FROM bookmarks ORDER BY synced_at DESC"
            ).fetchall()
            fieldnames = [
                "tweet_id",
                "author_handle",
                "author_name",
                "tweet_text",
                "linked_url",
                "article_title",
                "summary",
                "tags",
                "bookmarked_at",
                "synced_at",
            ]
            import io

            output = io.StringIO()
            writer = csv.DictWriter(output, fieldnames=fieldnames, quoting=csv.QUOTE_ALL)
            writer.writeheader()
            for row in rows:
                record = dict(row)
                # Convert tags list to pipe-separated string
                tags_list = json.loads(record["tags"]) if record["tags"] else []
                record["tags"] = "|".join(tags_list)
                writer.writerow(record)
            csv_content = output.getvalue()
            if output_path:
                Path(output_path).write_text(csv_content, encoding="utf-8")
            return csv_content
        finally:
            conn.close()


def _bookmark_to_dict(b: Bookmark) -> dict:
    """Convert Bookmark dataclass to a JSON-serializable dict."""
    return {
        "tweet_id": b.tweet_id,
        "author_handle": b.author_handle,
        "author_name": b.author_name,
        "tweet_text": b.tweet_text,
        "linked_url": b.linked_url,
        "article_title": b.article_title,
        "summary": b.summary,
        "tags": b.tags,
        "bookmarked_at": b.bookmarked_at,
        "synced_at": b.synced_at,
    }


def _format_bookmark(b: Bookmark) -> str:
    lines = [
        f"@{b.author_handle}: {b.tweet_text[:120]}",
    ]
    if b.linked_url:
        lines.append(f"  URL: {b.linked_url}")
    if b.article_title:
        lines.append(f"  Title: {b.article_title}")
    if b.summary:
        lines.append(f"  Summary: {b.summary}")
    if b.tags:
        lines.append(f"  Tags: {', '.join(b.tags)}")
    return "\n".join(lines)


def main():
    import argparse

    parser = argparse.ArgumentParser(description="Query bookmark database")
    parser.add_argument("--db", default=None, help="Path to SQLite database")
    parser.add_argument("--tag", help="Find bookmarks with this tag")
    parser.add_argument("--search", help="Search summaries for this term")
    parser.add_argument("--recent", type=int, help="Show N most recent bookmarks")
    parser.add_argument("--stats", action="store_true", help="Show database statistics")
    parser.add_argument("--tags-list", action="store_true", help="List all tags with counts")
    parser.add_argument("--author", help="Find bookmarks from this author handle")
    parser.add_argument("--authors-list", action="store_true", help="List all authors with bookmark counts")
    parser.add_argument("--export", action="store_true", help="Export all as JSON")
    parser.add_argument("--csv", action="store_true", help="Export as CSV")
    parser.add_argument("--json", action="store_true", help="Output as JSON (for agents)")
    parser.add_argument("--limit", type=int, default=None, help="Limit number of results")
    args = parser.parse_args()

    db_path = get_db_path(args.db)

    if not Path(db_path).exists():
        print(f"Database not found: {db_path}")
        print("Run bookmarks_sync.py first to create it.")
        sys.exit(1)

    db = BookmarkDB(db_path)

    if args.tag:
        results = db.query_by_tag(args.tag, limit=args.limit)
        if args.json:
            print(json.dumps({
                "command": "tag",
                "query": args.tag,
                "count": len(results),
                "bookmarks": [_bookmark_to_dict(b) for b in results],
            }, ensure_ascii=False))
        else:
            print(f"Found {len(results)} bookmarks tagged '{args.tag}':\n")
            for b in results:
                print(_format_bookmark(b))
                print()

    elif args.search:
        results = db.search_summary(args.search, limit=args.limit)
        if args.json:
            print(json.dumps({
                "command": "search",
                "query": args.search,
                "count": len(results),
                "bookmarks": [_bookmark_to_dict(b) for b in results],
            }, ensure_ascii=False))
        else:
            print(f"Found {len(results)} bookmarks matching '{args.search}':\n")
            for b in results:
                print(_format_bookmark(b))
                print()

    elif args.recent:
        results = db.recent(args.recent)
        if args.json:
            print(json.dumps({
                "command": "recent",
                "limit": args.recent,
                "count": len(results),
                "bookmarks": [_bookmark_to_dict(b) for b in results],
            }, ensure_ascii=False))
        else:
            print(f"Last {len(results)} bookmarks:\n")
            for b in results:
                print(_format_bookmark(b))
                print()

    elif args.stats:
        s = db.stats()
        if args.json:
            print(json.dumps({"command": "stats", **s}, ensure_ascii=False))
        else:
            print(f"Total bookmarks:    {s['total_bookmarks']}")
            print(f"With summary:       {s['with_summary']}")
            print(f"With linked URL:    {s['with_linked_url']}")
            print(f"Fetch failed:       {s['fetch_failed']}")
            if s["top_tags"]:
                print(f"\nTop tags:")
                for tag, count in s["top_tags"].items():
                    print(f"  {tag}: {count}")

    elif args.tags_list:
        tags = db.list_tags()
        if args.json:
            print(json.dumps({
                "command": "tags_list",
                "count": len(tags),
                "tags": tags,
            }, ensure_ascii=False))
        else:
            print(f"All tags ({len(tags)}):\n")
            for t in tags:
                print(f"  {t['tag']}: {t['count']}")

    elif args.author:
        results = db.query_by_author(args.author, limit=args.limit)
        if args.json:
            print(json.dumps({
                "command": "author",
                "query": args.author,
                "count": len(results),
                "bookmarks": [_bookmark_to_dict(b) for b in results],
            }, ensure_ascii=False))
        else:
            print(f"Found {len(results)} bookmarks from '{args.author}':\n")
            for b in results:
                print(_format_bookmark(b))
                print()

    elif args.authors_list:
        authors = db.list_authors()
        if args.json:
            print(json.dumps({
                "command": "authors_list",
                "count": len(authors),
                "authors": authors,
            }, ensure_ascii=False))
        else:
            print(f"All authors ({len(authors)}):\n")
            for a in authors:
                print(f"  @{a['author_handle']}: {a['count']}")

    elif args.export:
        print(db.export_json())

    elif args.csv:
        # CSV export - can be combined with filters
        results = []
        if args.tag:
            results = db.query_by_tag(args.tag, limit=args.limit)
        elif args.search:
            results = db.search_summary(args.search, limit=args.limit)
        elif args.recent:
            results = db.recent(args.limit if args.limit else args.recent)
        else:
            # Export all as CSV
            print(db.export_csv())
            return
        # Convert results to CSV format
        fieldnames = [
            "tweet_id",
            "author_handle",
            "author_name",
            "tweet_text",
            "linked_url",
            "article_title",
            "summary",
            "tags",
            "bookmarked_at",
            "synced_at",
        ]
        import io

        output = io.StringIO()
        writer = csv.DictWriter(output, fieldnames=fieldnames, quoting=csv.QUOTE_ALL)
        writer.writeheader()
        for b in results:
            tags_str = "|".join(b.tags)
            writer.writerow({
                "tweet_id": b.tweet_id,
                "author_handle": b.author_handle,
                "author_name": b.author_name,
                "tweet_text": b.tweet_text,
                "linked_url": b.linked_url,
                "article_title": b.article_title,
                "summary": b.summary,
                "tags": tags_str,
                "bookmarked_at": b.bookmarked_at,
                "synced_at": b.synced_at,
            })
        print(output.getvalue())

    else:
        parser.print_help()


if __name__ == "__main__":
    main()
