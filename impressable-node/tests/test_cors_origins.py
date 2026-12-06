"""Which web addresses the API accepts browser requests from (alpha plan M3, 3.3, 12 Nov 2026).

The list in code is for development on one machine only. A deployment names its own addresses in
CORS_ALLOWED_ORIGINS (or BETA_ALLOWED_ORIGINS); none of the owner's domains is written into the code
that will be published.
"""
from urllib.parse import urlparse

from app import main


def test_the_addresses_written_into_the_code_are_this_machines_only():
    assert main.ALLOWED_ORIGINS
    assert {urlparse(origin).hostname for origin in main.ALLOWED_ORIGINS} <= {"localhost", "127.0.0.1"}


def test_a_deployment_names_its_own_addresses(monkeypatch):
    monkeypatch.setenv("CORS_ALLOWED_ORIGINS", "https://app.example.test, https://other.example.test")
    assert main._env_origins("CORS_ALLOWED_ORIGINS") == {"https://app.example.test", "https://other.example.test"}
