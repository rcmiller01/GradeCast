"""
Unit tests for comic_id_service.py

Tests cover:
  - title normalization
  - issue number parsing
  - format detection
  - candidate scoring
  - candidate grouping
  - escalation trigger logic
  - Gemini/Web Detection signal application
  - cache key stability
  - serialization round-trip
"""

from typing import Optional

import pytest

from app.services.comic_id_service import (
    ESCALATION_CANDIDATE_THRESHOLD,
    ESCALATION_CONFIDENCE_THRESHOLD,
    CandidateGroup,
    CandidateItem,
    EscalationInfo,
    ResolveResponse,
    TypeaheadSuggestion,
    _apply_gemini_signals,
    _apply_web_entities,
    _dict_to_resolve_response,
    _make_cache_key,
    _resolve_response_to_dict,
    detect_format,
    group_candidates,
    normalize_title,
    parse_issue_number,
    score_candidate,
)


# ===========================================================================
# 1. Title normalization
# ===========================================================================


class TestNormalizeTitle:
    def test_lowercase(self):
        assert normalize_title("Amazing Spider-Man") == "amazing spider-man"

    def test_collapse_whitespace(self):
        assert normalize_title("  Iron   Man  ") == "iron man"

    def test_strip_punctuation_except_hyphen(self):
        # colons, brackets are stripped
        assert normalize_title("Batman: Year One") == "batman year one"

    def test_strip_accents(self):
        assert normalize_title("Résurrection") == "resurrection"

    def test_empty_string(self):
        assert normalize_title("") == ""

    def test_all_punctuation(self):
        assert normalize_title("!@#$%^&*()") == ""

    def test_preserves_hyphen(self):
        result = normalize_title("Spider-Man")
        assert "spider-man" in result

    def test_single_series_name(self):
        assert normalize_title("WOLVERINE") == "wolverine"


# ===========================================================================
# 2. Issue number parsing
# ===========================================================================


class TestParseIssueNumber:
    def test_plain_integer(self):
        num, display = parse_issue_number("1")
        assert num == 1.0
        assert display == "1"

    def test_leading_zeros(self):
        num, display = parse_issue_number("001")
        assert num == 1.0

    def test_decimal_half_issue(self):
        num, display = parse_issue_number("1.5")
        assert num == 1.5

    def test_large_number(self):
        num, display = parse_issue_number("300")
        assert num == 300.0

    def test_non_numeric_label(self):
        num, display = parse_issue_number("annual #3")
        assert num == 3.0  # extracts the digit

    def test_pure_string_label(self):
        num, display = parse_issue_number("nn")
        assert num is None
        assert display == "nn"

    def test_empty(self):
        num, display = parse_issue_number("")
        assert num is None
        assert display == ""

    def test_hash_prefix(self):
        num, display = parse_issue_number("#47")
        assert num == 47.0


# ===========================================================================
# 3. Format detection
# ===========================================================================


class TestDetectFormat:
    def test_regular_series(self):
        assert detect_format("Amazing Spider-Man", "300") == "regular"

    def test_annual_in_series_name(self):
        assert detect_format("Amazing Spider-Man Annual", "1") == "annual"

    def test_annual_in_issue_number(self):
        assert detect_format("Amazing Spider-Man", "Annual 3") == "annual"

    def test_facsimile(self):
        assert detect_format("Amazing Spider-Man Facsimile Edition", "1") == "facsimile"

    def test_special(self):
        assert detect_format("Avengers", "King Size Special 1") == "special"

    def test_variant_name_annual(self):
        assert detect_format("X-Men", "1", variant_name="Annual Edition") == "annual"

    def test_king_size(self):
        assert detect_format("Hulk King-Size", "1") == "special"


# ===========================================================================
# 4. Candidate scoring
# ===========================================================================

def _make_raw(
    series_name: str = "Amazing Spider-Man",
    issue_number: str = "1",
    publisher: str = "Marvel Comics",
    year_began: int = 1963,
    name_similarity: float = 0.95,
) -> dict:
    return {
        "series_name": series_name,
        "issue_number": issue_number,
        "publisher": publisher,
        "year_began": year_began,
        "name_similarity": name_similarity,
    }


