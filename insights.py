#!/usr/bin/env python3
"""
Insights module for analyzing bookmark patterns and user interests.

Usage:
    python insights.py                    # Print full digest
    python insights.py --clusters         # Show topic clusters only
    python insights.py --authors           # Show author affinity only
    python insights.py --timeline          # Show interest timeline only
    python insights.py --words             # Show word frequency analysis
    python insights.py --json              # Output as JSON
    python insights.py --db path/to/db     # Custom DB path
"""

import argparse
import json
import re
import sqlite3
from collections import Counter, defaultdict
from pathlib import Path

from config import get_db_path


# English stopwords to exclude from word frequency analysis
STOPWORDS = {
    "a", "an", "the", "is", "are", "was", "were", "am", "be", "been", "being",
    "have", "has", "had", "do", "does", "did", "will", "would", "could", "should",
    "can", "may", "might", "shall", "must", "ought",
    "to", "of", "in", "for", "on", "with", "at", "by", "from", "as", "into",
    "through", "during", "before", "after", "above", "below", "between", "out",
    "off", "over", "under", "about", "up", "down",
    "and", "but", "or", "nor", "not", "so", "yet", "both", "either", "neither",
    "each", "every", "all", "any", "few", "more", "most", "other", "some",
    "such", "no", "than", "too", "very", "just", "also", "now", "then", "here",
    "there", "when", "where", "why", "how", "what", "which", "who", "whom",
    "this", "that", "these", "those", "it", "its", "he", "she", "they", "them",
    "their", "we", "us", "our", "you", "your", "my", "me", "his", "her", "i",
    "dont", "doesnt", "didnt", "wont", "wouldnt", "couldnt", "shouldnt", "cant",
    "isnt", "arent", "wasnt", "werent", "havent", "hasnt", "hadnt", "thats",
    "its", "im", "youre", "theyre", "were", "hes", "shes", "whats", "whos",
}


def topic_clusters(db_path: str, _conn: sqlite3.Connection | None = None) -> list[dict]:
    """Group tags that frequently co-occur into clusters."""
    own_conn = _conn is None
    conn = _conn or sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    try:
        # Get all tags per bookmark
        rows = conn.execute(
            "SELECT tweet_id, tags FROM bookmarks WHERE tags IS NOT NULL"
        ).fetchall()
        
        # Build co-occurrence matrix
        cooccur = defaultdict(lambda: defaultdict(int))
        tag_to_tweets = defaultdict(set)
        
        for row in rows:
            tags = json.loads(row["tags"]) if row["tags"] else []
            tweet_id = row["tweet_id"]
            for tag in tags:
                tag_to_tweets[tag].add(tweet_id)
        
        # Count co-occurrences (tags appearing on same bookmark)
        all_tags = list(tag_to_tweets.keys())
        for i, tag_a in enumerate(all_tags):
            for tag_b in all_tags[i+1:]:
                common = tag_to_tweets[tag_a] & tag_to_tweets[tag_b]
                if len(common) >= 3:
                    cooccur[tag_a][tag_b] = len(common)
                    cooccur[tag_b][tag_a] = len(common)
        
        # Group into clusters
        clusters = []
        used_tags = set()
        
        for tag in sorted(all_tags, key=lambda t: len(tag_to_tweets[t]), reverse=True):
            if tag in used_tags:
                continue
            
            cluster_tags = [tag]
            used_tags.add(tag)
            
            # Find all tags that co-occur >= 3 times with this tag
            for other_tag in cooccur[tag]:
                if other_tag not in used_tags and cooccur[tag][other_tag] >= 3:
                    cluster_tags.append(other_tag)
                    used_tags.add(other_tag)
            
            if len(cluster_tags) >= 2:
                # Get sample tweets
                common_tweets = tag_to_tweets[cluster_tags[0]]
                for ct in cluster_tags[1:]:
                    common_tweets &= tag_to_tweets[ct]
                
                sample_rows = conn.execute(
                    "SELECT tweet_text FROM bookmarks WHERE tweet_id IN (" +
                    ",".join(["?"] * len(common_tweets)) + ") LIMIT 3",
                    list(common_tweets)
                ).fetchall()
                sample_tweets = [r["tweet_text"] for r in sample_rows]
                
                clusters.append({
                    "cluster_name": cluster_tags[0],
                    "tags": cluster_tags,
                    "count": len(common_tweets),
                    "sample_tweets": sample_tweets,
                })
        
        # Sort by size
        clusters.sort(key=lambda c: c["count"], reverse=True)
        return clusters
    finally:
        if own_conn:
            conn.close()


