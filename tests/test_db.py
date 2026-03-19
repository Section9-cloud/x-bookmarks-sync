"""Tests for database functions: init_db, bookmark_exists, insert/replace."""

import json
import sqlite3
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from bookmarks_sync import bookmark_exists, init_db
from dashboard import api_insights, api_stats


class TestInitDb:
    """Verify init_db creates the expected schema."""

    def test_creates_bookmarks_table(self, db_conn):
        tables = db_conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' ORDER BY name"
        ).fetchall()
        table_names = [r["name"] for r in tables]
        assert "bookmarks" in table_names

    def test_creates_meta_table(self, db_conn):
        tables = db_conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' ORDER BY name"
        ).fetchall()
        table_names = [r["name"] for r in tables]
        assert "meta" in table_names

    def test_creates_indexes(self, db_conn):
        indexes = db_conn.execute(
            "SELECT name FROM sqlite_master WHERE type='index' AND name LIKE 'idx_%'"
        ).fetchall()
        index_names = {r["name"] for r in indexes}
        assert "idx_tags" in index_names
        assert "idx_synced_at" in index_names
        assert "idx_author" in index_names


class TestBookmarkExists:
    """Verify bookmark_exists checks for tweet_id WITH a non-null summary."""

    def test_returns_false_for_missing_tweet(self, db_conn):
        assert bookmark_exists(db_conn, "nonexistent_id_000") is False

    def test_returns_true_after_insert_with_summary(self, db_conn):
        now = datetime.now(timezone.utc).isoformat()
        db_conn.execute(
            """INSERT INTO bookmarks
               (tweet_id, author_handle, tweet_text, summary, tags, synced_at)
               VALUES (?, ?, ?, ?, ?, ?)""",
            ("7777777777777777777", "tester_fake", "Test tweet.", "A summary.", "[]", now),
        )
        db_conn.commit()
        assert bookmark_exists(db_conn, "7777777777777777777") is True

    def test_returns_false_if_summary_is_null(self, db_conn):
        now = datetime.now(timezone.utc).isoformat()
        db_conn.execute(
            """INSERT INTO bookmarks
               (tweet_id, author_handle, tweet_text, summary, tags, synced_at)
               VALUES (?, ?, ?, ?, ?, ?)""",
            ("6666666666666666666", "tester_fake", "No summary.", None, "[]", now),
        )
        db_conn.commit()
        assert bookmark_exists(db_conn, "6666666666666666666") is False

    def test_insert_duplicate_replaces(self, db_conn):
        now = datetime.now(timezone.utc).isoformat()
        tweet_id = "5555555555555555555"

        # First insert
        db_conn.execute(
            """INSERT OR REPLACE INTO bookmarks
               (tweet_id, author_handle, tweet_text, summary, tags, synced_at)
               VALUES (?, ?, ?, ?, ?, ?)""",
            (tweet_id, "tester_fake", "Original text.", "Old summary.", "[]", now),
        )
        db_conn.commit()

        # Replace with updated summary
        db_conn.execute(
            """INSERT OR REPLACE INTO bookmarks
               (tweet_id, author_handle, tweet_text, summary, tags, synced_at)
               VALUES (?, ?, ?, ?, ?, ?)""",
            (tweet_id, "tester_fake", "Updated text.", "New summary.", "[]", now),
        )
        db_conn.commit()

        row = db_conn.execute(
            "SELECT summary, tweet_text FROM bookmarks WHERE tweet_id = ?",
            (tweet_id,),
        ).fetchone()
        assert row["summary"] == "New summary."
        assert row["tweet_text"] == "Updated text."

        # Only one row for this tweet_id
        count = db_conn.execute(
            "SELECT COUNT(*) FROM bookmarks WHERE tweet_id = ?",
            (tweet_id,),
        ).fetchone()[0]
        assert count == 1