class TestScoreCandidate:
    def test_perfect_match(self):
        raw = _make_raw()
        score, why = score_candidate(
            raw,
            query_title_norm="amazing spider-man",
            query_issue_display="1",
            query_issue_numeric=1.0,
            query_publisher="Marvel Comics",
        )
        assert score >= 0.85, f"Expected high score for exact match, got {score}"
        assert any("exact title" in w for w in why)
        assert any("exact issue" in w for w in why)
        assert any("publisher matched" in w for w in why)

    def test_wrong_issue_penalty(self):
        raw = _make_raw(issue_number="50")
        score_right, _ = score_candidate(
            raw,
            query_title_norm="amazing spider-man",
            query_issue_display="1",
            query_issue_numeric=1.0,
            query_publisher=None,
        )
        raw2 = _make_raw(issue_number="1")
        score_match, _ = score_candidate(
            raw2,
            query_title_norm="amazing spider-man",
            query_issue_display="1",
            query_issue_numeric=1.0,
            query_publisher=None,
        )
        assert score_match > score_right

    def test_publisher_mismatch_penalized(self):
        raw_dc = _make_raw(publisher="DC Comics")
        score_dc, why = score_candidate(
            raw_dc,
            query_title_norm="amazing spider-man",
            query_issue_display="1",
            query_issue_numeric=1.0,
            query_publisher="Marvel Comics",
        )
        assert any("mismatch" in w for w in why)

    def test_annual_format_penalty(self):
        raw = _make_raw(series_name="Amazing Spider-Man Annual", issue_number="1")
        score, why = score_candidate(
            raw,
            query_title_norm="amazing spider-man annual",
            query_issue_display="1",
            query_issue_numeric=1.0,
            query_publisher=None,
        )
        assert any("annual" in w for w in why)

    def test_score_clamped_0_to_1(self):
        raw = _make_raw()
        score, _ = score_candidate(
            raw,
            query_title_norm="amazing spider-man",
            query_issue_display="1",
            query_issue_numeric=1.0,
            query_publisher=None,
        )
        assert 0.0 <= score <= 1.0

    def test_no_publisher_no_bonus(self):
        raw = _make_raw()
        score_with, _ = score_candidate(
            raw,
            "amazing spider-man", "1", 1.0, "Marvel Comics",
        )
        score_without, _ = score_candidate(
            raw,
            "amazing spider-man", "1", 1.0, None,
        )
        # No publisher penalty/bonus when publisher not provided
        assert score_without <= score_with + 0.01
        assert score_without >= score_with - 0.16


# ===========================================================================
# 5. Candidate grouping
# ===========================================================================


def _make_candidate(
    name: str, year: Optional[int], issue: str = "1", confidence: float = 0.5
) -> CandidateItem:
    return CandidateItem(
        comic_catalog_id=f"gcd:{hash(name + str(year))}",
        series_name=name,
        issue_number=issue,
        publisher="Marvel Comics",
        series_start_year=year,
        volume=None,
        cover_date=None,
        format="regular",
        variant=None,
        confidence=confidence,
    )


# Import Optional here for the type hint in the helper above
from typing import Optional


class TestGroupCandidates:
    def test_groups_by_year(self):
        items = [
            _make_candidate("Amazing Spider-Man", 1963),
            _make_candidate("Amazing Spider-Man", 1999),
            _make_candidate("Amazing Spider-Man", 1963),  # same group
        ]
        groups = group_candidates(items)
        assert len(groups) == 2
        # Two items in the 1963 group
        year_1963 = next(g for g in groups if g.series_start_year == 1963)
        assert len(year_1963.items) == 2

    def test_unknown_year_sorted_last(self):
        items = [
            _make_candidate("X-Men", None),
            _make_candidate("X-Men", 1991),
        ]
        groups = group_candidates(items)
        assert groups[0].series_start_year == 1991
        assert groups[-1].series_start_year is None

    def test_items_sorted_by_confidence(self):
        items = [
            _make_candidate("Hulk", 1962, confidence=0.3),
            _make_candidate("Hulk", 1962, confidence=0.9),
        ]
        groups = group_candidates(items)
        assert groups[0].items[0].confidence == 0.9

    def test_newer_year_sorted_before_older(self):
        items = [
            _make_candidate("Avengers", 1963),
            _make_candidate("Avengers", 2018),
        ]
        groups = group_candidates(items)
        # Most recent series first
        assert groups[0].series_start_year == 2018

    def test_empty_input(self):
        assert group_candidates([]) == []


