"""
Variant Correction Service.

Persists user corrections when they change the identified edition/variant.
Uses PostgreSQL storage (same database as GCD).
"""

import os
from contextlib import contextmanager
from datetime import datetime
from typing import Any, Dict, List, Optional

import psycopg2
from psycopg2.extras import RealDictCursor

from app.models.variant_corrections import VariantCorrection, VariantCorrectionCreate

# Database configuration (same as GCD)
CORRECTIONS_DB_CONFIG = {
    "host": os.getenv("GCD_DB_HOST", "localhost"),
    "port": int(os.getenv("GCD_DB_PORT", "5433")),
    "dbname": os.getenv("GCD_DB_NAME", "gcd"),
    "user": os.getenv("GCD_DB_USER", "postgres"),
    "password": os.getenv("GCD_DB_PASSWORD", "postgres"),
}


class VariantCorrectionService:
    """
    Service for storing and retrieving variant correction feedback.

    Corrections are used to improve future variant detection models.
    """

    def __init__(self, config: Optional[Dict] = None):
        self.config = config or CORRECTIONS_DB_CONFIG

    @contextmanager
    def get_connection(self):
        """Get a database connection with automatic cleanup."""
        conn = psycopg2.connect(**self.config)
        try:
            yield conn
        finally:
            conn.close()

    def record_correction(self, correction: VariantCorrectionCreate) -> bool:
        """
        Record a user's variant correction.

        Uses UPSERT to handle duplicate corrections gracefully.
        Returns True if a new correction was recorded, False if duplicate.
        """
        with self.get_connection() as conn:
            with conn.cursor() as cur:
                try:
                    cur.execute(
                        """
                        INSERT INTO variant_corrections 
                            (image_hash, comic_id, original_gcd_id, original_title, 
                             original_confidence, corrected_gcd_id, corrected_title, 
                             source_view, timestamp)
                        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
                        ON CONFLICT (image_hash, corrected_gcd_id) DO NOTHING
                    """,
                        (
                            correction.image_hash,
                            correction.comic_id,
                            correction.original_gcd_id,
                            correction.original_title,
                            correction.original_confidence,
                            correction.corrected_gcd_id,
                            correction.corrected_title,
                            correction.source_view,
                            datetime.now(),
                        ),
                    )
                    conn.commit()
                    return cur.rowcount > 0
                except Exception as e:
                    print(f"Error recording variant correction: {e}")
                    return False

    def get_corrections_for_image(self, image_hash: str) -> List[VariantCorrection]:
        """Get all corrections recorded for a specific image."""
        with self.get_connection() as conn:
            with conn.cursor(cursor_factory=RealDictCursor) as cur:
                cur.execute(
                    """
                    SELECT * FROM variant_corrections
                    WHERE image_hash = %s
                    ORDER BY timestamp DESC
                """,
                    (image_hash,),
                )
                rows = cur.fetchall()

                return [
                    VariantCorrection(
                        image_hash=row["image_hash"],
                        comic_id=row["comic_id"],
                        original_gcd_id=row["original_gcd_id"],
                        original_title=row["original_title"],
                        original_confidence=row["original_confidence"],
                        corrected_gcd_id=row["corrected_gcd_id"],
                        corrected_title=row["corrected_title"],
                        timestamp=row["timestamp"],
                        user_id=row["user_id"],
                        source_view=row["source_view"],
                    )
                    for row in rows
                ]

    def get_stats(self) -> Dict[str, Any]:
        """Get correction statistics for analytics."""
        with self.get_connection() as conn:
            with conn.cursor(cursor_factory=RealDictCursor) as cur:
                cur.execute("""
                    SELECT 
                        COUNT(*) as total_corrections,
                        COUNT(DISTINCT image_hash) as unique_images,
                        COUNT(DISTINCT corrected_gcd_id) as unique_corrected_issues
                    FROM variant_corrections
                """)
                row = cur.fetchone()

                return {
                    "total_corrections": row["total_corrections"],
                    "unique_images_corrected": row["unique_images"],
                    "unique_issues_corrected_to": row["unique_corrected_issues"],
                }


# Singleton
_variant_correction_service: Optional[VariantCorrectionService] = None


def get_variant_correction_service() -> VariantCorrectionService:
    """Get the singleton variant correction service instance."""
    global _variant_correction_service
    if _variant_correction_service is None:
        _variant_correction_service = VariantCorrectionService()
    return _variant_correction_service
