"""Tests for summarize_and_tag() with mocked _call_llm."""

import json
import sys
from pathlib import Path
from unittest.mock import patch, MagicMock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import bookmarks_sync
from bookmarks_sync import summarize_and_tag


class TestSummarizeAndTag:
    """All tests mock bookmarks_sync._call_llm to avoid real LLM calls."""

    @patch.object(bookmarks_sync, "_call_llm")
    def test_valid_json_response(self, mock_llm):
        mock_llm.return_value = json.dumps({
            "summary": "This tweet discusses a new AI framework for agent orchestration.",
            "tags": ["ai", "agents", "framework"],
        })
        result = summarize_and_tag("A tweet about AI agents.", None, None)
        assert result["summary"] == "This tweet discusses a new AI framework for agent orchestration."
        assert result["tags"] == ["ai", "agent", "framework"]
        mock_llm.assert_called_once()

    @patch.object(bookmarks_sync, "_call_llm")
    def test_markdown_fenced_json_stripped(self, mock_llm):
        fenced = '```json\n{"summary": "Fenced response.", "tags": ["test"]}\n```'
        mock_llm.return_value = fenced
        result = summarize_and_tag("Test tweet.", None, None)
        assert result["summary"] == "Fenced response."
        assert result["tags"] == ["test"]

    @patch.object(bookmarks_sync, "_call_llm")
    @patch("bookmarks_sync.time.sleep")
    def test_empty_response_returns_fallback(self, mock_sleep, mock_llm):
        mock_llm.return_value = ""
        result = summarize_and_tag("Tweet with no LLM response.", None, None)
        assert result["summary"] is None
        assert result["tags"] == []

    @patch.object(bookmarks_sync, "_call_llm")
    @patch("bookmarks_sync.time.sleep")
    def test_invalid_json_returns_fallback_after_retry(self, mock_sleep, mock_llm):
        mock_llm.return_value = "This is not valid JSON at all {{"
        result = summarize_and_tag("Tweet text.", None, None)
        assert result["summary"] is None
        assert result["tags"] == []
        # Should have been called twice (initial + 1 retry)
        assert mock_llm.call_count == 2

    @patch.object(bookmarks_sync, "_call_llm")
    def test_tags_extracted_as_list(self, mock_llm):
        mock_llm.return_value = json.dumps({
            "summary": "Summary of a startup post.",
            "tags": ["startup", "saas", "growth", "marketing"],
        })
        result = summarize_and_tag("Building a SaaS startup.", None, None)
        assert isinstance(result["tags"], list)
        assert len(result["tags"]) == 4
        assert "startup" in result["tags"]
        assert "marketing" in result["tags"]

    @patch.object(bookmarks_sync, "_call_llm")
    @patch("bookmarks_sync.time.sleep")
    def test_exception_in_call_llm_returns_fallback(self, mock_sleep, mock_llm):
        mock_llm.side_effect = RuntimeError("Connection timeout")
        result = summarize_and_tag("Tweet text.", None, None)
        assert result["summary"] is None
        assert result["tags"] == []
        # Called twice: initial attempt + retry
        assert mock_llm.call_count == 2

    @patch.object(bookmarks_sync, "_call_llm")
    def test_article_context_included_in_prompt(self, mock_llm):
        mock_llm.return_value = json.dumps({
            "summary": "Article about database indexing.",
            "tags": ["database", "performance"],
        })
        result = summarize_and_tag(
            "Great article on DB indexing.",
            "How to Index Your Database",
            "Full article text about B-trees and hash indexes...",
        )
        # Verify the user content passed to _call_llm includes article info
        call_args = mock_llm.call_args
        user_content = call_args[0][1]  # second positional arg
        assert "Article title: How to Index Your Database" in user_content
        assert "Article excerpt:" in user_content
        assert result["summary"] == "Article about database indexing."


class TestImportRespectsDelay:
    """Tests for import_bookmarks delay parameter."""

    @patch("bookmarks_sync.fetch_full_tweet")
    @patch("bookmarks_sync.fetch_article")
    @patch("bookmarks_sync.summarize_and_tag")
    @patch("bookmarks_sync.time.sleep")
    @patch("bookmarks_sync.bookmark_exists")
    def test_import_respects_delay(self, mock_exists, mock_sleep,
                                    mock_summarize, mock_fetch_article, mock_fetch_tweet):
        # Setup mocks
        mock_exists.return_value = False
        mock_summarize.return_value = {"summary": "Test summary", "tags": ["test"]}
        mock_fetch_tweet.return_value = None
        mock_fetch_article.return_value = (None, None, None)

        # Create a mock connection
        mock_conn = MagicMock()

        bookmarks = [
            {"tweet_id": "123", "author_handle": "user1", "author_name": "User",
             "tweet_text": "Test tweet", "linked_url": None, "bookmarked_at": "2025-06-01"},
            {"tweet_id": "456", "author_handle": "user2", "author_name": "User",
             "tweet_text": "Another tweet", "linked_url": None, "bookmarked_at": "2025-06-02"},
        ]

        # Call import_bookmarks with delay=2.0
        bookmarks_sync.import_bookmarks(mock_conn, bookmarks, delay=2.0)

        # Verify time.sleep was called with delay value after each LLM call
        # Since summarize_and_tag is called twice, sleep should be called twice with 2.0
        assert mock_sleep.call_count == 2
        mock_sleep.assert_called_with(2.0)
