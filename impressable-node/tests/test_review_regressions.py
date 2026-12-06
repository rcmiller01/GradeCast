"""Regression checks from the September 9–19 change review; synthetic data only."""
import importlib.util
from contextlib import contextmanager
from datetime import date, datetime
from io import StringIO
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import JSON, create_engine
from sqlalchemy.orm import sessionmaker

from app.api import collection as collection_api
from app.api import routes_premium_jobs as jobs
from app.models.db_models import Collection
from app.services import postgres_collection_service as service
from app.services.portfolio import build_portfolio


def test_collection_migration_targets_real_table_and_fits_revision_column():
    path = Path(__file__).parents[1] / 'migrations/versions/024_collection_job_id_and_grade_source_premium.py'
    spec = importlib.util.spec_from_file_location('collection_migration_review', path)
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)
    output = StringIO()
    context = MigrationContext.configure(dialect_name='postgresql', opts={'as_sql': True, 'output_buffer': output})
    with Operations.context(context):
        migration.upgrade()
    sql = output.getvalue()
    assert 'ALTER TABLE collections ADD COLUMN job_id' in sql
    assert 'CREATE UNIQUE INDEX ix_collections_job_id ON collections' in sql
    assert len(migration.revision) <= 32


def test_upsert_returns_readable_item_preserves_owner_and_deduplicates(monkeypatch):
    # Use the ORM's real transaction/expiration behavior, rather than mocks.
    monkeypatch.setattr(Collection.__table__.c.tags, 'type', JSON())
    monkeypatch.setattr(Collection.__table__.c.cover_embedding, 'type', JSON())
    engine = create_engine('sqlite://')
    Collection.__table__.create(engine)
    factory = sessionmaker(bind=engine)  # expire_on_commit=True, as in production

    @contextmanager
    def session():
        with factory() as db:
            with db.begin():
                yield db

    monkeypatch.setattr(service, 'get_db_session', session)
    svc = service.PostgresCollectionService()
    key = str(uuid4())
    first = svc.upsert_by_job_id('owner', key, 'Comic', grade=8.5, extra_data={'kept': True})
    second = svc.upsert_by_job_id('owner', key, 'Comic', grade=9, extra_data={'new': True})
    assert first.id == second.id
    assert float(second.grade) == 9
    assert second.extra_data == {'kept': True, 'new': True}
    with pytest.raises(ValueError, match='another collection owner'):
        svc.upsert_by_job_id('other', key, 'Stolen')
    with factory() as db:
        assert db.query(Collection).count() == 1
        assert db.query(Collection).one().user_id == 'owner'
    engine.dispose()


def test_portfolio_carries_each_copy_and_uses_last_update_of_day():
    items = [SimpleNamespace(id=key, title=key, issue_number='1', fmv_value=None) for key in ['a', 'b', 'c']]
    def snapshot(key, day, value, hour=0):
        return SimpleNamespace(collection_item_id=key, recorded_at=datetime(2026, 9, day, hour), value=value)
    result = build_portfolio(items, [snapshot('a', 1, 10), snapshot('b', 2, 20),
                                    snapshot('a', 3, 11), snapshot('a', 3, 12, 12)], today=date(2026, 9, 4))
    assert result['total_value'] == 32
    assert [p['value'] for p in result['history'][-4:]] == [10, 30, 32, 32]
    assert all(p['is_estimate'] for p in result['history'])  # c has no valuation
    assert result['history'][0]['value'] == 0  # no future prices backfilled


def test_portfolio_zero_prior_value_and_thirty_day_window():
    item = SimpleNamespace(id='a', title='A', issue_number='1', fmv_value=None)
    rows = [SimpleNamespace(collection_item_id='a', recorded_at=datetime(2026, 8, 20), value=0),
            SimpleNamespace(collection_item_id='a', recorded_at=datetime(2026, 9, 19), value=10)]
    result = build_portfolio([item], rows, today=date(2026, 9, 19))
    assert result['gainers'][0]['delta'] == 10
    assert result['gainers'][0]['delta_pct'] is None


def test_portfolio_current_total_is_not_estimated_when_a_price_exists():
    item = SimpleNamespace(id='a', title='A', issue_number='1', fmv_value=None)
    rows = [SimpleNamespace(collection_item_id='a', recorded_at=datetime(2026, 9, 19), value=10)]

    result = build_portfolio([item], rows, today=date(2026, 9, 19))

    assert result['is_estimate'] is False
    assert result['history'][0]['is_estimate'] is True
    assert result['history'][-1]['is_estimate'] is False


