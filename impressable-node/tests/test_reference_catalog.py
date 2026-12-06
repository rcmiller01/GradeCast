from pathlib import Path

import httpx
import pytest

from app.services import reference_catalog as reference_catalog_module
from app.services.reference_catalog import (
    GCDIdentityMatch,
    ReferenceCandidate,
    ReferenceCatalogService,
)


@pytest.fixture(autouse=True)
def _isolated_reference_store(tmp_path, monkeypatch):
    """Isolate the module-level reference store state between tests.

    Clears the in-memory index, resets the sidecar loaded-root marker, and
    points REFERENCE_CACHE_DIR at a per-test temp dir so sidecar index
    writes never touch the real data/premium_reference_cache store. Also
    clears the WO-2026-07-10-F once-per-process schema-creation /
    DB-unavailable warning guards, which are otherwise process-wide.
    """
    monkeypatch.setattr(
        reference_catalog_module, "REFERENCE_CACHE_DIR", tmp_path / "reference_store"
    )
    reference_catalog_module._LOCAL_REFERENCE_INDEX.clear()
    reference_catalog_module._SIDECAR_LOADED_ROOT = None
    reference_catalog_module._SCHEMA_ENSURE_ATTEMPTED.clear()
    reference_catalog_module._DB_UNAVAILABLE_WARNED.clear()
    yield
    reference_catalog_module._LOCAL_REFERENCE_INDEX.clear()
    reference_catalog_module._SIDECAR_LOADED_ROOT = None
    reference_catalog_module._SCHEMA_ENSURE_ATTEMPTED.clear()
    reference_catalog_module._DB_UNAVAILABLE_WARNED.clear()


def _simulate_restart():
    """Forget all in-process reference-store state, as a process restart would."""
    reference_catalog_module._LOCAL_REFERENCE_INDEX.clear()
    reference_catalog_module._SIDECAR_LOADED_ROOT = None


def test_coverbrowser_candidates_require_confirmed_front_identity():
    catalog = ReferenceCatalogService(connection_string=None)
    identity = GCDIdentityMatch(
        submitted_title="Amazing Spider-Man",
        submitted_issue="230",
        verification_state="gcd_confirmed",
        gcd_issue_id=123,
        gcd_series_id=456,
        gcd_title="Amazing Spider-Man",
        gcd_issue_number="230",
        name_similarity=0.92,
    )

    candidates = catalog.build_coverbrowser_candidates(
        identity,
        side="front",
        max_variants=2,
    )

    assert len(candidates) >= 2
    assert candidates[0].source_url.endswith("/amazing-spider-man/230-1.jpg")
    assert candidates[0].identity.gcd_issue_id == 123
    assert candidates[0].metadata_status == "gcd_confirmed"
    # WO-2026-07-10-F: variant is unique across the whole flattened list
    # (position, not just variant_index within one title slug), and the
    # first candidate keeps the bare "1" sentinel used for the pre-WO-F
    # unsuffixed store layout.
    variants = [c.variant for c in candidates]
    assert variants[0] == "1"
    assert len(variants) == len(set(variants))


def test_coverbrowser_candidates_skip_back_side():
    catalog = ReferenceCatalogService(connection_string=None)
    identity = GCDIdentityMatch(
        submitted_title="Batman",
        submitted_issue="118",
        verification_state="gcd_confirmed",
        gcd_title="Batman",
        gcd_issue_number="118",
    )

    assert catalog.build_coverbrowser_candidates(identity, side="back") == []


def test_coverbrowser_candidates_skip_unconfirmed_identity():
    catalog = ReferenceCatalogService(connection_string=None)
    identity = GCDIdentityMatch(
        submitted_title="Life",
        submitted_issue="5",
        verification_state="gcd_not_found",
        reason="no matching GCD issue",
    )

    assert catalog.build_coverbrowser_candidates(identity, side="front") == []


# ---------------------------------------------------------------------------
# Local reference-image store (WO-2026-07-09-D3)
# ---------------------------------------------------------------------------