def author_affinity(db_path: str, _conn: sqlite3.Connection | None = None) -> list[dict]:
    """Rank authors by engagement (number of bookmarks saved from them)."""
    own_conn = _conn is None
    conn = _conn or sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    try:
        # Get author stats
        rows = conn.execute(
            """
            SELECT author_handle, COUNT(*) as bookmark_count
            FROM bookmarks
            GROUP BY author_handle
            ORDER BY bookmark_count DESC
            """
        ).fetchall()
        
        authors = []
        for row in rows:
            handle = row["author_handle"]
            
            # Get top tags for this author
            tag_rows = conn.execute(
                """
                SELECT value as tag, COUNT(*) as cnt
                FROM bookmarks, json_each(tags)
                WHERE author_handle = ?
                GROUP BY value
                ORDER BY cnt DESC
                LIMIT 5
                """,
                (handle,),
            ).fetchall()
            top_tags = [{"tag": r["tag"], "count": r["cnt"]} for r in tag_rows]
            
            # Get sample tweets
            sample_rows = conn.execute(
                "SELECT tweet_text FROM bookmarks WHERE author_handle = ? ORDER BY synced_at DESC LIMIT 3",
                (handle,),
            ).fetchall()
            sample_tweets = [r["tweet_text"] for r in sample_rows]
            
            authors.append({
                "author_handle": handle,
                "bookmark_count": row["bookmark_count"],
                "top_tags": top_tags,
                "sample_tweets": sample_tweets,
            })
        
        return authors
    finally:
        if own_conn:
            conn.close()


def interest_timeline(db_path: str, _conn: sqlite3.Connection | None = None) -> list[dict]:
    """Show how interests shift over time. Group bookmarks by month."""
    own_conn = _conn is None
    conn = _conn or sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    try:
        # Group by month
        rows = conn.execute(
            """
            SELECT 
                substr(bookmarked_at, 1, 7) as month,
                tags
            FROM bookmarks
            WHERE bookmarked_at IS NOT NULL
            ORDER BY month
            """
        ).fetchall()
        
        monthly_data = defaultdict(lambda: {"total": 0, "tags": defaultdict(int)})
        
        for row in rows:
            month = row["month"]
            tags = json.loads(row["tags"]) if row["tags"] else []
            monthly_data[month]["total"] += 1
            for tag in tags:
                monthly_data[month]["tags"][tag] += 1
        
        timeline = []
        for month in sorted(monthly_data.keys()):
            data = monthly_data[month]
            sorted_tags = sorted(
                data["tags"].items(), key=lambda x: x[1], reverse=True
            )[:3]
            top_tags = [{"tag": t[0], "count": t[1]} for t in sorted_tags]
            
            timeline.append({
                "month": month,
                "top_tags": top_tags,
                "total": data["total"],
            })
        
        return timeline
    finally:
        if own_conn:
            conn.close()


