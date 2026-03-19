"""Tests for BookmarkDB query methods using the seeded_db fixture."""

import json
import sqlite3
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from bookmarks_sync import init_db
from query import BookmarkDB


def _create_file_db(seeded_conn: sqlite3.Connection, tmp_path: Path) -> str:
    """
    Copy seeded in-memory DB to a temp file so BookmarkDB (which opens its
    own connection via file path) can read it.
    """
    db_path = str(tmp_path / "test_bookmarks.db")
    file_conn = sqlite3.connect(db_path)
    seeded_conn.backup(file_conn)
    file_conn.close()
    return db_path


class TestQueryByTag:

    def test_returns_matching_bookmarks(self, seeded_db, tmp_path):
        db_path = _create_file_db(seeded_db, tmp_path)
        db = BookmarkDB(db_path)
        results = db.query_by_tag("ai")
        # seeded_db has 3 bookmarks tagged "ai": IDs ...001, ...004, ...005
        assert len(results) == 3
        handles = {b.author_handle for b in results}
        assert "alice_fake" in handles
        assert "dave_fake" in handles

    def test_returns_empty_for_nonexistent_tag(self, seeded_db, tmp_path):
        db_path = _create_file_db(seeded_db, tmp_path)
        db = BookmarkDB(db_path)
        results = db.query_by_tag("nonexistent_tag_xyz")
        assert results == []

    def test_query_by_tag_with_limit(self, seeded_db, tmp_path):
        db_path = _create_file_db(seeded_db, tmp_path)
        db = BookmarkDB(db_path)
        # "ai" tag has 3 bookmarks, test limit=2
        results = db.query_by_tag("ai", limit=2)
        assert len(results) == 2
        # Test with offset
        results_with_offset = db.query_by_tag("ai", limit=2, offset=1)
        assert len(results_with_offset) == 2
        # Test with limit exceeding total (should return all 3)
        results_no_limit_needed = db.query_by_tag("ai", limit=10)
        assert len(results_no_limit_needed) == 3
        # Test without limit (backwards compatibility)
        results_no_limit = db.query_by_tag("ai")
        assert len(results_no_limit) == 3


class TestSearchSummary:

    def test_finds_by_summary_text(self, seeded_db, tmp_path):
        db_path = _create_file_db(seeded_db, tmp_path)
        db = BookmarkDB(db_path)
        results = db.search_summary("observability")
        assert len(results) == 1
        assert results[0].author_handle == "carol_fake"

    def test_finds_by_tweet_text(self, seeded_db, tmp_path):
        db_path = _create_file_db(seeded_db, tmp_path)
        db = BookmarkDB(db_path)
        results = db.search_summary("mixture-of-experts")
        assert len(results) == 1
        assert results[0].tweet_id == "1000000000000000004"

    def test_search_summary_with_limit(self, seeded_db, tmp_path):
        db_path = _create_file_db(seeded_db, tmp_path)
        db = BookmarkDB(db_path)
        # Search for "startup" which matches 1 bookmark (ID ...003)
        results = db.search_summary("startup")
        total_count = len(results)
        assert total_count == 1
        # Test with limit=2 (more than total, should return 1)
        results_limited = db.search_summary("startup", limit=2)
        assert len(results_limited) == 1
        # Test with offset=1 (skips the only result, returns 0)
        results_with_offset = db.search_summary("startup", limit=1, offset=1)
        assert len(results_with_offset) == 0
        # Test with limit exceeding total
        results_exceed = db.search_summary("startup", limit=100)
        assert len(results_exceed) == total_count
        # Test without limit (backwards compatibility)
        results_no_limit = db.search_summary("startup")
        assert len(results_no_limit) == total_count


class TestRecent:

    def test_returns_exact_limit(self, seeded_db, tmp_path):
        db_path = _create_file_db(seeded_db, tmp_path)
        db = BookmarkDB(db_path)
        results = db.recent(2)
        assert len(results) == 2

    def test_returns_all_when_limit_exceeds_count(self, seeded_db, tmp_path):
        db_path = _create_file_db(seeded_db, tmp_path)
        db = BookmarkDB(db_path)
        results = db.recent(100)
        assert len(results) == 5


class TestStats:

    def test_correct_counts(self, seeded_db, tmp_path):
        db_path = _create_file_db(seeded_db, tmp_path)
        db = BookmarkDB(db_path)
        s = db.stats()
        assert s["total_bookmarks"] == 5
        assert s["with_summary"] == 5
        # 3 of 5 bookmarks have linked_url
        assert s["with_linked_url"] == 3
        assert s["fetch_failed"] == 0
        assert isinstance(s["top_tags"], dict)
        # "ai" appears in 3 bookmarks
        assert s["top_tags"].get("ai") == 3


