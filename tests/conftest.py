"""
pytest configuration — registers custom marks and shared fixtures.

Marks:
  integration  — requires demo T212 API key + internet; skip in CI unless T212_API_KEY set
"""
import pytest


def pytest_configure(config):
    config.addinivalue_line(
        "markers",
        "integration: requires live demo T212 API credentials and internet access",
    )