def _candidate(gcd_issue_id, url, side="front", variant="1") -> ReferenceCandidate:
    identity = GCDIdentityMatch(
        submitted_title="Amazing Spider-Man",
        submitted_issue="300",
        verification_state="gcd_confirmed",
        gcd_issue_id=gcd_issue_id,
    )
    return ReferenceCandidate(
        side=side,
        provider="coverbrowser",
        source_url=url,
        variant=variant,
        metadata_status="gcd_confirmed",
        metadata_score=0.9,
        identity=identity,
    )


class TestLocalReferenceStore:
    def test_get_stored_reference_returns_none_when_uncached(self):
        catalog = ReferenceCatalogService(connection_string=None)
        assert catalog.get_stored_reference(999, "front") is None

    def test_get_stored_reference_returns_none_for_missing_issue_id(self):
        catalog = ReferenceCatalogService(connection_string=None)
        assert catalog.get_stored_reference(None, "front") is None

    def test_store_local_reference_populates_index_without_db(self, tmp_path):
        catalog = ReferenceCatalogService(connection_string=None)
        candidate = _candidate(42, "https://www.coverbrowser.com/image/batman/608-1.jpg")
        local_file = tmp_path / "batman_608.jpg"
        local_file.write_bytes(b"fake-image-bytes")

        catalog.store_local_reference(candidate, str(local_file))

        assert catalog.get_stored_reference(42, "front") == str(local_file)

    def test_get_stored_reference_ignores_index_entry_whose_file_was_removed(self, tmp_path):
        catalog = ReferenceCatalogService(connection_string=None)
        candidate = _candidate(43, "https://example.test/x.jpg")
        local_file = tmp_path / "gone.jpg"
        local_file.write_bytes(b"x")
        catalog.store_local_reference(candidate, str(local_file))
        local_file.unlink()

        assert catalog.get_stored_reference(43, "front") is None

    def test_store_local_reference_is_side_scoped(self, tmp_path):
        catalog = ReferenceCatalogService(connection_string=None)
        front_file = tmp_path / "front.jpg"
        front_file.write_bytes(b"front")
        catalog.store_local_reference(_candidate(44, "https://example.test/front.jpg", side="front"), str(front_file))

        assert catalog.get_stored_reference(44, "front") == str(front_file)
        assert catalog.get_stored_reference(44, "back") is None


