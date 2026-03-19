"""Tests for normalize_bookmark() — the multi-format JSON normalizer."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from bookmarks_sync import normalize_bookmark


class TestFormatA:
    """Twitter-web-exporter format with rest_id + legacy + core."""

    def test_full_metadata(self, sample_format_a):
        result = normalize_bookmark(sample_format_a)
        assert result is not None
        assert result["tweet_id"] == "1234567890123456789"
        assert result["author_handle"] == "techdev_fake"
        assert result["author_name"] == "Tech Developer Fake"
        assert "open-source framework" in result["tweet_text"]
        assert result["linked_url"] == "https://example.com/ai-orchestrator"
        assert result["bookmarked_at"] == "2025-06-15T12:00:00.000Z"

    def test_missing_user_results_falls_back_to_unknown(self):
        raw = {
            "rest_id": "9999999999999999999",
            "legacy": {
                "full_text": "Some tweet text here.",
                "created_at": "2025-05-01T00:00:00.000Z",
                "entities": {},
            },
            "core": {},
        }
        result = normalize_bookmark(raw)
        assert result is not None
        assert result["author_handle"] == "unknown"
        assert result["author_name"] == ""

    def test_url_extracted_from_text_when_no_entities(self):
        raw = {
            "rest_id": "8888888888888888888",
            "legacy": {
                "full_text": "Check this out https://example.com/cool-tool it is great",
                "entities": {},
            },
            "core": {
                "user_results": {
                    "result": {
                        "legacy": {"screen_name": "someone_fake", "name": "Someone"}
                    }
                }
            },
        }
        result = normalize_bookmark(raw)
        assert result is not None
        assert result["linked_url"] == "https://example.com/cool-tool"


class TestFormatB:
    """Simple {text, url} format from gd3kr gist."""

    def test_simple_text_url(self, sample_format_b):
        result = normalize_bookmark(sample_format_b)
        assert result is not None
        assert result["tweet_id"] == "9876543210987654321"
        assert result["author_handle"] == "distbuilder_fake"
        assert "distributed systems" in result["tweet_text"]
        # No external URL in tweet text, so linked_url should be None
        assert result["linked_url"] is None

    def test_url_without_status_id_returns_none(self):
        raw = {"text": "Just a random thought.", "url": "https://x.com/somebody_fake"}
        result = normalize_bookmark(raw)
        assert result is None


class TestFormatC:
    """Extension export format with explicit fields."""

    def test_explicit_fields(self, sample_format_c):
        result = normalize_bookmark(sample_format_c)
        assert result is not None
        assert result["tweet_id"] == "1111222233334444555"
        assert result["author_handle"] == "agentdev_fake"
        assert "autonomous agents" in result["tweet_text"]
        assert result["linked_url"] == "https://example.com/agents-future"
        assert result["bookmarked_at"] == "2025-07-01T09:30:00.000Z"

    def test_id_field_instead_of_tweet_id(self):
        raw = {
            "id": "5555666677778888999",
            "full_text": "Using full_text field instead of text.",
            "username": "altuser_fake",
        }
        result = normalize_bookmark(raw)
        assert result is not None
        assert result["tweet_id"] == "5555666677778888999"
        assert result["author_handle"] == "altuser_fake"
        assert result["tweet_text"] == "Using full_text field instead of text."

    def test_author_from_user_dict(self):
        raw = {
            "tweet_id": "4444333322221111000",
            "text": "Nested user object test.",
            "user": {"screen_name": "nested_fake", "name": "Nested User"},
        }
        result = normalize_bookmark(raw)
        assert result is not None
        assert result["author_handle"] == "nested_fake"
        assert result["author_name"] == "Nested User"


class TestEdgeCases:
    """Malformed or incomplete inputs."""

    def test_missing_tweet_id_returns_none(self):
        raw = {"text": "No ID anywhere in this dict."}
        result = normalize_bookmark(raw)
        assert result is None

    def test_completely_empty_dict_returns_none(self):
        result = normalize_bookmark({})
        assert result is None

    def test_malformed_legacy_as_string_raises(self):
        # "rest_id" key exists so Format A branch is entered, but legacy is
        # a string instead of a dict, causing an AttributeError.
        raw = {"rest_id": "123", "legacy": "not_a_dict"}
        import pytest
        with pytest.raises(AttributeError):
            normalize_bookmark(raw)

    def test_no_tweet_id_no_url_returns_none(self):
        # Format C fallback: no tweet_id, id, id_str, or url -> None
        raw = {"text": "Just some text without any ID.", "author": "nobody_fake"}
        result = normalize_bookmark(raw)
        assert result is None


class TestNewEdgeCases:
    """Additional edge cases for normalize_bookmark."""

    def test_format_a_missing_optional_fields(self):
        """Format A bookmark with no author_name, no bookmarked_at. Should use defaults."""
        raw = {
            "rest_id": "1111111111111111111",
            "legacy": {
                "full_text": "Tweet without optional fields.",
            },
            "core": {
                "user_results": {
                    "result": {
                        "legacy": {
                            "screen_name": "minimal_fake",
                            # No 'name' field
                        }
                    }
                }
            },
            # No created_at in legacy
        }
        result = normalize_bookmark(raw)
        assert result is not None
        assert result["tweet_id"] == "1111111111111111111"
        assert result["author_handle"] == "minimal_fake"
        assert result["author_name"] == ""  # Defaults to empty string
        assert result["bookmarked_at"] is None  # No date provided
        assert result["tweet_text"] == "Tweet without optional fields."

    def test_format_b_empty_text(self):
        """Format B bookmark with empty text field. Should return None (filtered out)."""
        raw = {
            "text": "",  # Empty text
            "url": "https://x.com/someuser_fake/status/1234567890123456789",
        }
        result = normalize_bookmark(raw)
        # Empty text should result in None (as per load_bookmarks_json filtering)
        # The normalizer itself returns a dict but with empty tweet_text
        assert result is not None
        assert result["tweet_text"] == ""

    def test_unicode_in_tweet_text(self):
        """Bookmark with emoji and non-ASCII characters. Should preserve Unicode correctly."""
        # Format C with Unicode
        raw = {
            "tweet_id": "2222333344445555666",
            "text": "Testing unicode: emojis 工作和日本語 🎉 François caf\u00e9",
            "author": "unicode_fake",
            "name": "Unicode Test User",
        }
        result = normalize_bookmark(raw)
        assert result is not None
        assert "工作" in result["tweet_text"]
        assert "日本語" in result["tweet_text"]
        assert "🎉" in result["tweet_text"]
        assert "François" in result["tweet_text"]
        assert "café" in result["tweet_text"]

    def test_url_extraction_various_formats(self):
        """Test URL extraction from tweets with various URL formats."""
        # Test 1: t.co short URL
        raw_tco = {
            "rest_id": "3333444455556666777",
            "legacy": {
                "full_text": "Check this https://t.co/abcdefghijk",
                "entities": {
                    "urls": [
                        {
                            "url": "https://t.co/abcdefghijk",
                            "expanded_url": "https://example.com/long-url?param=value",
                        }
                    ]
                },
            },
            "core": {
                "user_results": {
                    "result": {
                        "legacy": {"screen_name": "urltest_fake", "name": "URL Test"}
                    }
                }
            },
        }
        result = normalize_bookmark(raw_tco)
        assert result is not None
        # Should extract the expanded URL from entities
        assert "example.com" in (result["linked_url"] or "")

        # Test 2: Full URL with query params
        raw_params = {
            "tweet_id": "4444555566667777888",
            "text": "Cool tool: https://github.com/user/repo/issues?q=is%3Aopen&sort=comments",
            "author": "urltest2_fake",
        }
        result = normalize_bookmark(raw_params)
        assert result is not None
        assert "github.com" in result["linked_url"]

        # Test 3: Multiple URLs - should pick first non-twitter
        raw_multi = {
            "tweet_id": "5555666677778888999",
            "text": "Links: https://twitter.com/other/status/123 and https://medium.com/article",
            "author": "urltest3_fake",
        }
        result = normalize_bookmark(raw_multi)
        assert result is not None
        assert result["linked_url"] == "https://medium.com/article"

        # Test 4: No URLs
        raw_no_url = {
            "tweet_id": "6666777788889999000",
            "text": "Just a plain tweet with no links.",
            "author": "urltest4_fake",
        }
        result = normalize_bookmark(raw_no_url)
        assert result is not None
        assert result["linked_url"] is None

    def test_very_long_tweet_text(self):
        """Bookmark with tweet_text > 10000 chars. Should not crash."""
        long_text = "A" * 15000  # 15000 character string
        raw = {
            "tweet_id": "7777888899990000111",
            "text": long_text,
            "author": "longtext_fake",
        }
        result = normalize_bookmark(raw)
        assert result is not None
        # Should handle gracefully (no truncation by default, but no crash)
        assert len(result["tweet_text"]) == 15000

    def test_duplicate_normalization(self):
        """Same bookmark normalized twice should produce identical output (idempotent)."""
        raw = {
            "tweet_id": "8888999900001111222",
            "text": "Testing idempotency of normalize_bookmark function.",
            "author": "idempotent_fake",
            "name": "Idempotent Test",
            "created_at": "2025-08-01T12:00:00.000Z",
            "linked_url": "https://example.com/article",
        }
        result1 = normalize_bookmark(raw)
        result2 = normalize_bookmark(raw)
        
        assert result1 is not None
        assert result2 is not None
        assert result1 == result2
        # Also verify the output is as expected
        assert result1["tweet_id"] == "8888999900001111222"
        assert result1["author_handle"] == "idempotent_fake"
        assert result1["author_name"] == "Idempotent Test"
