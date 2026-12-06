from dataclasses import dataclass
from typing import List, Optional

from app.models.analysis import ComicIdentity
from app.services.gcd_lookup import GCDLookupService


@dataclass
class ResolutionResult:
    candidates: List[ComicIdentity]
    variant_detected: bool


class VariantResolver:
    def __init__(self):
        self.gcd_service = GCDLookupService()

    def resolve_variants(
        self,
        comic_name: str,
        issue_number: str,
        year: Optional[str] = None,
        publisher: Optional[str] = None,
    ) -> ResolutionResult:
        """
        Identify potential variants for a given comic.
        """
        # 1. Look up the comic in GCD
        # Try exact match first
        issue = self.gcd_service.match_comic(
            title=comic_name,
            issue_number=issue_number,
            publisher=publisher,
            year=int(year) if year and year.isdigit() else None,
        )

        if not issue:
            # No match found, cannot determine variants
            return ResolutionResult(candidates=[], variant_detected=False)

        # 2. Get the Base Issue (Root)
        base_issue = self.gcd_service.get_base_issue(issue.id)
        if not base_issue:
            base_issue = issue  # Should not happen if match succeded, but safety check

        # 3. Get all variants
        variants = self.gcd_service.get_variants(base_issue.id)

        if not variants:
            # No variants exist for this issue
            return ResolutionResult(candidates=[], variant_detected=False)

        # 4. Construct Candidates List
        candidates = []

        # Add Base Issue
        candidates.append(
            ComicIdentity(
                id=str(base_issue.id),
                name=f"{base_issue.series_name} #{base_issue.number} (Standard/Direct)",
                image_url=base_issue.cover_url,
                year=str(base_issue.year) if base_issue.year else None,
                publisher=base_issue.publisher_name,
            )
        )

        # Add Variants
        for v in variants:
            variant_label = v.variant_name if v.variant_name else "Variant"
            candidates.append(
                ComicIdentity(
                    id=str(v.id),
                    name=f"{v.series_name} #{v.number} ({variant_label})",
                    image_url=v.cover_url,
                    year=str(v.year) if v.year else None,
                    publisher=v.publisher_name,
                )
            )

        return ResolutionResult(candidates=candidates, variant_detected=True)
