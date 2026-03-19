"""Shared fixtures for X-dex test suite."""

import json
import sys
from datetime import datetime, timezone
from pathlib import Path

import pytest

# Add project root to sys.path so imports work
PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from bookmarks_sync import init_db


# ---------------------------------------------------------------------------
# Sample data fixtures — one per supported JSON format
# ---------------------------------------------------------------------------


@pytest.fixture
def sample_format_a():
    """Twitter-web-exporter format (GraphQL intercept with rest_id + legacy)."""
    return {
        "rest_id": "1234567890123456789",
        "legacy": {
            "full_text": (
                "Just released an open-source framework for orchestrating AI agents. "
                "Check it out: https://example.com/ai-orchestrator"
            ),
            "created_at": "2025-06-15T12:00:00.000Z",
            "entities": {
                "urls": [
                    {
                        "expanded_url": "https://example.com/ai-orchestrator",
                        "url": "https://t.co/abc123",
                    }
                ]
            },
        },
        "core": {
            "user_results": {
                "result": {
                    "legacy": {
                        "screen_name": "techdev_fake",
                        "name": "Tech Developer Fake",
                    }
                }
            }
        },
    }


@pytest.fixture
def sample_format_b():
    """Simple {text, url} format from gd3kr gist."""
    return {
        "text": (
            "Great thread on building reliable distributed systems. "
            "Key insight: idempotency is non-negotiable."
        ),
        "url": "https://x.com/distbuilder_fake/status/9876543210987654321",
    }


@pytest.fixture
def sample_format_c():
    """Extension export format with explicit fields."""
    return {
        "tweet_id": "1111222233334444555",
        "text": (
            "The future of autonomous agents lies in tool use and planning. "
            "Read more: https://example.com/agents-future"
        ),
        "author": "agentdev_fake",
        "created_at": "2025-07-01T09:30:00.000Z",
    }


# ---------------------------------------------------------------------------
# Database fixtures
# ---------------------------------------------------------------------------


@pytest.fixture
def db_conn():
    """In-memory SQLite database with the bookmarks schema created."""
    conn = init_db(":memory:")
    yield conn
    conn.close()


@pytest.fixture
def seeded_db(db_conn):
    """Database pre-loaded with 5 test bookmarks covering various tag combos."""
    now = datetime.now(timezone.utc).isoformat()
    rows = [
        (
            "1000000000000000001",
            "alice_fake",
            "Alice Fakerson",
            "Exploring new frontiers in reinforcement learning for robotics.",
            "https://example.com/rl-robotics",
            "Reinforcement Learning for Robotics",
            "Discusses how RL is applied to real-world robotic tasks.",
            json.dumps(["ai", "robotics", "research"]),
            "2025-06-01T10:00:00.000Z",
            now,
            0,
        ),
        (
            "1000000000000000002",
            "bob_fake",
            "Bob Fakington",
            "A practical guide to building event-driven microservices.",
            "https://example.com/event-driven",
            "Event-Driven Microservices Guide",
            "Covers patterns for async communication between services.",
            json.dumps(["architecture", "microservices"]),
            "2025-06-05T14:00:00.000Z",
            now,
            0,
        ),
        (
            "1000000000000000003",
            "carol_fake",
            "Carol Fakewell",
            "Why every startup should care about observability from day one.",
            None,
            None,
            "Argues for investing in observability early to reduce MTTR.",
            json.dumps(["startup", "observability", "devops"]),
            "2025-06-10T08:00:00.000Z",
            now,
            0,
        ),
        (
            "1000000000000000004",
            "alice_fake",
            "Alice Fakerson",
            "New paper on scaling transformer models with mixture-of-experts.",
            "https://example.com/moe-paper",
            "Scaling Transformers with MoE",
            "Summarizes a paper on MoE architectures for efficient scaling.",
            json.dumps(["ai", "transformers", "research"]),
            "2025-06-15T11:00:00.000Z",
            now,
            0,
        ),
        (
            "1000000000000000005",
            "dave_fake",
            "Dave Fakeman",
            "Hot take: most AI wrappers will fail because they ignore UX.",
            None,
            None,
            "Claims UX is the bottleneck for AI product adoption.",
            json.dumps(["ai", "startup", "ux"]),
            "2025-06-20T16:00:00.000Z",
            now,
            0,
        ),
    ]

    db_conn.executemany(
        """INSERT INTO bookmarks
           (tweet_id, author_handle, author_name, tweet_text, linked_url,
            article_title, summary, tags, bookmarked_at, synced_at, fetch_failed)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        rows,
    )
    db_conn.commit()
    return db_conn
