"""Retired compatibility stub for the legacy session BM25 index.

The repository has no active callers. Keep this import path inert so external
legacy imports fail closed without retaining a per-user in-memory index.
"""
import logging
from typing import Dict, List

logger = logging.getLogger(__name__)


def search(user_id: str, query: str, k: int = 5) -> List[Dict]:
    """Return no results; the legacy BM25 index has been retired."""
    logger.warning("bm25_search: legacy index retired")
    return []
