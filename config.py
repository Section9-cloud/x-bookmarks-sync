"""Shared configuration for X-dex."""

import logging
import os
import sys
from pathlib import Path

from dotenv import load_dotenv

# Fix Windows console encoding
if sys.platform == "win32":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

SCRIPT_DIR = Path(__file__).resolve().parent

# Load .env once
load_dotenv(SCRIPT_DIR / ".env")

# ---------------------------------------------------------------------------
# Shared constants
# ---------------------------------------------------------------------------

DEFAULT_CUTOFF_DATE = "2025-01-01"
DEFAULT_DB_PATH = "bookmarks.db"
DEFAULT_DASHBOARD_PORT = 8501


def get_cutoff_date() -> str:
    """Get cutoff date from CUTOFF_DATE env var, or default."""
    return os.getenv("CUTOFF_DATE", DEFAULT_CUTOFF_DATE)


def get_db_path(cli_db: str | None = None) -> str:
    """Resolve database path from CLI arg, DB_PATH env var, or default."""
    db_path = cli_db or os.getenv("DB_PATH", DEFAULT_DB_PATH)
    if not os.path.isabs(db_path):
        db_path = str(SCRIPT_DIR / db_path)
    return db_path


# ---------------------------------------------------------------------------
# Logging
# ---------------------------------------------------------------------------

def setup_logging(verbose: bool = False):
    """Configure logging for all scripts."""
    level = logging.DEBUG if verbose else logging.INFO
    logging.basicConfig(
        level=level,
        format="%(levelname)s %(message)s",
        handlers=[logging.StreamHandler()],
    )
