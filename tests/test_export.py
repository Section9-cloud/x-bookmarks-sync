"""Tests for Markdown export functions: generate_tweet_md, generate_tag_md, safe_filename."""

import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from export_md import generate_tag_md, generate_tweet_md, generate_summary_report, safe_filename


def _make_bookmark(**overrides) -> dict:
    """Create a test bookmark dict with sensible defaults."""
    base = {
        "tweet_id": "2222333344445555666",
        "author_handle": "exporttest_fake",
        "author_name": "Export Tester",
        "tweet_text": "This is a sample tweet for testing markdown export.",
        "linked_url": "https://example.com/sample-article",
        "article_title": "Sample Article Title",
        "summary": "A concise summary of the bookmark content.",
        "tags": ["testing", "export"],
        "bookmarked_at": "2025-08-01T10:00:00.000Z",
        "synced_at": "2025-08-01T12:00:00.000Z",
        "fetch_failed": 0,
    }
    base.update(overrides)
    return base


class TestGenerateTweetMd:

    def test_produces_valid_markdown_with_metadata(self):
        b = _make_bookmark()
        md = generate_tweet_md(b)
        assert "# @exporttest_fake:" in md
        assert "**Author**: Export Tester (@exporttest_fake)" in md
        assert "**Date**: 2025-08-01T10:00:00.000Z" in md
        assert "**Tags**: testing, export" in md
        assert "**Tweet ID**: 2222333344445555666" in md
        assert "https://x.com/exporttest_fake/status/2222333344445555666" in md

    def test_includes_content_and_summary(self):
        b = _make_bookmark()
        md = generate_tweet_md(b)
        assert "## Content" in md
        assert "sample tweet for testing" in md
        assert "## Summary" in md
        assert "A concise summary" in md

    def test_includes_linked_article(self):
        b = _make_bookmark()
        md = generate_tweet_md(b)
        assert "## Linked Article" in md
        assert "**Sample Article Title**" in md
        assert "https://example.com/sample-article" in md

    def test_handles_missing_optional_fields(self):
        b = _make_bookmark(
            author_name="",
            linked_url=None,
            article_title=None,
            summary=None,
            tags=[],
            bookmarked_at=None,
        )
        md = generate_tweet_md(b)
        # Should still produce valid markdown without crashing
        assert "# @exporttest_fake:" in md
        assert "**Tags**: none" in md
        assert "**Date**: Unknown" in md
        # Should NOT contain article or summary sections
        assert "## Linked Article" not in md
        assert "## Summary" not in md


class TestGenerateTagMd:

    def test_lists_all_bookmarks(self):
        bookmarks = [
            _make_bookmark(
                tweet_id="3333000000000000001",
                author_handle="user_a_fake",
                bookmarked_at="2025-07-01T00:00:00.000Z",
            ),
            _make_bookmark(
                tweet_id="3333000000000000002",
                author_handle="user_b_fake",
                bookmarked_at="2025-07-02T00:00:00.000Z",
            ),
        ]
        md = generate_tag_md("testing", bookmarks)
        assert "# Tag: testing (2 bookmarks)" in md
        assert "@user_a_fake" in md
        assert "@user_b_fake" in md
        # Contains local file links
        assert "../tweets/3333000000000000001.md" in md
        assert "../tweets/3333000000000000002.md" in md

    def test_includes_summary_as_blockquote(self):
        bookmarks = [_make_bookmark(summary="A blockquote-worthy summary.")]
        md = generate_tag_md("export", bookmarks)
        assert "> A blockquote-worthy summary." in md


class TestSafeFilename:

    def test_sanitizes_special_characters(self):
        assert safe_filename("ai/ml") == "ai_ml"
        # "c++" -> "c__" -> stripped trailing underscores -> "c"
        assert safe_filename("c++") == "c"
        # "hello world!" -> "hello_world_" -> strip('_') -> "hello_world"
        assert safe_filename("hello world!") == "hello_world"

    def test_strips_leading_trailing_underscores(self):
        assert safe_filename("__test__") == "test"

    def test_preserves_hyphens_and_alphanumerics(self):
        assert safe_filename("web-dev") == "web-dev"
        assert safe_filename("python3") == "python3"


class TestSummaryReport:

    def test_summary_report_sections(self, seeded_db):
        """Verify all required section headers exist in summary report output."""
        with tempfile.TemporaryDirectory() as tmpdir:
            output_dir = Path(tmpdir)
            # Pass the seeded_db connection to generate_summary_report
            report_path = generate_summary_report(seeded_db, output_dir)
            
            # Read the generated report
            report_md = (output_dir / "REPORT.md").read_text(encoding="utf-8")
            
            # Verify all required sections exist
            assert "# Bookmark Collection Report" in report_md
            assert "## Overview" in report_md
            assert "## Top 15 Topics" in report_md
            assert "## Top 10 Authors" in report_md
            assert "## Monthly Activity" in report_md
            assert "## Top Linked Domains" in report_md