class TestVariantKeyedStore:
    """WO-2026-07-10-F: a (gcd_issue_id, side) can have more than one
    legitimate stored reference variant — a copy that mismatches one
    session's photos can still be right for another.
    """

    def _store_root(self) -> Path:
        return reference_catalog_module.REFERENCE_CACHE_DIR

    def test_second_variant_gets_a_suffixed_filename_and_key(self, tmp_path):
        import json

        catalog = ReferenceCatalogService(connection_string=None)
        first_file = tmp_path / "first.jpg"
        first_file.write_bytes(b"first")
        second_file = tmp_path / "second.jpg"
        second_file.write_bytes(b"second")

        catalog.store_local_reference(
            _candidate(701, "https://example.test/v1.jpg", variant="1"), str(first_file)
        )
        catalog.store_local_reference(
            _candidate(701, "https://example.test/v2.jpg", variant="2"), str(second_file)
        )

        assert catalog.get_stored_reference(701, "front", variant="1") == str(first_file)
        assert catalog.get_stored_reference(701, "front", variant="2") == str(second_file)
        # Variant "1" keeps the pre-WO-F unsuffixed key; only the second
        # variant gets a ":2" suffix.
        index_data = json.loads((self._store_root() / "index.json").read_text())
        assert set(index_data.keys()) == {"701:front", "701:front:2"}

    def test_list_stored_variants_returns_all_still_on_disk_oldest_first(self, tmp_path):
        catalog = ReferenceCatalogService(connection_string=None)
        first_file = tmp_path / "first.jpg"
        first_file.write_bytes(b"first")
        second_file = tmp_path / "second.jpg"
        second_file.write_bytes(b"second")

        catalog.store_local_reference(
            _candidate(702, "https://example.test/v1.jpg", variant="1"), str(first_file)
        )
        catalog.store_local_reference(
            _candidate(702, "https://example.test/v2.jpg", variant="2"), str(second_file)
        )

        variants = catalog.list_stored_variants(702, "front")
        assert variants == [
            ("1", str(first_file), "https://example.test/v1.jpg"),
            ("2", str(second_file), "https://example.test/v2.jpg"),
        ]

    def test_list_stored_variants_excludes_files_removed_from_disk(self, tmp_path):
        catalog = ReferenceCatalogService(connection_string=None)
        first_file = tmp_path / "first.jpg"
        first_file.write_bytes(b"first")
        second_file = tmp_path / "second.jpg"
        second_file.write_bytes(b"second")

        catalog.store_local_reference(
            _candidate(703, "https://example.test/v1.jpg", variant="1"), str(first_file)
        )
        catalog.store_local_reference(
            _candidate(703, "https://example.test/v2.jpg", variant="2"), str(second_file)
        )
        first_file.unlink()

        variants = catalog.list_stored_variants(703, "front")
        assert [v for v, _, _ in variants] == ["2"]

    def test_list_stored_variants_empty_for_unknown_issue(self):
        catalog = ReferenceCatalogService(connection_string=None)
        assert catalog.list_stored_variants(999999, "front") == []
        assert catalog.list_stored_variants(None, "front") == []

    def test_legacy_two_part_key_reads_as_variant_one(self, tmp_path):
        """A sidecar entry written before WO-2026-07-10-F (no ":<variant>"
        segment) must still resolve as variant "1", both via
        get_stored_reference and list_stored_variants."""
        import json

        root = self._store_root()
        root.mkdir(parents=True, exist_ok=True)
        legacy_file = root / "704" / "front.jpg"
        legacy_file.parent.mkdir(parents=True, exist_ok=True)
        legacy_file.write_bytes(b"legacy")
        (root / "index.json").write_text(json.dumps({
            "704:front": {
                "path": "704/front.jpg",
                "source_url": "https://example.test/legacy.jpg",
                "stored_at": "2026-01-01T00:00:00+00:00",
            }
        }))
        _simulate_restart()

        catalog = ReferenceCatalogService(connection_string=None)
        assert catalog.get_stored_reference(704, "front") == str(legacy_file)
        assert catalog.get_stored_reference(704, "front", variant="1") == str(legacy_file)
        assert catalog.list_stored_variants(704, "front") == [
            ("1", str(legacy_file), "https://example.test/legacy.jpg")
        ]

    def test_rebuild_from_scan_recovers_multiple_variants(self, caplog):
        """Corrupt-index rebuild-by-scan (existing invariant) must also
        recover suffixed variant filenames, not just the legacy layout."""
        root = self._store_root()
        issue_dir = root / "705"
        issue_dir.mkdir(parents=True, exist_ok=True)
        (issue_dir / "front.jpg").write_bytes(b"v1")
        (issue_dir / "front_2.jpg").write_bytes(b"v2")
        (root / "index.json").write_text("not valid json")
        _simulate_restart()

        with caplog.at_level("WARNING"):
            catalog = ReferenceCatalogService(connection_string=None)
            variants = catalog.list_stored_variants(705, "front")

        assert {(v, p) for v, p, _ in variants} == {
            ("1", str(issue_dir / "front.jpg")),
            ("2", str(issue_dir / "front_2.jpg")),
        }
        # Rebuilt entries lose source_url provenance — must be "" (and ""
        # must never participate in URL dedupe).
        assert all(url == "" for _, _, url in variants)
        assert any("corrupt" in record.message for record in caplog.records)