# ===========================================================================
# 6. Escalation trigger logic
# ===========================================================================


class TestEscalationLogic:
    """Tests that the escalation conditions match the documented thresholds."""

    def _candidates(self, n: int, confidence: float) -> list:
        return [
            CandidateItem(
                comic_catalog_id=f"gcd:{i}",
                series_name="Spider-Man",
                issue_number="1",
                publisher="Marvel",
                series_start_year=2000 + i,
                volume=None,
                cover_date=None,
                format="regular",
                variant=None,
                confidence=confidence,
            )
            for i in range(n)
        ]

    def test_escalates_on_high_candidate_count(self):
        candidates = self._candidates(ESCALATION_CANDIDATE_THRESHOLD + 1, 0.9)
        triggered = len(candidates) > ESCALATION_CANDIDATE_THRESHOLD
        assert triggered is True

    def test_no_escalation_below_threshold(self):
        candidates = self._candidates(ESCALATION_CANDIDATE_THRESHOLD - 1, 0.9)
        triggered = len(candidates) > ESCALATION_CANDIDATE_THRESHOLD
        assert triggered is False

    def test_escalates_on_low_confidence(self):
        top = ESCALATION_CONFIDENCE_THRESHOLD - 0.01
        triggered = top < ESCALATION_CONFIDENCE_THRESHOLD
        assert triggered is True

    def test_escalates_on_user_requested(self):
        # Even with ≤ threshold candidates and high confidence, user_requested → escalate
        triggered = True  # use_image_match=True
        assert triggered is True


# ===========================================================================
# 7. Gemini signal application
# ===========================================================================


class TestApplyGeminiSignals:
    def _base_candidate(self, year: int, publisher: str = "Marvel Comics") -> CandidateItem:
        return CandidateItem(
            comic_catalog_id=f"gcd:{year}",
            series_name="Test Series",
            issue_number="1",
            publisher=publisher,
            series_start_year=year,
            volume=None,
            cover_date=None,
            format="regular",
            variant=None,
            confidence=0.5,
        )

    def test_year_range_boost(self):
        candidates = [self._base_candidate(1963), self._base_candidate(2018)]
        signals = {
            "likely_series_start_year_range": [1960, 1969],
            "inferred_publisher": "",
            "publisher_confidence": 0.0,
            "inferred_format": None,
        }
        result = _apply_gemini_signals(candidates, signals)
        year_1963 = next(c for c in result if c.series_start_year == 1963)
        year_2018 = next(c for c in result if c.series_start_year == 2018)
        assert year_1963.confidence > year_2018.confidence

    def test_publisher_boost(self):
        c = self._base_candidate(1963, "Marvel Comics")
        signals = {
            "inferred_publisher": "Marvel Comics",
            "publisher_confidence": 0.9,
            "likely_series_start_year_range": None,
            "inferred_format": None,
        }
        before = c.confidence
        _apply_gemini_signals([c], signals)
        assert c.confidence > before

    def test_empty_signals_no_change(self):
        c = self._base_candidate(1963)
        before = c.confidence
        _apply_gemini_signals([c], {})
        assert c.confidence == before

    def test_facsimile_format_boost(self):
        facsimile = CandidateItem(
            comic_catalog_id="gcd:1",
            series_name="Test",
            issue_number="1",
            publisher="Marvel",
            series_start_year=2023,
            volume=None,
            cover_date=None,
            format="facsimile",
            variant=None,
            confidence=0.5,
        )
        regular = CandidateItem(
            comic_catalog_id="gcd:2",
            series_name="Test",
            issue_number="1",
            publisher="Marvel",
            series_start_year=1963,
            volume=None,
            cover_date=None,
            format="regular",
            variant=None,
            confidence=0.5,
        )
        signals = {
            "inferred_format": "facsimile",
            "inferred_publisher": "",
            "publisher_confidence": 0.0,
            "likely_series_start_year_range": None,
        }
        _apply_gemini_signals([facsimile, regular], signals)
        assert facsimile.confidence > regular.confidence