def word_frequency(db_path: str, top_n: int = 50, min_length: int = 4) -> list[dict]:
    """
    Extract the most frequently used words across all bookmark summaries and tweet texts.
    
    Args:
        db_path: Path to SQLite database
        top_n: Number of top words to return (default 50)
        min_length: Minimum word length to include (default 4)
    
    Returns:
        List of dicts with keys: word, count, in_summaries, in_tweets
    """
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    try:
        # Get all summaries and tweet texts
        rows = conn.execute(
            "SELECT summary, tweet_text FROM bookmarks WHERE summary IS NOT NULL OR tweet_text IS NOT NULL"
        ).fetchall()
        
        # Track counts
        total_counts = Counter()
        summary_counts = Counter()
        tweet_counts = Counter()
        
        for row in rows:
            summary = row["summary"] or ""
            tweet_text = row["tweet_text"] or ""
            
            # Tokenize: split on whitespace and punctuation, lowercase
            summary_words = _tokenize(summary)
            tweet_words = _tokenize(tweet_text)

            # Filter by min_length and stopwords
            summary_filtered = [
                w for w in summary_words
                if len(w) >= min_length and w not in STOPWORDS
            ]
            tweet_filtered = [
                w for w in tweet_words
                if len(w) >= min_length and w not in STOPWORDS
            ]

            # Count actual occurrences (not just document presence)
            summary_counts.update(summary_filtered)
            tweet_counts.update(tweet_filtered)
            total_counts.update(summary_filtered + tweet_filtered)
        
        # Build result list
        results = []
        for word, count in total_counts.most_common(top_n):
            results.append({
                "word": word,
                "count": count,
                "in_summaries": summary_counts.get(word, 0),
                "in_tweets": tweet_counts.get(word, 0),
            })
        
        return results
    finally:
        conn.close()


def _tokenize(text: str) -> list[str]:
    """Tokenize text into lowercase words, removing punctuation."""
    # Split on non-alphanumeric characters
    words = re.split(r'[^a-zA-Z0-9]+', text.lower())
    # Filter out empty strings
    return [w for w in words if w]


def reading_digest(db_path: str) -> dict:
    """Generate a high-level digest of bookmark statistics."""
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    try:
        # Total bookmarks
        total = conn.execute("SELECT COUNT(*) FROM bookmarks").fetchone()[0]
        
        # Date range
        date_rows = conn.execute(
            "SELECT MIN(bookmarked_at) as first, MAX(bookmarked_at) as last "
            "FROM bookmarks WHERE bookmarked_at IS NOT NULL"
        ).fetchone()
        
        # Top topics (tags)
        tag_rows = conn.execute(
            """
            SELECT value as tag, COUNT(*) as cnt
            FROM bookmarks, json_each(tags)
            GROUP BY value
            ORDER BY cnt DESC
            LIMIT 10
            """
        ).fetchall()
        top_topics = [{"tag": r["tag"], "count": r["cnt"]} for r in tag_rows]
        
        # Top authors
        author_rows = conn.execute(
            """
            SELECT author_handle, COUNT(*) as cnt
            FROM bookmarks
            GROUP BY author_handle
            ORDER BY cnt DESC
            LIMIT 5
            """
        ).fetchall()
        top_authors = [{"author_handle": r["author_handle"], "count": r["cnt"]} for r in author_rows]
        
        return {
            "total_bookmarks": total,
            "date_range": {
                "first": date_rows["first"],
                "last": date_rows["last"],
            },
            "top_topics": top_topics,
            "top_authors": top_authors,
            "clusters": topic_clusters(db_path, _conn=conn),
            "monthly_trend": interest_timeline(db_path, _conn=conn),
        }
    finally:
        conn.close()


def _format_clusters(clusters: list[dict]) -> None:
    """Print topic clusters in human-readable format."""
    if not clusters:
        print("No topic clusters found (need at least 3 co-occurring tags).\n")
        return
    
    print(f"Found {len(clusters)} topic clusters:\n")
    for i, c in enumerate(clusters, 1):
        print(f"Cluster {i}: {c['cluster_name']}")
        print(f"  Tags: {', '.join(c['tags'])}")
        print(f"  Bookmarks: {c['count']}")
        if c['sample_tweets']:
            print("  Sample tweets:")
            for t in c['sample_tweets']:
                print(f"    - {t[:80]}...")
        print()


