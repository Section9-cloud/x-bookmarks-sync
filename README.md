# X-dex

Import your X/Twitter bookmarks, enrich them with AI summaries and tags, and browse everything through a local dashboard.

## What it does

You export your bookmarks from X (using a free browser tool), then X-dex:

1. **Normalizes** 3 different export formats into a single schema
2. **Fetches full tweet text** via syndication API / Nitter / Selenium fallback chain
3. **Fetches linked articles** and extracts their content with BeautifulSoup
4. **Summarizes + auto-tags** each bookmark using your choice of AI (OpenAI, Anthropic, Ollama, or any OpenAI-compatible endpoint)
5. **Stores everything in SQLite** with indexed columns for fast queries

Then you can browse your collection through:

- A **web dashboard** with charts, tag cloud, full-text search, and paginated browser
- **CLI queries** (`--tag`, `--search`, `--recent`, `--stats`)
- **Markdown export** with per-tag indexes (great for Obsidian, grep, or AI agents)

## Quick Start

> Requires **Python 3.11+**

### Step 1: Export your bookmarks from X

You need a JSON file of your bookmarks. Pick one of these free tools:

| Tool | How | Richness |
|------|-----|----------|
| [twitter-web-exporter](https://github.com/prinsss/twitter-web-exporter) | Install as Tampermonkey script, go to your Bookmarks page on X, click Export | Full metadata (dates, author info, linked URLs) |
| [gd3kr bookmarks script](https://gist.github.com/gd3kr/844db5ffad3288e42423b2e53eb849e1) | Open DevTools console on X, paste the script, wait for it to finish | Basic (tweet text + URL only) |
| Chrome extensions | Search "X Bookmarks Exporter" in Chrome Web Store | Varies |

Save the exported file as `bookmarks.json` (or any name you like).

### Step 2: Install X-dex

```bash
git clone https://github.com/adrian-bnt/x-dex.git
cd x-dex
python -m venv venv
source venv/bin/activate  # or venv\Scripts\activate on Windows
pip install -r requirements.txt
```

Then install the package for your LLM provider:

```bash
pip install openai          # for OpenAI or OpenAI-compatible endpoints
pip install anthropic       # for Anthropic/Claude
# Ollama needs no extra package — just install from ollama.com
```

### Step 3: Configure your LLM

```bash
cp .env.example .env
```

Edit `.env` and uncomment the block for your provider. Example for Ollama (free, runs locally):

```env
LLM_PROVIDER=ollama
LLM_MODEL=llama3
```

For OpenAI:

```env
LLM_PROVIDER=openai
LLM_API_KEY=sk-your-key-here
LLM_MODEL=gpt-4o-mini
```

### Step 4: Import and summarize

```bash
# Test with 5 bookmarks first
python bookmarks_sync.py --import bookmarks.json --limit 5

# Then import everything
python bookmarks_sync.py --import bookmarks.json
```

Example output:

```
Loaded 847 bookmarks from bookmarks.json
  Detected format: twitter-web-exporter (full metadata)
LLM: openai / gpt-4o-mini
  [1] Fetching tweet 1893682... (@elonmusk)...
    Full text: 280 chars, date: 2025-07-15
    Fetching article: https://example.com/article...
    Summary: 3 tags [ai, startups, funding]
  [2] Fetching tweet 1893691... (@karpathy)...
    ...
```

### Step 5: Browse your bookmarks

```bash
# Web dashboard (opens browser automatically)
python dashboard.py

# CLI stats
python query.py --stats

# Search
python query.py --search "machine learning"

# Browse by tag
python query.py --tag ai

# Export to Markdown files
python export_md.py
```

**CLI stats output:**

```
Total bookmarks:    847
With summary:       823
With linked URL:    412
Fetch failed:       3

Top tags:
  ai: 156
  programming: 98
  startups: 87
  crypto: 64
  design: 45
```

**Dashboard:** Dark-themed web UI at `http://localhost:8501` with stat cards, bookmarks-over-time chart, interactive tag cloud, top authors breakdown, full-text search, and paginated bookmark browser.

## LLM Providers

| Provider | `LLM_PROVIDER` | Needs API Key? | Example Model |
|----------|----------------|----------------|---------------|
| OpenAI | `openai` | Yes | `gpt-4o-mini` |
| Anthropic | `anthropic` | Yes | `claude-haiku-4-5-20241022` |
| Ollama | `ollama` | No (local) | `llama3` |
| OpenAI-compatible | `openai-compat` | Yes | Any compatible endpoint |

Ollama runs entirely on your machine -- no API key, no cost. Install from [ollama.com](https://ollama.com), pull a model (`ollama pull llama3`), and set `LLM_PROVIDER=ollama` in `.env`.

## CLI Reference

### bookmarks_sync.py -- Import and summarize

| Flag | Description |
|------|-------------|
| `--import FILE` | Path to exported bookmarks JSON |
| `--limit N` | Process at most N new bookmarks |
| `--dry-run` | Parse and fetch but skip LLM calls and DB writes |
| `--retry-failed` | Re-attempt fetch for previously failed articles |
| `--retry-limit N` | Max number of failed bookmarks to retry |
| `--reprocess` | Re-process existing bookmarks (resolve URLs, re-fetch, re-summarize) |
| `--delay SECS` | Seconds between LLM API calls (default: 1.0) |
| `--health` | Print data-quality health report and exit |
| `--db PATH` | Override database path |

### query.py -- Search and query

| Flag | Description |
|------|-------------|
| `--tag TAG` | Find bookmarks with a specific tag |
| `--search TERM` | Full-text search across summaries, tweets, titles |
| `--recent N` | Show N most recent bookmarks |
| `--author HANDLE` | Find bookmarks from a specific author |
| `--stats` | Database statistics overview |
| `--tags-list` | List all tags with counts |
| `--authors-list` | List all authors with bookmark counts |
| `--export` | Export all bookmarks as JSON |
| `--csv` | Export as CSV |
| `--json` | Machine-readable JSON output |
| `--limit N` | Limit number of results |

### dashboard.py -- Web UI

| Flag | Description |
|------|-------------|
| `--port PORT` | Server port (default: 8501) |
| `--db PATH` | Override database path |
| `--no-open` | Don't auto-open the browser |

### export_md.py -- Markdown export

| Flag | Description |
|------|-------------|
| `--out DIR` | Output directory (default: `./bookmarks/`) |
| `--db PATH` | Override database path |
| `--summary-report` | Generate a summary report (REPORT.md) only |

## Supported Export Formats

**Format A -- twitter-web-exporter (recommended)**
Full GraphQL response with tweet IDs, author info, full text, and linked article URLs. Richest metadata.

**Format B -- Simple `{text, url}` (gd3kr gist)**
Minimal format with tweet text and URL. X-dex extracts the tweet ID from the URL and fetches full content automatically.

**Format C -- Chrome extension exports**
Various field name conventions (`full_text`/`content`, `username`/`screen_name`, nested `user` objects). The normalizer handles all common variations.

## License

MIT