class TestListTags:

    def test_returns_all_tags_with_counts(self, seeded_db, tmp_path):
        db_path = _create_file_db(seeded_db, tmp_path)
        db = BookmarkDB(db_path)
        tags = db.list_tags()
        tag_dict = {t["tag"]: t["count"] for t in tags}
        assert tag_dict["ai"] == 3
        assert tag_dict["research"] == 2
        assert tag_dict["startup"] == 2
        assert tag_dict["robotics"] == 1
        assert tag_dict["microservices"] == 1
        # Total unique tags across all 5 bookmarks:
        # ai, robotics, research, architecture, microservices,
        # startup, observability, devops, transformers, ux = 10
        assert len(tags) == 10


class TestExportCSV:

    def test_csv_export_header_row(self, seeded_db, tmp_path):
        db_path = _create_file_db(seeded_db, tmp_path)
        db = BookmarkDB(db_path)
        csv_content = db.export_csv()
        lines = csv_content.strip().split("\n")
        # First line should be header
        header = lines[0]
        assert "tweet_id" in header
        assert "author_handle" in header
        assert "tags" in header
        # Should have 5 data rows (5 bookmarks in seeded DB)
        assert len(lines) == 6

    def test_csv_export_with_tag_filter(self, seeded_db, tmp_path):
        db_path = _create_file_db(seeded_db, tmp_path)
        db = BookmarkDB(db_path)
        # Query by tag "ai" which has 3 bookmarks
        results = db.query_by_tag("ai")
        # Convert to CSV manually (simulating CLI behavior)
        import io
        import csv as csv_module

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
        output = io.StringIO()
        writer = csv_module.DictWriter(output, fieldnames=fieldnames, quoting=csv_module.QUOTE_ALL)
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
        csv_content = output.getvalue()
        lines = csv_content.strip().split("\n")
        # Header + 3 results for "ai" tag
        assert len(lines) == 4
        # Tags should be pipe-separated in output
        for line in lines[1:]:
            assert "ai" in line


class TestQueryByAuthor:

    def test_returns_matching_bookmarks(self, seeded_db, tmp_path):
        db_path = _create_file_db(seeded_db, tmp_path)
        db = BookmarkDB(db_path)
        results = db.query_by_author("alice_fake")
        # seeded_db has 2 bookmarks from alice_fake: IDs ...001, ...004
        assert len(results) == 2
        handles = {b.author_handle for b in results}
        assert handles == {"alice_fake"}

    def test_returns_empty_for_nonexistent_author(self, seeded_db, tmp_path):
        db_path = _create_file_db(seeded_db, tmp_path)
        db = BookmarkDB(db_path)
        results = db.query_by_author("nonexistent_author_xyz")
        assert results == []

    def test_case_insensitive(self, seeded_db, tmp_path):
        db_path = _create_file_db(seeded_db, tmp_path)
        db = BookmarkDB(db_path)
        # Same result for lowercase and uppercase
        results_lower = db.query_by_author("alice_fake")
        results_upper = db.query_by_author("ALICE_FAKE")
        results_at = db.query_by_author("@alice_fake")
        assert len(results_lower) == 2
        assert len(results_upper) == 2
        assert len(results_at) == 2

    def test_query_by_author_with_limit(self, seeded_db, tmp_path):
        db_path = _create_file_db(seeded_db, tmp_path)
        db = BookmarkDB(db_path)
        # "alice_fake" has 2 bookmarks, test limit=1
        results = db.query_by_author("alice_fake", limit=1)
        assert len(results) == 1
        # Test with limit exceeding total (should return all 2)
        results_all = db.query_by_author("alice_fake", limit=10)
        assert len(results_all) == 2


class TestListAuthors:

    def test_returns_all_authors_with_counts(self, seeded_db, tmp_path):
        db_path = _create_file_db(seeded_db, tmp_path)
        db = BookmarkDB(db_path)
        authors = db.list_authors()
        # 4 unique authors in seeded DB
        assert len(authors) == 4
        # Sorted by count descending
        assert authors[0]["author_handle"] == "alice_fake"
        assert authors[0]["count"] == 2
        # Check all authors are present
        handles = {a["author_handle"] for a in authors}
        assert handles == {"alice_fake", "bob_fake", "carol_fake", "dave_fake"}

    def test_counts_match_expected(self, seeded_db, tmp_path):
        db_path = _create_file_db(seeded_db, tmp_path)
        db = BookmarkDB(db_path)
        authors = db.list_authors()
        author_dict = {a["author_handle"]: a["count"] for a in authors}
        assert author_dict["alice_fake"] == 2
        assert author_dict["bob_fake"] == 1
        assert author_dict["carol_fake"] == 1
        assert author_dict["dave_fake"] == 1
