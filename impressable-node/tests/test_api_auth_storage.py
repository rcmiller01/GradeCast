"""Focused API-key SQLite storage tests using generated temporary databases."""

from __future__ import annotations

import asyncio
import hashlib
import importlib.util
import os
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest
from unittest import mock

from fastapi import HTTPException


MODULE_PATH = Path(__file__).resolve().parents[1] / "app/core/api_auth.py"
SPEC = importlib.util.spec_from_file_location("api_auth_storage_under_test", MODULE_PATH)
assert SPEC and SPEC.loader
api_auth = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = api_auth
SPEC.loader.exec_module(api_auth)


class APIAuthStorageTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.db_path = Path(self.temp.name) / "nested" / "api_keys.db"
        self.environment = mock.patch.dict(
            os.environ, {api_auth.API_KEY_DB_PATH_ENV: str(self.db_path)}
        )
        self.environment.start()
        api_auth._rate_windows.clear()

    def tearDown(self) -> None:
        self.environment.stop()
        api_auth._rate_windows.clear()
        self.temp.cleanup()

    def test_fresh_import_performs_no_directory_or_sqlite_io(self) -> None:
        module_name = "api_auth_storage_fresh_import"
        fresh_spec = importlib.util.spec_from_file_location(module_name, MODULE_PATH)
        assert fresh_spec and fresh_spec.loader
        fresh = importlib.util.module_from_spec(fresh_spec)
        sys.modules[module_name] = fresh
        try:
            with (
                mock.patch.object(Path, "mkdir", side_effect=AssertionError("mkdir at import")),
                mock.patch.object(sqlite3, "connect", side_effect=AssertionError("sqlite at import")),
            ):
                fresh_spec.loader.exec_module(fresh)
        finally:
            sys.modules.pop(module_name, None)

    def test_legacy_path_is_preserved_without_override(self) -> None:
        with mock.patch.dict(os.environ, {api_auth.API_KEY_DB_PATH_ENV: ""}):
            self.assertEqual(
                api_auth._api_key_db_path(),
                MODULE_PATH.parent.parent / "data" / "api_keys.db",
            )

    def test_absolute_override_creates_only_temp_parent_and_schema(self) -> None:
        self.assertFalse(self.db_path.parent.exists())
        connection = api_auth._get_db()
        try:
            self.assertTrue(self.db_path.is_file())
            self.assertEqual(
                connection.execute("SELECT name FROM sqlite_master WHERE name='api_keys'").fetchone()[0],
                "api_keys",
            )
        finally:
            connection.close()

    def test_relative_override_is_rejected(self) -> None:
        with mock.patch.dict(os.environ, {api_auth.API_KEY_DB_PATH_ENV: "relative.db"}):
            with self.assertRaisesRegex(RuntimeError, "must be an absolute path"):
                api_auth._api_key_db_path()

    def test_schema_initialization_failure_closes_connection(self) -> None:
        class BrokenConnection:
            closed = False

            def execute(self, _statement: str) -> None:
                raise sqlite3.DatabaseError("synthetic schema failure")

            def close(self) -> None:
                self.closed = True

        broken = BrokenConnection()
        with mock.patch.object(api_auth.sqlite3, "connect", return_value=broken):
            with self.assertRaisesRegex(RuntimeError, "initialization failed"):
                api_auth._get_db()
        self.assertTrue(broken.closed)

    def test_missing_invalid_and_unknown_keys_return_expected_auth_results(self) -> None:
        self.assertIsNone(asyncio.run(api_auth.verify_api_key(None)))
        for value in ("invalid", "cgapi_" + "0" * 64):
            with self.assertRaises(HTTPException) as raised:
                asyncio.run(api_auth.verify_api_key(value))
            self.assertEqual(raised.exception.status_code, 401)

    def test_create_verify_list_and_revoke_semantics_use_temp_database(self) -> None:
        key, created = asyncio.run(api_auth.create_api_key("user-1", tier="pro", description="temp"))
        self.assertTrue(key.startswith("cgapi_"))
        self.assertEqual(created.tier, "pro")
        self.assertEqual(api_auth.hash_api_key(key), hashlib.sha256(key.encode()).hexdigest())

        verified = asyncio.run(api_auth.verify_api_key(key))
        self.assertIsNotNone(verified)
        assert verified is not None
        self.assertEqual(verified.user_id, "user-1")

        listed = asyncio.run(api_auth.list_user_keys("user-1"))
        self.assertEqual([item.key_id for item in listed], [created.key_id])
        self.assertTrue(asyncio.run(api_auth.revoke_api_key(created.key_id, "user-1")))
        with self.assertRaises(HTTPException) as raised:
            asyncio.run(api_auth.verify_api_key(key))
        self.assertEqual(raised.exception.status_code, 401)

    def test_user_cannot_revoke_or_list_another_users_key(self) -> None:
        key, created = asyncio.run(api_auth.create_api_key("user-1"))
        self.assertFalse(asyncio.run(api_auth.revoke_api_key(created.key_id, "user-2")))
        self.assertEqual(asyncio.run(api_auth.list_user_keys("user-2")), [])
        self.assertIsNotNone(asyncio.run(api_auth.verify_api_key(key)))
        self.assertEqual([item.key_id for item in asyncio.run(api_auth.list_user_keys("user-1"))], [created.key_id])

    def test_generated_database_stores_hash_not_raw_secret(self) -> None:
        key, _created = asyncio.run(api_auth.create_api_key("user-1"))
        with sqlite3.connect(self.db_path) as connection:
            stored = connection.execute("SELECT key_hash FROM api_keys").fetchone()[0]
        self.assertEqual(stored, hashlib.sha256(key.encode()).hexdigest())
        self.assertNotIn(key.encode(), self.db_path.read_bytes())

    def test_per_minute_limit_returns_429(self) -> None:
        key, _created = asyncio.run(api_auth.create_api_key("user-1"))
        with sqlite3.connect(self.db_path) as connection:
            connection.execute("UPDATE api_keys SET rate_limit_per_minute=1")
        self.assertIsNotNone(asyncio.run(api_auth.verify_api_key(key)))
        with self.assertRaises(HTTPException) as raised:
            asyncio.run(api_auth.verify_api_key(key))
        self.assertEqual(raised.exception.status_code, 429)

    def test_monthly_limit_returns_429_and_stale_month_resets(self) -> None:
        key, _created = asyncio.run(api_auth.create_api_key("user-1"))
        with sqlite3.connect(self.db_path) as connection:
            connection.execute("UPDATE api_keys SET rate_limit_per_month=1")
        self.assertIsNotNone(asyncio.run(api_auth.verify_api_key(key)))
        with self.assertRaises(HTTPException) as raised:
            asyncio.run(api_auth.verify_api_key(key))
        self.assertEqual(raised.exception.status_code, 429)

        api_auth._rate_windows.clear()
        with sqlite3.connect(self.db_path) as connection:
            connection.execute("UPDATE api_keys SET requests_this_month=999, month_key='2000-01'")
        reset = asyncio.run(api_auth.verify_api_key(key))
        assert reset is not None
        self.assertEqual(reset.requests_this_month, 1)


if __name__ == "__main__":
    unittest.main(verbosity=2)