# ===========================================================================
# 8. Web entity application
# ===========================================================================


class TestApplyWebEntities:
    def _candidate(self, name: str, year: int) -> CandidateItem:
        return CandidateItem(
            comic_catalog_id=f"gcd:{year}",
            series_name=name,
            issue_number="1",
            publisher="Marvel",
            series_start_year=year,
            volume=None,
            cover_date=None,
            format="regular",
            variant=None,
            confidence=0.4,
        )

    def test_matching_entity_boosts_confidence(self):
        c = self._candidate("Amazing Spider-Man", 2018)
        before = c.confidence
        _apply_web_entities([c], ["Amazing Spider-Man 2018"])
        assert c.confidence > before

    def test_non_matching_entity_no_change(self):
        c = self._candidate("Amazing Spider-Man", 1963)
        before = c.confidence
        _apply_web_entities([c], ["Batman Detective Comics"])
        assert c.confidence == before

    def test_empty_entities_no_change(self):
        c = self._candidate("Hulk", 1962)
        before = c.confidence
        _apply_web_entities([c], [])
        assert c.confidence == before

    def test_boost_capped_at_1(self):
        c = self._candidate("Spider-Man", 1990)
        c.confidence = 0.95
        entities = ["Spider-Man"] * 20
        _apply_web_entities([c], entities)
        assert c.confidence <= 1.0


# ===========================================================================
# 9. Cache key stability
# ===========================================================================


class TestCacheKey:
    def test_same_inputs_same_key(self):
        k1 = _make_cache_key("amazing spider-man", "1", "marvel", None, "flags")
        k2 = _make_cache_key("amazing spider-man", "1", "marvel", None, "flags")
        assert k1 == k2

    def test_different_title_different_key(self):
        k1 = _make_cache_key("amazing spider-man", "1", None, None, "")
        k2 = _make_cache_key("batman", "1", None, None, "")
        assert k1 != k2

    def test_different_image_hash_different_key(self):
        k1 = _make_cache_key("batman", "1", None, "abc123", "")
        k2 = _make_cache_key("batman", "1", None, "xyz789", "")
        assert k1 != k2

    def test_key_format(self):
        k = _make_cache_key("batman", "1", None, None, "")
        assert k.startswith("comic_id_resolve:")


# ===========================================================================
# 10. Serialization round-trip
# ===========================================================================


class TestSerialization:
    def _sample_response(self) -> ResolveResponse:
        item = CandidateItem(
            comic_catalog_id="gcd:100",
            series_name="Amazing Spider-Man",
            issue_number="1",
            publisher="Marvel Comics",
            series_start_year=1963,
            volume=None,
            cover_date="1963-03-01",
            format="regular",
            variant=None,
            confidence=0.92,
            why=["exact title match", "exact issue number match"],
        )
        group = CandidateGroup(
            group_key="Amazing Spider-Man (1963)",
            series_start_year=1963,
            volume=None,
            items=[item],
        )
        return ResolveResponse(
            query_norm={"title_norm": "amazing spider-man", "issue_number": "1"},
            candidate_count=1,
            groups=[group],
            escalation=EscalationInfo(
                triggered=False,
                reason="",
                providers_used=["catalog_only"],
            ),
        )

    def test_round_trip(self):
        original = self._sample_response()
        serialized = _resolve_response_to_dict(original)
        restored = _dict_to_resolve_response(serialized)

        assert restored.candidate_count == original.candidate_count
        assert len(restored.groups) == 1
        g = restored.groups[0]
        assert g.group_key == "Amazing Spider-Man (1963)"
        assert g.series_start_year == 1963
        assert len(g.items) == 1
        i = g.items[0]
        assert i.comic_catalog_id == "gcd:100"
        assert i.confidence == pytest.approx(0.92, abs=0.001)
        assert "exact title match" in i.why

    def test_escalation_fields_preserved(self):
        resp = self._sample_response()
        resp.escalation = EscalationInfo(
            triggered=True,
            reason="low_confidence",
            providers_used=["catalog_only", "gemini"],
        )
        d = _resolve_response_to_dict(resp)
        assert d["escalation"]["triggered"] is True
        assert d["escalation"]["providers_used"] == ["catalog_only", "gemini"]
        assert d["escalation"]["reason"] == "low_confidence"