class TestFetchAndStoreNextVariant:
    """WO-2026-07-10-F: identity validation retries CoverBrowser variants
    not yet tried this session, rather than treating a visual mismatch as a
    permanent per-entry rejection.
    """

    @pytest.fixture(autouse=True)
    def _external_fetch_enabled(self, monkeypatch):
        # these tests exercise the download logic itself (network is mocked)
        monkeypatch.setenv("CLEAN_REFERENCE_FETCH_ENABLED", "true")


    def _mock_client_factory(self, handler):
        def factory(*, timeout=None, headers=None, **kwargs):
            return _RealAsyncClient(transport=httpx.MockTransport(handler), headers=headers)
        return factory

    @pytest.mark.asyncio
    async def test_skips_already_tried_variants(self, tmp_path, monkeypatch):
        monkeypatch.setattr(reference_catalog_module, "REFERENCE_CACHE_DIR", tmp_path)
        requested_urls: list[str] = []

        def handler(request: httpx.Request) -> httpx.Response:
            requested_urls.append(str(request.url))
            return httpx.Response(200, headers={"content-type": "image/jpeg"}, content=b"\xff\xd8ok")

        monkeypatch.setattr(
            reference_catalog_module.httpx, "AsyncClient", self._mock_client_factory(handler)
        )

        catalog = ReferenceCatalogService(connection_string=None)
        candidates = [
            _candidate(801, "https://example.test/v1.jpg", variant="1"),
            _candidate(801, "https://example.test/v2.jpg", variant="2"),
        ]

        result = await catalog.fetch_and_store_next_variant(candidates, tried_variants={"1"})

        assert result is not None
        variant, local_path = result
        assert variant == "2"
        assert requested_urls == ["https://example.test/v2.jpg"]
        assert Path(local_path).name == "front_2.jpg"

    @pytest.mark.asyncio
    async def test_all_variants_tried_returns_none_without_network_calls(self, tmp_path, monkeypatch):
        monkeypatch.setattr(reference_catalog_module, "REFERENCE_CACHE_DIR", tmp_path)
        calls: list[str] = []

        def handler(request: httpx.Request) -> httpx.Response:
            calls.append(str(request.url))
            return httpx.Response(200, headers={"content-type": "image/jpeg"}, content=b"\xff\xd8ok")

        monkeypatch.setattr(
            reference_catalog_module.httpx, "AsyncClient", self._mock_client_factory(handler)
        )

        catalog = ReferenceCatalogService(connection_string=None)
        candidates = [_candidate(802, "https://example.test/v1.jpg", variant="1")]

        result = await catalog.fetch_and_store_next_variant(candidates, tried_variants={"1"})

        assert result is None
        assert calls == []

    @pytest.mark.asyncio
    async def test_duplicate_source_url_candidates_second_never_fetched(self, tmp_path, monkeypatch):
        """2026-07-10 live-run follow-up: multiple slug variants x
        variant_index can build the SAME URL under different position
        labels. Once variant "1" (url X) has been tried, a later candidate
        with url X under label "4" must be skipped — no refetch, no second
        judge pass."""
        monkeypatch.setattr(reference_catalog_module, "REFERENCE_CACHE_DIR", tmp_path)
        requested_urls: list[str] = []

        def handler(request: httpx.Request) -> httpx.Response:
            requested_urls.append(str(request.url))
            return httpx.Response(200, headers={"content-type": "image/jpeg"}, content=b"\xff\xd8ok")

        monkeypatch.setattr(
            reference_catalog_module.httpx, "AsyncClient", self._mock_client_factory(handler)
        )

        catalog = ReferenceCatalogService(connection_string=None)
        candidates = [
            _candidate(804, "https://example.test/300-1.jpg", variant="1"),
            _candidate(804, "https://example.test/300-1.jpg", variant="4"),
        ]

        # First walk stores variant "1" (url X).
        first = await catalog.fetch_and_store_next_variant(candidates, tried_variants=set())
        assert first is not None and first[0] == "1"
        assert requested_urls == ["https://example.test/300-1.jpg"]

        # Variant "1" tried -> the same-URL candidate "4" is skipped, not
        # refetched and not offered for a second judge pass.
        second = await catalog.fetch_and_store_next_variant(candidates, tried_variants={"1"})
        assert second is None
        assert requested_urls == ["https://example.test/300-1.jpg"]

    @pytest.mark.asyncio
    async def test_duplicate_source_url_within_one_call_requested_once(self, tmp_path, monkeypatch):
        """A URL that 404s must not be re-requested by a later same-URL
        candidate in the same call."""
        monkeypatch.setattr(reference_catalog_module, "REFERENCE_CACHE_DIR", tmp_path)
        requested_urls: list[str] = []

        def handler(request: httpx.Request) -> httpx.Response:
            requested_urls.append(str(request.url))
            return httpx.Response(404)

        monkeypatch.setattr(
            reference_catalog_module.httpx, "AsyncClient", self._mock_client_factory(handler)
        )

        catalog = ReferenceCatalogService(connection_string=None)
        candidates = [
            _candidate(805, "https://example.test/300-1.jpg", variant="1"),
            _candidate(805, "https://example.test/300-1.jpg", variant="4"),
        ]

        result = await catalog.fetch_and_store_next_variant(candidates, tried_variants=set())

        assert result is None
        assert requested_urls == ["https://example.test/300-1.jpg"]

    @pytest.mark.asyncio
    async def test_stored_entry_with_same_url_is_reused_without_network(self, tmp_path, monkeypatch):
        """A fresh candidate whose source_url is already stored for the
        issue+side reuses the stored file under its EXISTING variant key —
        zero network calls."""
        monkeypatch.setattr(reference_catalog_module, "REFERENCE_CACHE_DIR", tmp_path)
        calls: list[str] = []

        def handler(request: httpx.Request) -> httpx.Response:
            calls.append(str(request.url))
            return httpx.Response(200, headers={"content-type": "image/jpeg"}, content=b"\xff\xd8ok")

        monkeypatch.setattr(
            reference_catalog_module.httpx, "AsyncClient", self._mock_client_factory(handler)
        )

        catalog = ReferenceCatalogService(connection_string=None)
        stored_file = tmp_path / "806" / "front.jpg"
        stored_file.parent.mkdir(parents=True, exist_ok=True)
        stored_file.write_bytes(b"\xff\xd8stored")
        catalog.store_local_reference(
            _candidate(806, "https://example.test/300-1.jpg", variant="1"), str(stored_file)
        )

        # Same URL arrives under a different position label.
        result = await catalog.fetch_and_store_next_variant(
            [_candidate(806, "https://example.test/300-1.jpg", variant="4")],
            tried_variants=set(),
        )

        assert result == ("1", str(stored_file))
        assert calls == []

    @pytest.mark.asyncio
    async def test_fetch_and_store_reference_unaffected_by_variant_field(self, tmp_path, monkeypatch):
        """fetch_and_store_reference (used elsewhere, unrelated to session-
        scoped retry) keeps its existing first-success-wins contract even
        for a non-"1" variant candidate."""
        monkeypatch.setattr(reference_catalog_module, "REFERENCE_CACHE_DIR", tmp_path)

        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(200, headers={"content-type": "image/jpeg"}, content=b"\xff\xd8ok")

        monkeypatch.setattr(
            reference_catalog_module.httpx, "AsyncClient", self._mock_client_factory(handler)
        )

        catalog = ReferenceCatalogService(connection_string=None)
        candidate = _candidate(803, "https://example.test/v2.jpg", variant="2")

        local_path = await catalog.fetch_and_store_reference([candidate])

        assert local_path is not None
        assert Path(local_path).name == "front_2.jpg"