class TestApiInsights:
    """Test the /api/insights endpoint returns expected keys."""

    def test_api_insights_returns_expected_keys(self, seeded_db):
        """Verify api_insights returns clusters, author_affinity, interest_timeline."""
        # Use a temp file since insights needs a real db path
        with tempfile.NamedTemporaryFile(suffix=".db", delete=False) as f:
            temp_path = f.name

        # Create and seed the temp db
        dest_conn = sqlite3.Connection(temp_path)
        seeded_db.backup(dest_conn)
        dest_conn.close()
        seeded_db.close()

        try:
            # Call the function
            result = api_insights(temp_path)

            # Verify structure
            assert isinstance(result, dict)
            assert "clusters" in result
            assert "author_affinity" in result
            assert "interest_timeline" in result

            # Verify types
            assert isinstance(result["clusters"], list)
            assert isinstance(result["author_affinity"], list)
            assert isinstance(result["interest_timeline"], list)
        finally:
            # Give OS a moment to release file handle, then cleanup
            time.sleep(0.1)
            try:
                Path(temp_path).unlink(missing_ok=True)
            except PermissionError:
                pass  # Windows file locking, ignore


class TestApiStats:
    """Test the /api/stats endpoint returns expected keys including new age/engagement stats."""

    def test_api_stats_returns_expected_keys(self, seeded_db):
        """Verify api_stats returns all expected keys including new fields."""
        # Use a temp file since api_stats needs a real db path
        with tempfile.NamedTemporaryFile(suffix=".db", delete=False) as f:
            temp_path = f.name

        # Create and seed the temp db
        dest_conn = sqlite3.Connection(temp_path)
        seeded_db.backup(dest_conn)
        dest_conn.close()
        seeded_db.close()

        try:
            # Call the function
            result = api_stats(temp_path)

            # Verify basic stats keys
            assert isinstance(result, dict)
            assert "total" in result
            assert "with_summary" in result
            assert "fetch_failed" in result
            assert "tags" in result
            assert "authors" in result
            assert "timeline" in result

            # Verify new age/engagement stats keys
            assert "avg_bookmarks_per_day" in result
            assert "days_active" in result
            assert "newest_bookmark" in result
            assert "oldest_bookmark" in result
            assert "unique_domains" in result
            assert "top_domains" in result

            # Verify types
            assert isinstance(result["avg_bookmarks_per_day"], (int, float))
            assert isinstance(result["days_active"], int)
            assert isinstance(result["newest_bookmark"], (str, type(None)))
            assert isinstance(result["oldest_bookmark"], (str, type(None)))
            assert isinstance(result["unique_domains"], int)
            assert isinstance(result["top_domains"], list)

        finally:
            # Give OS a moment to release file handle, then cleanup
            time.sleep(0.1)
            try:
                Path(temp_path).unlink(missing_ok=True)
            except PermissionError:
                pass  # Windows file locking, ignore


class TestDashboardSearchFallback:
    """Test the dashboard search LIKE fallback when FTS5 is unavailable."""

    def test_dashboard_search_fallback(self):
        """Verify search works with LIKE when FTS table doesn't exist."""
        from dashboard import api_bookmarks

        # Create a temp database without FTS5 table
        with tempfile.NamedTemporaryFile(suffix=".db", delete=False) as f:
            temp_path = f.name

        try:
            # Create DB manually without FTS5 table (don't use init_db)
            conn = sqlite3.connect(temp_path)
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("PRAGMA foreign_keys=ON")
            conn.row_factory = sqlite3.Row

            # Create bookmarks table only (no FTS5)
            conn.execute("""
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
                )
            """)

            now = datetime.now(timezone.utc).isoformat()

            # Insert test data
            conn.execute(
                """INSERT INTO bookmarks
                   (tweet_id, author_handle, tweet_text, summary, tags, synced_at)
                   VALUES (?, ?, ?, ?, ?, ?)""",
                ("1111111111111111111", "tester", "Test tweet about AI.",
                 "This is about artificial intelligence.", '["ai"]', now),
            )
            conn.execute(
                """INSERT INTO bookmarks
                   (tweet_id, author_handle, tweet_text, summary, tags, synced_at)
                   VALUES (?, ?, ?, ?, ?, ?)""",
                ("2222222222222222222", "tester", "Test tweet about Python.",
                 "This is about Python programming.", '["python"]', now),
            )
            conn.commit()
            conn.close()

            # Verify FTS5 table doesn't exist
            conn = sqlite3.connect(temp_path)
            fts_check = conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name='bookmarks_fts'"
            ).fetchone()
            conn.close()
            assert fts_check is None, "FTS5 table should not exist for this test"

            # Call api_bookmarks with search - should use LIKE fallback
            result = api_bookmarks(temp_path, search="artificial")

            # Verify results are returned via LIKE fallback
            assert result["total"] == 1
            assert len(result["bookmarks"]) == 1
            assert "artificial" in result["bookmarks"][0]["summary"].lower()

            # Test search that matches tweet_text (via LIKE)
            result2 = api_bookmarks(temp_path, search="Python")
            assert result2["total"] == 1
            assert "Python" in result2["bookmarks"][0]["tweet_text"]

            # Test search with no results
            result3 = api_bookmarks(temp_path, search="nonexistent")
            assert result3["total"] == 0
            assert len(result3["bookmarks"]) == 0

        finally:
            time.sleep(0.1)
            try:
                Path(temp_path).unlink(missing_ok=True)
            except PermissionError:
                pass  # Windows file locking, ignore


