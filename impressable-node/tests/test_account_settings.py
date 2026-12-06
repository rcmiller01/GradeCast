import json
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from cryptography.fernet import Fernet
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from app.api import routes_account_settings as routes
from app.models.db_models import ProviderCredential


def test_gcd_search_uses_selected_catalog_and_read_only_limits(monkeypatch):
    from app.services import gcd_catalog_search
    seen = {}
    connection = MagicMock()
    cursor = connection.cursor.return_value.__enter__.return_value
    cursor.fetchall.return_value = []
    def connect(**config):
        seen.update(config)
        return connection
    monkeypatch.setattr(gcd_catalog_search.psycopg2, "connect", connect)
    monkeypatch.setenv("GCD_DATABASE_URL", "postgresql://catalog_reader@127.0.0.1:5544/gcd_candidate")
    assert routes.gcd_search("Synthetic", "1") == []
    assert seen["dbname"] == "gcd_candidate" and seen["port"] == "5544"
    assert seen["connect_timeout"] == 3 and "default_transaction_read_only=on" in seen["options"]
    sql, params = cursor.execute.call_args.args
    assert 'LOWER(i.number) = LOWER(%s)' in sql and 'i.number LIKE' not in sql
    assert params == ['%Synthetic%', '1'] and 'LIMIT 20' in sql
    connection.close.assert_called_once()
    monkeypatch.setenv("GCD_DATABASE_URL", "invalid-url")
    with pytest.raises(Exception): routes.gcd_search("Synthetic", "1")


def test_web_catalog_literal_text_optional_number_and_connection_cleanup(monkeypatch):
    from app.services import gcd_catalog_search
    monkeypatch.setenv('GCD_DATABASE_URL', 'postgresql://catalog_reader@localhost/gcd_candidate')
    connection = MagicMock()
    cursor = connection.cursor.return_value.__enter__.return_value
    cursor.fetchall.return_value = [{'id': 7, 'series_name': 'Synthetic', 'number': '1',
        'publisher_name': None, 'year_began': 2000, 'publication_date': '2000', 'variant_name': 'Variant A'}]
    monkeypatch.setattr(gcd_catalog_search.psycopg2, 'connect', lambda **kwargs: connection)
    rows = routes.gcd_search('100%_Test', ' ')
    sql, params = cursor.execute.call_args.args
    assert params == ['%100\\%\\_Test%'] and 'LOWER(i.number)' not in sql
    assert rows == [{'gcd_id': '7', 'title': 'Synthetic', 'issue_number': '1', 'publisher': 'Unknown',
        'year': 2000, 'publication_date': '2000', 'variant': 'Variant A', 'source': 'gcd'}]
    cursor.execute.side_effect = RuntimeError('synthetic query error')
    with pytest.raises(RuntimeError): routes.gcd_search('Synthetic', ' 1A ')
    assert cursor.execute.call_args.args[1] == ['%Synthetic%', '1A']
    assert connection.close.call_count == 2


@pytest.fixture
def account(tmp_path, monkeypatch):
    engine = create_engine(f"sqlite:///{tmp_path / 'settings.sqlite'}", connect_args={"check_same_thread": False})
    ProviderCredential.__table__.create(engine)
    sessions = sessionmaker(bind=engine)
    identity = {"user_id": "alice"}
    def db():
        with sessions() as session:
            yield session
    app = FastAPI()
    app.include_router(routes.router)
    app.dependency_overrides[routes.get_current_user] = lambda: identity
    app.dependency_overrides[routes.get_db] = db
    monkeypatch.setenv("PROVIDER_KEY_ENCRYPTION_KEY", Fernet.generate_key().decode())
    return SimpleNamespace(app=app, sessions=sessions, identity=identity)


@pytest.mark.asyncio
async def test_keys_encrypted_owner_scoped_masked_and_removable(account):
    key = "sk-or-v1-" + "synthetic-test-only-" * 3
    async with AsyncClient(transport=ASGITransport(app=account.app), base_url="http://test") as client:
        result = await client.put('/account-settings/openrouter', json={"key": key})
        assert result.status_code == 200
        assert result.json()["state"] == "valid"            # checked with the provider before it is stored (M2.10)
        assert result.json()["runtime_enabled"] is True
        assert key not in result.text
        assert result.headers["cache-control"] == "no-store"
        with account.sessions() as db:
            row = db.get(ProviderCredential, ("alice", "openrouter"))
            assert row.ciphertext != key and key not in row.ciphertext
            assert routes.vault().decrypt(row.ciphertext.encode()).decode() == key
        account.identity["user_id"] = "bob"
        assert not (await client.get('/account-settings/openrouter')).json()["configured"]
        await client.delete('/account-settings/openrouter')
        account.identity["user_id"] = "alice"
        assert (await client.get('/account-settings/openrouter')).json()["configured"]
        assert not (await client.delete('/account-settings/openrouter')).json()["configured"]