class TestSchemaCreationAndWarningThrottle:
    """WO-2026-07-10-F: cg_reference_candidates is created on first use when
    the DB is reachable (guarded/idempotent), and a missing-table/
    unreachable-DB condition is logged at most once per process rather than
    once per lookup.
    """

    def test_ensure_schema_is_idempotent_per_connection_string(self, monkeypatch):
        calls = {"connect": 0}

        class _FakeCursor:
            def __enter__(self):
                return self
            def __exit__(self, *exc):
                return False
            def execute(self, *a, **k):
                pass

        class _FakeConn:
            def __enter__(self):
                return self
            def __exit__(self, *exc):
                return False
            def cursor(self):
                return _FakeCursor()

        def fake_connect(conn_str):
            calls["connect"] += 1
            return _FakeConn()

        monkeypatch.setattr(reference_catalog_module.psycopg2, "connect", fake_connect)

        catalog = ReferenceCatalogService(connection_string="postgresql://x/y")
        catalog.ensure_schema()
        catalog.ensure_schema()
        ReferenceCatalogService(connection_string="postgresql://x/y").ensure_schema()

        assert calls["connect"] == 1

    def test_query_stored_local_path_triggers_schema_creation_once(self, monkeypatch):
        connect_calls = {"count": 0}

        class _FakeCursor:
            def __enter__(self):
                return self
            def __exit__(self, *exc):
                return False
            def execute(self, *a, **k):
                pass
            def fetchone(self):
                return None

        class _FakeConn:
            def __enter__(self):
                return self
            def __exit__(self, *exc):
                return False
            def cursor(self):
                return _FakeCursor()

        def fake_connect(conn_str):
            connect_calls["count"] += 1
            return _FakeConn()

        monkeypatch.setattr(reference_catalog_module.psycopg2, "connect", fake_connect)

        catalog = ReferenceCatalogService(connection_string="postgresql://x/y")
        catalog.get_stored_reference(1, "front")
        catalog.get_stored_reference(2, "front")

        # One connect for ensure_schema (first call only) + one per lookup
        # for the SELECT itself — schema creation must not repeat.
        assert connect_calls["count"] == 3

    def test_missing_table_warning_fires_once_across_many_lookups(self, monkeypatch, caplog):
        def fake_connect(conn_str):
            raise RuntimeError('relation "cg_reference_candidates" does not exist')

        monkeypatch.setattr(reference_catalog_module.psycopg2, "connect", fake_connect)

        catalog = ReferenceCatalogService(connection_string="postgresql://x/y")
        with caplog.at_level("WARNING"):
            for _ in range(5):
                catalog.get_stored_reference(1, "front")

        warnings = [r for r in caplog.records if "Reference catalog schema unavailable" in r.message]
        assert len(warnings) == 1

    def test_warning_guard_is_keyed_by_connection_string(self, monkeypatch, caplog):
        def fake_connect(conn_str):
            raise RuntimeError("db down")

        monkeypatch.setattr(reference_catalog_module.psycopg2, "connect", fake_connect)

        catalog_a = ReferenceCatalogService(connection_string="postgresql://a/db")
        catalog_b = ReferenceCatalogService(connection_string="postgresql://b/db")
        with caplog.at_level("WARNING"):
            catalog_a.get_stored_reference(1, "front")
            catalog_a.get_stored_reference(1, "front")
            catalog_b.get_stored_reference(1, "front")

        warnings = [r for r in caplog.records if "Reference catalog schema unavailable" in r.message]
        assert len(warnings) == 2


