"""Tests for insights module using the seeded_db fixture."""

import json
import sqlite3
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from bookmarks_sync import init_db
import insights


def _create_file_db(seeded_conn: sqlite3.Connection, tmp_path: Path) -> str:
    """Copy seeded in-memory DB to a temp file."""
    db_path = str(tmp_path / "test_bookmarks.db")
    file_conn = sqlite3.connect(db_path)
    seeded_conn.backup(file_conn)
    file_conn.close()
    return db_path


class TestTopicClusters:
    """Tests for topic_clusters function."""

    def test_topic_clusters_with_seeded_data(self, seeded_db, tmp_path):
        """Test that topic_clusters returns expected structure with seeded data."""
        db_path = _create_file_db(seeded_db, tmp_path)
        clusters = insights.topic_clusters(db_path)
        
        # With seeded data, no tags co-occur >= 3 times
        # So we expect empty list
        assert isinstance(clusters, list)
        # Should be empty because no tag pairs co-occur 3+ times
        assert clusters == []

    def test_topic_clusters_structure(self, seeded_db, tmp_path):
        """Test that cluster items have correct keys."""
        db_path = _create_file_db(seeded_db, tmp_path)
        clusters = insights.topic_clusters(db_path)
        
        # If there were clusters, verify structure
        for cluster in clusters:
            assert "cluster_name" in cluster
            assert "tags" in cluster
            assert "count" in cluster
            assert "sample_tweets" in cluster
            assert isinstance(cluster["tags"], list)
            assert isinstance(cluster["sample_tweets"], list)


class TestAuthorAffinity:
    """Tests for author_affinity function."""

    def test_author_affinity_returns_sorted(self, seeded_db, tmp_path):
        """Test that authors are sorted by bookmark count (descending)."""
        db_path = _create_file_db(seeded_db, tmp_path)
        authors = insights.author_affinity(db_path)
        
        assert isinstance(authors, list)
        assert len(authors) > 0
        
        # Check sorted by bookmark_count descending
        counts = [a["bookmark_count"] for a in authors]
        assert counts == sorted(counts, reverse=True)

    def test_author_affinity_structure(self, seeded_db, tmp_path):
        """Test that author items have correct keys."""
        db_path = _create_file_db(seeded_db, tmp_path)
        authors = insights.author_affinity(db_path)
        
        for author in authors:
            assert "author_handle" in author
            assert "bookmark_count" in author
            assert "top_tags" in author
            assert "sample_tweets" in author
            assert isinstance(author["top_tags"], list)
            assert isinstance(author["sample_tweets"], list)

    def test_author_affinity_top_tags(self, seeded_db, tmp_path):
        """Test that top_tags contains tag and count."""
        db_path = _create_file_db(seeded_db, tmp_path)
        authors = insights.author_affinity(db_path)
        
        # alice_fake should have top tags
        alice = next((a for a in authors if a["author_handle"] == "alice_fake"), None)
        assert alice is not None
        assert len(alice["top_tags"]) > 0
        assert "tag" in alice["top_tags"][0]
        assert "count" in alice["top_tags"][0]


class TestInterestTimeline:
    """Tests for interest_timeline function."""

    def test_interest_timeline_structure(self, seeded_db, tmp_path):
        """Test that timeline entries have correct structure."""
        db_path = _create_file_db(seeded_db, tmp_path)
        timeline = insights.interest_timeline(db_path)
        
        assert isinstance(timeline, list)
        
        for entry in timeline:
            assert "month" in entry
            assert "top_tags" in entry
            assert "total" in entry
            assert isinstance(entry["top_tags"], list)

    def test_interest_timeline_sorted(self, seeded_db, tmp_path):
        """Test that timeline is sorted by month."""
        db_path = _create_file_db(seeded_db, tmp_path)
        timeline = insights.interest_timeline(db_path)
        
        months = [e["month"] for e in timeline]
        assert months == sorted(months)


class TestReadingDigest:
    """Tests for reading_digest function."""

    def test_reading_digest_keys(self, seeded_db, tmp_path):
        """Test that digest contains all required keys."""
        db_path = _create_file_db(seeded_db, tmp_path)
        digest = insights.reading_digest(db_path)
        
        assert "total_bookmarks" in digest
        assert "date_range" in digest
        assert "top_topics" in digest
        assert "top_authors" in digest
        assert "clusters" in digest
        assert "monthly_trend" in digest

    def test_reading_digest_values(self, seeded_db, tmp_path):
        """Test that digest values are correct for seeded data."""
        db_path = _create_file_db(seeded_db, tmp_path)
        digest = insights.reading_digest(db_path)
        
        # Seeded data has 5 bookmarks
        assert digest["total_bookmarks"] == 5
        
        # Date range should be set
        assert "first" in digest["date_range"]
        assert "last" in digest["date_range"]
        
        # Top topics should be a list
        assert isinstance(digest["top_topics"], list)
        
        # Top authors should be a list
        assert isinstance(digest["top_authors"], list)
        
        # Clusters and timeline should be lists
        assert isinstance(digest["clusters"], list)
        assert isinstance(digest["monthly_trend"], list)


class TestWordFrequency:
    """Tests for word_frequency function."""

    def test_word_frequency_returns_structure(self, seeded_db, tmp_path):
        """Test that word_frequency returns expected structure."""
        db_path = _create_file_db(seeded_db, tmp_path)
        words = insights.word_frequency(db_path)
        
        assert isinstance(words, list)
        # Should return some words from seeded data
        assert len(words) > 0
        
        # Check structure of first item
        if words:
            assert "word" in words[0]
            assert "count" in words[0]
            assert "in_summaries" in words[0]
            assert "in_tweets" in words[0]

    def test_word_frequency_excludes_stopwords(self, seeded_db, tmp_path):
        """Test that stopwords are excluded from word frequency analysis."""
        db_path = _create_file_db(seeded_db, tmp_path)
        words = insights.word_frequency(db_path)
        
        # Get the list of words returned
        word_list = [w["word"] for w in words]
        
        # Check that common stopwords are NOT in the results
        stopwords_to_check = ["the", "and", "for", "with", "from", "that", "this", "are", "was", "have", "has"]
        for sw in stopwords_to_check:
            assert sw not in word_list, f"Stopword '{sw}' should be excluded but was found"

    def test_word_frequency_sorted_by_count(self, seeded_db, tmp_path):
        """Test that words are sorted by count (descending)."""
        db_path = _create_file_db(seeded_db, tmp_path)
        words = insights.word_frequency(db_path)
        
        # Check sorted by count descending
        counts = [w["count"] for w in words]
        assert counts == sorted(counts, reverse=True)

    def test_word_frequency_respects_min_length(self, seeded_db, tmp_path):
        """Test that min_length filter works."""
        db_path = _create_file_db(seeded_db, tmp_path)
        
        # With min_length=4, no words shorter than 4 chars
        words = insights.word_frequency(db_path, min_length=4)
        for w in words:
            assert len(w["word"]) >= 4
        
        # With min_length=10, all words should be >= 10 chars
        words_long = insights.word_frequency(db_path, min_length=10)
        for w in words_long:
            assert len(w["word"]) >= 10
