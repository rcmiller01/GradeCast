"""
Prediction Cache - Stores original VLM predictions for RL comparison.

When images are analyzed, the original defects are cached here.
When the user finalizes (saves edits), we compare against the cache
to determine what was added, deleted, or modified.
"""

from typing import Dict, Any, Optional, List
from datetime import datetime, timedelta
from dataclasses import dataclass, field, asdict
import threading
import json


@dataclass
class CachedPrediction:
    """A cached VLM prediction for a single view."""
    comic_id: str
    view: str
    image_path: str
    timestamp: str
    defects: List[Dict[str, Any]]  # Original defect dicts
    grade: str
    
    def is_expired(self, max_age_minutes: int = 60) -> bool:
        """Check if cache entry is too old."""
        cached_time = datetime.fromisoformat(self.timestamp)
        return datetime.now() - cached_time > timedelta(minutes=max_age_minutes)


class PredictionCache:
    """
    In-memory cache for VLM predictions keyed by (comic_id, view).
    
    Used by the RL system to compare original predictions vs user edits.
    """
    
    def __init__(self, max_age_minutes: int = 60):
        self._cache: Dict[str, CachedPrediction] = {}
        self._lock = threading.Lock()
        self._max_age = max_age_minutes
    
    def _make_key(self, comic_id: str, view: str) -> str:
        return f"{comic_id}::{view}"
    
    def store(
        self,
        comic_id: str,
        view: str,
        image_path: str,
        defects: List[Dict[str, Any]],
        grade: str
    ):
        """Store original VLM prediction for later comparison."""
        key = self._make_key(comic_id, view)
        
        with self._lock:
            self._cache[key] = CachedPrediction(
                comic_id=comic_id,
                view=view,
                image_path=image_path,
                timestamp=datetime.now().isoformat(),
                defects=defects,
                grade=grade
            )
        
        print(f"[PredictionCache] Stored {len(defects)} defects for {comic_id}::{view}")
    
    def get(self, comic_id: str, view: str) -> Optional[CachedPrediction]:
        """Retrieve cached prediction if not expired."""
        key = self._make_key(comic_id, view)
        
        with self._lock:
            cached = self._cache.get(key)
            
            if cached and cached.is_expired(self._max_age):
                del self._cache[key]
                return None
            
            return cached
    
    def remove(self, comic_id: str, view: str):
        """Remove cache entry after finalization."""
        key = self._make_key(comic_id, view)
        
        with self._lock:
            if key in self._cache:
                del self._cache[key]
    
    def cleanup_expired(self):
        """Remove all expired entries."""
        with self._lock:
            expired_keys = [
                k for k, v in self._cache.items() 
                if v.is_expired(self._max_age)
            ]
            for k in expired_keys:
                del self._cache[k]
            
            if expired_keys:
                print(f"[PredictionCache] Cleaned up {len(expired_keys)} expired entries")


# Singleton instance
_cache_instance: Optional[PredictionCache] = None

def get_prediction_cache() -> PredictionCache:
    """Get the global prediction cache instance."""
    global _cache_instance
    if _cache_instance is None:
        _cache_instance = PredictionCache()
    return _cache_instance