class TestDurableSidecarIndex:
    """Disk-durable sidecar index for the local reference store.

    The in-memory index alone forgets every stored copy on process restart
    when the DB is down; the write-through index.json sidecar in the store
    root is the source of durability.
    """

    def _store_root(self) -> Path:
        return reference_catalog_module.REFERENCE_CACHE_DIR

    def _store_one(self, catalog, gcd_issue_id=601, side="front", url="https://example.test/ref.jpg") -> Path:
        """Store a reference image under the store root (relocatable layout)."""
        local_file = self._store_root() / str(gcd_issue_id) / f"{side}.jpg"
        local_file.parent.mkdir(parents=True, exist_ok=True)
        local_file.write_bytes(b"\xff\xd8ref")
        catalog.store_local_reference(_candidate(gcd_issue_id, url, side=side), str(local_file))
        return local_file

    def test_store_survives_process_restart_via_sidecar(self):
        catalog = ReferenceCatalogService(connection_string=None)
        local_file = self._store_one(catalog, gcd_issue_id=601)

        _simulate_restart()

        # New service instance, cold in-memory index, no DB — sidecar wins.
        fresh_catalog = ReferenceCatalogService(connection_string=None)
        assert fresh_catalog.get_stored_reference(601, "front") == str(local_file)

    def test_sidecar_entry_paths_are_relative_and_store_is_relocatable(self, tmp_path, monkeypatch):
        import json
        import shutil

        catalog = ReferenceCatalogService(connection_string=None)
        self._store_one(catalog, gcd_issue_id=602)

        index_data = json.loads((self._store_root() / "index.json").read_text())
        entry = index_data["602:front"]
        assert entry["path"] == "602/front.jpg"  # relative to store root
        assert not Path(entry["path"]).is_absolute()
        assert entry["source_url"] == "https://example.test/ref.jpg"
        assert entry["stored_at"]

        # Relocate the whole store directory; a restarted process pointed at
        # the new root finds the copy through the relative path.
        new_root = tmp_path / "relocated_store"
        shutil.move(str(self._store_root()), str(new_root))
        monkeypatch.setattr(reference_catalog_module, "REFERENCE_CACHE_DIR", new_root)
        _simulate_restart()

        found = ReferenceCatalogService(connection_string=None).get_stored_reference(602, "front")
        assert found == str(new_root / "602" / "front.jpg")

    def test_corrupt_index_degrades_gracefully_and_rebuilds_from_scan(self, caplog):
        catalog = ReferenceCatalogService(connection_string=None)
        local_file = self._store_one(catalog, gcd_issue_id=603)

        # Corrupt the sidecar, then restart: the deterministic
        # <gcd_issue_id>/<side>.jpg layout is recovered by scanning.
        (self._store_root() / "index.json").write_text("{ not valid json !!!")
        _simulate_restart()

        with caplog.at_level("WARNING"):
            found = ReferenceCatalogService(connection_string=None).get_stored_reference(603, "front")

        assert found == str(local_file)
        assert any("corrupt" in record.message for record in caplog.records)
        # The rebuilt index was persisted — next load is clean.
        import json
        rebuilt = json.loads((self._store_root() / "index.json").read_text())
        assert rebuilt["603:front"]["path"] == "603/front.jpg"

    def test_corrupt_index_with_empty_store_falls_back_to_empty_index(self, caplog):
        root = self._store_root()
        root.mkdir(parents=True, exist_ok=True)
        (root / "index.json").write_text("]]]")
        _simulate_restart()

        with caplog.at_level("WARNING"):
            found = ReferenceCatalogService(connection_string=None).get_stored_reference(604, "front")

        assert found is None
        assert any("corrupt" in record.message for record in caplog.records)

    def test_sidecar_entry_with_missing_file_treated_as_absent(self):
        catalog = ReferenceCatalogService(connection_string=None)
        local_file = self._store_one(catalog, gcd_issue_id=605)
        local_file.unlink()
        _simulate_restart()

        assert ReferenceCatalogService(connection_string=None).get_stored_reference(605, "front") is None

    def test_atomic_write_leaves_no_temp_file_behind(self):
        catalog = ReferenceCatalogService(connection_string=None)
        self._store_one(catalog, gcd_issue_id=606)
        self._store_one(catalog, gcd_issue_id=607)  # second write-through over an existing index

        root = self._store_root()
        assert (root / "index.json").exists()
        assert list(root.glob("*.tmp")) == []
        import json
        index_data = json.loads((root / "index.json").read_text())
        assert set(index_data.keys()) == {"606:front", "607:front"}

    def test_second_store_preserves_prior_entries_and_provenance(self):
        import json

        catalog = ReferenceCatalogService(connection_string=None)
        self._store_one(catalog, gcd_issue_id=608, url="https://example.test/first.jpg")
        self._store_one(catalog, gcd_issue_id=609, url="https://example.test/second.jpg")

        index_data = json.loads((self._store_root() / "index.json").read_text())
        assert index_data["608:front"]["source_url"] == "https://example.test/first.jpg"
        assert index_data["609:front"]["source_url"] == "https://example.test/second.jpg"