@pytest.mark.asyncio
async def test_vault_fails_closed_and_does_not_echo_invalid_secrets(account, monkeypatch):
    async with AsyncClient(transport=ASGITransport(app=account.app), base_url="http://test") as client:
        for body in ({"key":"sensitive-invalid-value"}, [], {"key":123}, {"key":"x"*2000}):
            result = await client.put('/account-settings/openrouter', json=body)
            assert result.status_code in (422, 413)
            assert 'sensitive-invalid-value' not in result.text
        monkeypatch.delenv("PROVIDER_KEY_ENCRYPTION_KEY")
        assert not (await client.get('/account-settings/openrouter')).json()["storage_available"]
        assert (await client.put('/account-settings/openrouter', json={"key":"sk-or-v1-"+"x"*30})).status_code == 503
        with account.sessions() as db:
            assert db.query(ProviderCredential).count() == 0


@pytest.mark.asyncio
async def test_gcd_text_search_bounds_errors_and_dealer_capability(account, monkeypatch):
    calls = []
    def search(query, issue):
        calls.append((query, issue))
        return [{"gcd_id":"123", "title":"Synthetic issue", "source":"gcd"}]
    monkeypatch.setattr(routes, 'gcd_search', search)
    monkeypatch.setenv('DEALER_USER_IDS', 'bob')
    async with AsyncClient(transport=ASGITransport(app=account.app), base_url="http://test") as client:
        assert not (await client.get('/account-settings/capabilities')).json()['dealer_import']
        account.identity['user_id']='bob'
        assert (await client.get('/account-settings/capabilities')).json()['dealer_import']
        result=await client.get('/account-settings/gcd-search', params={'query':' Batman ', 'issue_number':'1'})
        assert result.json()['results'][0]['source']=='gcd' and calls==[('Batman','1')]
        assert (await client.get('/account-settings/gcd-search', params={'query':'a'})).status_code==422
        assert (await client.get('/account-settings/gcd-search', params={'query':' '*3})).status_code==422
        def unavailable(*args): raise RuntimeError('private database connection details')
        monkeypatch.setattr(routes,'gcd_search',unavailable)
        result=await client.get('/account-settings/gcd-search', params={'query':'Batman'})
        assert result.status_code==503 and 'private database' not in result.text


@pytest.mark.asyncio
async def test_settings_require_authentication(account, monkeypatch):
    monkeypatch.delenv('JWT_SECRET_KEY', raising=False)
    monkeypatch.setattr(routes, 'get_cognito_service', lambda: SimpleNamespace(enabled=False))
    app=FastAPI(); app.include_router(routes.router)
    app.dependency_overrides[routes.get_db] = account.app.dependency_overrides[routes.get_db]
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        for path in ('openrouter','capabilities','gcd-search?query=Batman'):
            assert (await client.get('/account-settings/'+path)).status_code in (401,403)
        assert (await client.get('/account-settings/openrouter', headers={'X-User-Id':'alice'})).status_code==401
        assert (await client.get('/account-settings/openrouter', headers={'Authorization':'Bearer fake-token'})).status_code==401


def test_credential_migration_matches_orm(tmp_path):
    import importlib.util
    from pathlib import Path
    from sqlalchemy import inspect
    from alembic.migration import MigrationContext
    from alembic.operations import Operations
    spec=importlib.util.spec_from_file_location('credential_migration',Path(__file__).resolve().parents[1]/'migrations/versions/016_provider_credentials.py')
    migration=importlib.util.module_from_spec(spec); spec.loader.exec_module(migration)
    engine=create_engine(f"sqlite:///{tmp_path / 'migration.sqlite'}")
    with engine.begin() as connection:
        migration.op=Operations(MigrationContext.configure(connection)); migration.upgrade()
        # Migration 037 (M2.10) adds what the live check found; 016 made the rest.
        later = {'state', 'checked_at', 'detail'}
        assert {c['name'] for c in inspect(connection).get_columns('provider_credentials')}==set(ProviderCredential.__table__.columns.keys()) - later
        migration.downgrade()
        assert inspect(connection).get_table_names()==[]