@pytest.mark.asyncio
async def test_add_collection_uses_normalized_owner_for_usage(monkeypatch):
    owners = []
    created = SimpleNamespace(display_name='A #1', to_dict=lambda: {'id': 'item'})
    collection_service = SimpleNamespace(add_item=lambda **kwargs: (
        owners.append(kwargs['user_id']) or created
    ))
    usage_service = SimpleNamespace(increment_book_count=lambda owner: (
        owners.append(owner) or False
    ))
    monkeypatch.setattr(collection_api, 'get_collection_service', lambda: collection_service)
    monkeypatch.setattr(collection_api, 'get_usage_service', lambda: usage_service)
    item = SimpleNamespace(
        title='A', issue_number='1', publisher=None, year=None, volume=None,
        variant=None, gcd_issue_id=None, state='owned', notes=None, tags=[],
    )

    await collection_api.add_collection_item(item, user={'sub': 'owner'})

    assert owners == ['owner', 'owner']


@pytest.mark.asyncio
async def test_add_collection_coerces_auth_claims_at_soft_unlock_threshold(monkeypatch):
    created = SimpleNamespace(display_name='A #1', to_dict=lambda: {'id': 'item'})
    collection_service = SimpleNamespace(add_item=lambda **_kwargs: created)

    class UsageService:
        @staticmethod
        def increment_book_count(_owner):
            return True

        @staticmethod
        def check_and_activate_soft_unlock(account):
            assert account.user_id == 'owner'
            assert account.email == 'owner@example.test'
            return account, True

    monkeypatch.setattr(collection_api, 'get_collection_service', lambda: collection_service)
    monkeypatch.setattr(collection_api, 'get_usage_service', UsageService)
    item = SimpleNamespace(
        title='A', issue_number='1', publisher=None, year=None, volume=None,
        variant=None, gcd_issue_id=None, state='owned', notes=None, tags=[],
    )

    response = await collection_api.add_collection_item(
        item,
        user={'sub': 'owner', 'email': 'owner@example.test'},
    )

    assert response['soft_unlock_activated'] is True


@pytest.mark.parametrize('grade', [None, '', 'NaN', 'Infinity', -1, 11])
def test_autosave_rejects_invalid_final_grade(grade):
    assert not jobs._is_grade_eligible_final_result({'grading_status': 'final', 'current_grade': grade})


def test_invalid_canonical_grade_does_not_fall_back_to_another_field():
    result = {'grading_status': 'final', 'current_grade': 0, 'final_grade': 8.5}
    assert not jobs._is_grade_eligible_final_result(result)


def test_zero_confidence_is_preserved():
    assert jobs._final_result_confidence({'grade_confidence': 0, 'confidence': .9}) == 0


def test_collection_retry_checks_ownership_before_saving(monkeypatch):
    monkeypatch.setattr(jobs.job_store, 'get_job', lambda _: {'user_id': 'owner'})
    monkeypatch.setattr(jobs, 'sync_finalized_grade_to_collection', lambda _: pytest.fail('foreign save'))
    with pytest.raises(jobs.HTTPException) as exc:
        jobs.save_job_to_collection('job', user={'sub': 'other'}, x_user_id=None)
    assert exc.value.status_code in {403, 404}


def test_collection_retry_reports_temporary_result_store_failure(monkeypatch):
    job = {'user_id': 'owner', 'status_final': jobs.job_store.FinalStatus.FINAL_COMPLETE,
           'job_mode': jobs.PREMIUM_JOB_MODE, 'pipeline_action': jobs.PIPELINE_ACTION_GRADING}

    def unavailable(*_):
        raise OSError('offline')

    monkeypatch.setattr(jobs.job_store, 'get_job', lambda _: job)
    monkeypatch.setattr(jobs.s3_client, 'load_result', unavailable)
    with pytest.raises(jobs.HTTPException) as exc:
        jobs.save_job_to_collection('job', user={'sub': 'owner'}, x_user_id=None)
    assert exc.value.status_code == 503
    assert 'retry is safe' in exc.value.detail


def test_reconciliation_never_selects_running_or_audit_jobs():
    path = Path(__file__).parents[1] / 'scripts/reconcile_blocked_jobs.py'
    spec = importlib.util.spec_from_file_location('reconcile_review', path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    for state in ['SYNC_PENDING', 'SYNC_UPLOADING', 'SYNC_SUBMITTED', 'FINAL_RUNNING', 'FINAL_COMPLETE']:
        assert not module._is_blocked({'status_final': state})
    assert not module._is_blocked({'status_final': 'FINAL_FAILED', 'job_mode': 'audit_single'})
    assert module._is_blocked({'status_final': 'FINAL_FAILED', 'retired': '0'})


def test_collection_response_preserves_saved_grade_and_job():
    from app.services.postgres_collection_adapter import PostgresCollectionService
    row = Collection(id=str(uuid4()), user_id='owner', title='Comic', issue_number='1',
                     state='owned', grade=8.5, grade_source='ai_premium', grading_state='premium',
                     grade_confidence=.92, job_id='job', created_at=datetime(2026, 9, 19),
                     updated_at=datetime(2026, 9, 19))
    response = PostgresCollectionService()._db_to_model(row).to_dict()
    assert response['grade'] == 8.5
    assert response['job_id'] == 'job'
    assert response['grading_state'] == 'premium'
    assert response['created_at'].startswith('2026-09-19')