class TestRetrySkipsPermanentErrors:
    """Test that retry_failed skips permanent HTTP errors (403, 404, 410)."""

    def test_retry_skips_permanent_errors(self, db_conn):
        """Verify retry_failed skips bookmarks with permanent HTTP errors."""
        from bookmarks_sync import retry_failed
        
        # Ensure fetch_error column exists (may already exist from init_db migration)
        try:
            db_conn.execute("ALTER TABLE bookmarks ADD COLUMN fetch_error TEXT")
        except:
            pass  # Column may already exist
        
        now = datetime.now(timezone.utc).isoformat()
        
        # Insert bookmarks with permanent errors
        db_conn.execute(
            """INSERT INTO bookmarks
               (tweet_id, author_handle, tweet_text, linked_url, fetch_failed, fetch_error, synced_at)
               VALUES (?, ?, ?, ?, ?, ?, ?)""",
            ('111', 'tester', 'Test 1', 'https://example.com/403', 1, 'HTTP 403 Forbidden', now),
        )
        db_conn.execute(
            """INSERT INTO bookmarks
               (tweet_id, author_handle, tweet_text, linked_url, fetch_failed, fetch_error, synced_at)
               VALUES (?, ?, ?, ?, ?, ?, ?)""",
            ('222', 'tester', 'Test 2', 'https://example.com/404', 1, 'HTTP 404 Not Found', now),
        )
        db_conn.execute(
            """INSERT INTO bookmarks
               (tweet_id, author_handle, tweet_text, linked_url, fetch_failed, fetch_error, synced_at)
               VALUES (?, ?, ?, ?, ?, ?, ?)""",
            ('333', 'tester', 'Test 3', 'https://example.com/410', 1, 'HTTP 410 Gone', now),
        )
        # Non-permanent error (timeout)
        db_conn.execute(
            """INSERT INTO bookmarks
               (tweet_id, author_handle, tweet_text, linked_url, fetch_failed, fetch_error, synced_at)
               VALUES (?, ?, ?, ?, ?, ?, ?)""",
            ('444', 'tester', 'Test 4', 'https://example.com/timeout', 1, 'Timeout after 10s', now),
        )
        db_conn.commit()
        
        # Run retry (with limit=10 to catch all)
        retry_failed(db_conn, limit=10)
        
        # Check: 403, 404, 410 should still be marked as failed (skipped)
        # Timeout should still be failed (since fetch will fail in test env)
        row_403 = db_conn.execute('SELECT fetch_failed FROM bookmarks WHERE tweet_id = ?', ('111',)).fetchone()
        row_404 = db_conn.execute('SELECT fetch_failed FROM bookmarks WHERE tweet_id = ?', ('222',)).fetchone()
        row_410 = db_conn.execute('SELECT fetch_failed FROM bookmarks WHERE tweet_id = ?', ('333',)).fetchone()
        row_timeout = db_conn.execute('SELECT fetch_failed FROM bookmarks WHERE tweet_id = ?', ('444',)).fetchone()
        
        assert row_403['fetch_failed'] == 1, '403 should still be marked as failed'
        assert row_404['fetch_failed'] == 1, '404 should still be marked as failed'
        assert row_410['fetch_failed'] == 1, '410 should still be marked as failed'
        # Timeout should remain failed (fetch will fail in test environment)
        assert row_timeout['fetch_failed'] == 1, 'Timeout should remain failed'