def _format_authors(authors: list[dict]) -> None:
    """Print author affinity in human-readable format."""
    if not authors:
        print("No authors found.\n")
        return
    
    print(f"Found {len(authors)} authors:\n")
    for a in authors:
        print(f"@{a['author_handle']}: {a['bookmark_count']} bookmarks")
        if a['top_tags']:
            tags = ", ".join([f"{t['tag']} ({t['count']})" for t in a['top_tags'][:3]])
            print(f"  Top tags: {tags}")
        print()


def _format_timeline(timeline: list[dict]) -> None:
    """Print interest timeline in human-readable format."""
    if not timeline:
        print("No timeline data found.\n")
        return
    
    print(f"Interest timeline ({len(timeline)} months):\n")
    for entry in timeline:
        print(f"{entry['month']}: {entry['total']} bookmarks")
        if entry['top_tags']:
            tags = ", ".join([f"{t['tag']} ({t['count']})" for t in entry['top_tags']])
            print(f"  Top tags: {tags}")
        print()


def _format_words(words: list[dict]) -> None:
    """Print word frequency analysis in human-readable format."""
    if not words:
        print("No words found.\n")
        return
    
    print(f"Top {len(words)} Words by Frequency:\n")
    print(f"{'Word':<20} {'Count':>6} {'In Summaries':>14} {'In Tweets':>11}")
    print("-" * 55)
    for w in words:
        print(f"{w['word']:<20} {w['count']:>6} {w['in_summaries']:>14} {w['in_tweets']:>11}")
    print()


def _format_digest(digest: dict) -> None:
    """Print reading digest in human-readable format."""
    print(f"Reading Digest")
    print(f"==============\n")
    print(f"Total bookmarks: {digest['total_bookmarks']}")
    
    if digest['date_range']['first']:
        print(f"Date range: {digest['date_range']['first']} to {digest['date_range']['last']}")
    
    print(f"\nTop Topics:")
    for t in digest['top_topics']:
        print(f"  {t['tag']}: {t['count']}")
    
    print(f"\nTop Authors:")
    for a in digest['top_authors']:
        print(f"  @{a['author_handle']}: {a['count']}")
    
    print()
    _format_clusters(digest['clusters'])
    _format_timeline(digest['monthly_trend'])


def main():
    parser = argparse.ArgumentParser(description="Analyze bookmark insights")
    parser.add_argument("--db", default=None, help="Path to SQLite database")
    parser.add_argument("--clusters", action="store_true", help="Show topic clusters only")
    parser.add_argument("--authors", action="store_true", help="Show author affinity only")
    parser.add_argument("--timeline", action="store_true", help="Show interest timeline only")
    parser.add_argument("--words", action="store_true", help="Show word frequency analysis only")
    parser.add_argument("--json", action="store_true", help="Output as JSON")
    args = parser.parse_args()
    
    db_path = get_db_path(args.db)
    
    if not Path(db_path).exists():
        print(f"Database not found: {db_path}")
        print("Run bookmarks_sync.py first to create it.")
        import sys
        sys.exit(1)
    
    if args.clusters:
        result = topic_clusters(db_path)
        if args.json:
            print(json.dumps({"clusters": result}, ensure_ascii=False))
        else:
            _format_clusters(result)
    
    elif args.authors:
        result = author_affinity(db_path)
        if args.json:
            print(json.dumps({"authors": result}, ensure_ascii=False))
        else:
            _format_authors(result)
    
    elif args.timeline:
        result = interest_timeline(db_path)
        if args.json:
            print(json.dumps({"timeline": result}, ensure_ascii=False))
        else:
            _format_timeline(result)
    
    elif args.words:
        result = word_frequency(db_path)
        if args.json:
            print(json.dumps({"word_frequency": result}, ensure_ascii=False))
        else:
            _format_words(result)
    
    else:
        # Full digest
        result = reading_digest(db_path)
        if args.json:
            print(json.dumps(result, ensure_ascii=False))
        else:
            _format_digest(result)


if __name__ == "__main__":
    main()