_RealAsyncClient = httpx.AsyncClient


class TestFetchAndStoreReference:
    @pytest.fixture(autouse=True)
    def _external_fetch_enabled(self, monkeypatch):
        # these tests exercise the download logic itself (network is mocked)
        monkeypatch.setenv("CLEAN_REFERENCE_FETCH_ENABLED", "true")

    def _mock_client_factory(self, handler):
        def factory(*, timeout=None, headers=None, **kwargs):
            return _RealAsyncClient(transport=httpx.MockTransport(handler), headers=headers)
        return factory

    @pytest.mark.asyncio
    async def test_downloads_and_caches_first_successful_candidate(self, tmp_path, monkeypatch):
        monkeypatch.setattr(reference_catalog_module, "REFERENCE_CACHE_DIR", tmp_path)
        calls: list[str] = []

        def handler(request: httpx.Request) -> httpx.Response:
            calls.append(str(request.url))
            return httpx.Response(
                200, headers={"content-type": "image/jpeg"}, content=b"\xff\xd8fakejpeg"
            )

        monkeypatch.setattr(
            reference_catalog_module.httpx, "AsyncClient", self._mock_client_factory(handler)
        )

        catalog = ReferenceCatalogService(connection_string=None)
        candidate = _candidate(501, "https://www.coverbrowser.com/image/amazing-spider-man/300-1.jpg")

        local_path = await catalog.fetch_and_store_reference([candidate])

        assert local_path is not None
        assert Path(local_path).read_bytes() == b"\xff\xd8fakejpeg"
        assert len(calls) == 1
        # Now cached — a second lookup must not hit the network again.
        assert catalog.get_stored_reference(501, "front") == local_path

    @pytest.mark.asyncio
    async def test_skips_failed_candidate_and_tries_next(self, tmp_path, monkeypatch):
        monkeypatch.setattr(reference_catalog_module, "REFERENCE_CACHE_DIR", tmp_path)

        def handler(request: httpx.Request) -> httpx.Response:
            if request.url.path.endswith("300-1.jpg"):
                return httpx.Response(404)
            return httpx.Response(200, headers={"content-type": "image/jpeg"}, content=b"\xff\xd8ok")

        monkeypatch.setattr(
            reference_catalog_module.httpx, "AsyncClient", self._mock_client_factory(handler)
        )

        catalog = ReferenceCatalogService(connection_string=None)
        candidates = [
            _candidate(502, "https://www.coverbrowser.com/image/amazing-spider-man/300-1.jpg"),
            _candidate(502, "https://www.coverbrowser.com/image/amazing-spider-man/300-2.jpg"),
        ]

        local_path = await catalog.fetch_and_store_reference(candidates)

        assert local_path is not None
        assert Path(local_path).name == "front.jpg"
        assert Path(local_path).read_bytes() == b"\xff\xd8ok"

    @pytest.mark.asyncio
    async def test_all_candidates_failing_returns_none(self, tmp_path, monkeypatch):
        monkeypatch.setattr(reference_catalog_module, "REFERENCE_CACHE_DIR", tmp_path)

        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(404)

        monkeypatch.setattr(
            reference_catalog_module.httpx, "AsyncClient", self._mock_client_factory(handler)
        )

        catalog = ReferenceCatalogService(connection_string=None)
        candidates = [_candidate(503, "https://www.coverbrowser.com/image/x/1-1.jpg")]

        local_path = await catalog.fetch_and_store_reference(candidates)

        assert local_path is None
        assert catalog.get_stored_reference(503, "front") is None