class TestHealthEndpoint:
    """Test the /api/health endpoint response structure."""

    def test_health_endpoint_response(self, seeded_db):
        """Verify /api/health returns expected fields."""
        from dashboard import DashboardHandler

        # Use a temp file since health check needs a real db path
        with tempfile.NamedTemporaryFile(suffix=".db", delete=False) as f:
            temp_path = f.name

        # Create and seed the temp db
        dest_conn = sqlite3.Connection(temp_path)
        seeded_db.backup(dest_conn)
        dest_conn.close()
        seeded_db.close()

        try:
            # Set up the handler with the temp db path
            DashboardHandler.db_path = temp_path

            # Create a mock request to test the health endpoint
            class MockHandler(DashboardHandler):
                def __init__(self):
                    self.wfile = MockWFile()
                    self.path = "/api/health"
                    self._headers_sent = False
                    self._response_code = None
                    self._headers = {}

                def send_response(self, code):
                    self._response_code = code

                def send_header(self, key, value):
                    self._headers[key] = value

                def end_headers(self):
                    self._headers_sent = True

            handler = MockHandler()
            handler.do_GET()

            # Parse the JSON response
            import json
            response = json.loads(handler.wfile.getvalue())

            # Verify response structure
            assert response["status"] == "ok"
            assert response["db_exists"] is True
            assert response["db_size_bytes"] > 0
            assert response["bookmark_count"] == 5  # seeded_db has 5 bookmarks

        finally:
            time.sleep(0.1)
            try:
                Path(temp_path).unlink(missing_ok=True)
            except PermissionError:
                pass  # Windows file locking, ignore


class MockWFile:
    """Mock wfile for testing HTTP handler."""
    def __init__(self):
        self._data = b""

    def write(self, data):
        self._data += data

    def getvalue(self):
        return self._data.decode("utf-8")


class TestStatsEnrichmentFields:
    """Test the /api/stats enrichment progress fields."""

    def test_stats_enrichment_fields(self, seeded_db):
        """Verify /api/stats includes enrichment progress fields."""
        # Use a temp file since api_stats needs a real db path
        with tempfile.NamedTemporaryFile(suffix=".db", delete=False) as f:
            temp_path = f.name

        # Create and seed the temp db
        dest_conn = sqlite3.Connection(temp_path)
        seeded_db.backup(dest_conn)
        dest_conn.close()
        seeded_db.close()

        try:
            # Call the function
            result = api_stats(temp_path)

            # Verify enrichment fields exist
            assert "enrichment" in result, "enrichment key should be in stats"
            enrichment = result["enrichment"]

            # Verify enrichment sub-fields
            assert "total" in enrichment
            assert "with_summary" in enrichment
            assert "with_article" in enrichment
            assert "fetch_failed" in enrichment
            assert "pending" in enrichment
            assert "completion_pct" in enrichment

            # Verify values make sense
            # Note: seeded_db fixture uses article_text column for summary, so with_article will be 0
            assert enrichment["total"] == 5  # seeded_db has 5 bookmarks
            assert enrichment["with_summary"] == 5  # All have summaries (stored in article_text col)
            assert enrichment["with_article"] == 0  # No actual article_text in seeded_db fixture
            assert enrichment["fetch_failed"] == 0  # None failed in seeded_db
            assert enrichment["pending"] == 0  # 5 - 5 - 0 = 0
            assert enrichment["completion_pct"] == 100.0  # 5/5 * 100

        finally:
            time.sleep(0.1)
            try:
                Path(temp_path).unlink(missing_ok=True)
            except PermissionError:
                pass  # Windows file locking, ignore
