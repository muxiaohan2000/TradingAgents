"""
tests/integration/conftest.py

Shared skip guards for integration tests.
These tests require a real .env with demo T212 credentials.
Each integration test creates its own client and event loop via asyncio.run().
"""

import os
import pytest
from dotenv import load_dotenv

load_dotenv()

# ── Skip guard — applied to the whole integration package ────────────────────

def pytest_collection_modifyitems(config, items):
    """Skip all integration-marked tests when T212_API_KEY is not set."""
    if not os.getenv("T212_API_KEY"):
        skip_reason = pytest.mark.skip(
            reason="T212_API_KEY not in .env — skipping integration tests"
        )
        for item in items:
            if "integration" in item.keywords:
                item.add_marker(skip_reason)
