"""
RL Edit Tracker - Tracks user corrections to VLM annotations.

This module captures before/after states when users edit annotations,
stores corrections for training, and triggers RL when threshold is reached.
"""

import json
import hashlib
import uuid
import shutil
from pathlib import Path
from datetime import datetime
from typing import Dict, List, Optional, Any
from dataclasses import dataclass, asdict, field


# Configuration
DEFAULT_CORRECTIONS_PATH = Path("data/rl/corrections.json")
RL_IMAGES_PATH = Path("data/rl/images")
DEFAULT_THRESHOLD = 100  # Trigger RL training after this many edits


@dataclass
class CorrectionRecord:
    """A single correction made by a user."""
    id: str
    timestamp: str
    image_id: str
    image_hash: str  # SHA256 of image for deduplication
    
    edit_type: str  # "add", "delete", "modify"
    
    original_annotation: Optional[Dict[str, Any]]  # None for "add"
    corrected_annotation: Optional[Dict[str, Any]]  # None for "delete"
    
    user_id: str = "anonymous"
    archived_image_path: Optional[str] = None  # Relative path to archived copy
    
    def to_dict(self) -> dict:
        return asdict(self)
    
    @classmethod
    def from_dict(cls, data: dict) -> "CorrectionRecord":
        return cls(**data)


class EditTracker:
    """
    Tracks user edits to annotations for reinforcement learning.
    
    Usage:
        tracker = EditTracker()
        
        # When user modifies an annotation
        tracker.record_modification(
            image_id="8211385",
            image_path=Path("data/test_images/8211385.jpg"),
            original={"defect_type": "spine_stress", "bbox": [10, 20, 30, 800]},
            corrected={"defect_type": "spine_stress", "bbox": [15, 25, 25, 780]}
        )
        
        # Check if threshold reached
        if tracker.should_trigger_training():
            trainer = RLTrainer()
            trainer.train(tracker.get_corrections())
            tracker.mark_trained()
    """
    
    def __init__(
        self,
        corrections_path: Path = DEFAULT_CORRECTIONS_PATH,
        threshold: int = DEFAULT_THRESHOLD
    ):
        self.corrections_path = corrections_path
        self.threshold = threshold
        self._corrections: List[CorrectionRecord] = []
        self._untrained_count = 0
        
        # Load existing corrections
        self._load_corrections()
    
    def _load_corrections(self):
        """Load corrections from disk."""
        if self.corrections_path.exists():
            try:
                with open(self.corrections_path, 'r', encoding='utf-8') as f:
                    data = json.load(f)
                    self._corrections = [
                        CorrectionRecord.from_dict(c) 
                        for c in data.get('corrections', [])
                    ]
                    self._untrained_count = data.get('untrained_count', len(self._corrections))
            except (json.JSONDecodeError, IOError) as e:
                print(f"Warning: Could not load corrections: {e}")
                self._corrections = []
                self._untrained_count = 0
    
    def _save_corrections(self):
        """Save corrections to disk."""
        self.corrections_path.parent.mkdir(parents=True, exist_ok=True)
        
        with open(self.corrections_path, 'w', encoding='utf-8') as f:
            json.dump({
                'corrections': [c.to_dict() for c in self._corrections],
                'untrained_count': self._untrained_count,
                'total_count': len(self._corrections),
                'threshold': self.threshold,
                'last_updated': datetime.now().isoformat()
            }, f, indent=2)
    
    def _compute_image_hash(self, image_path: Path) -> str:
        """Compute SHA256 hash of image for deduplication."""
        if not image_path.exists():
            return ""
        
        sha256 = hashlib.sha256()
        with open(image_path, 'rb') as f:
            # Read in chunks for large images
            for chunk in iter(lambda: f.read(8192), b''):
                sha256.update(chunk)
        return sha256.hexdigest()[:16]  # First 16 chars
    
    def _archive_image(self, image_path: Path, image_id: str) -> Optional[str]:
        """
        Copy source image to RL archive for training reliability.
        
        Returns the relative path to archived image, or None if source doesn't exist.
        """
        if not image_path.exists():
            return None
        
        # Create archive directory
        RL_IMAGES_PATH.mkdir(parents=True, exist_ok=True)
        
        # Use original extension
        ext = image_path.suffix
        archived_name = f"{image_id}{ext}"
        archived_path = RL_IMAGES_PATH / archived_name
        
        # Only copy if not already archived (same hash)
        if not archived_path.exists():
            shutil.copy2(image_path, archived_path)
            print(f"[RL] Archived image: {archived_name}")
        
        return archived_name
    
    def record_modification(
        self,
        image_id: str,
        image_path: Path,
        original: Dict[str, Any],
        corrected: Dict[str, Any],
        user_id: str = "anonymous"
    ):
        """Record a modification to an existing annotation."""
        # Archive the image for reliable training later
        archived_path = self._archive_image(image_path, image_id)
        
        record = CorrectionRecord(
            id=str(uuid.uuid4()),
            timestamp=datetime.now().isoformat(),
            image_id=image_id,
            image_hash=self._compute_image_hash(image_path),
            edit_type="modify",
            original_annotation=original,
            corrected_annotation=corrected,
            user_id=user_id,
            archived_image_path=archived_path
        )
        
        self._corrections.append(record)
        self._untrained_count += 1
        self._save_corrections()
        
        print(f"[RL] Recorded modification: {image_id} ({self._untrained_count}/{self.threshold})")
    
    def record_addition(
        self,
        image_id: str,
        image_path: Path,
        annotation: Dict[str, Any],
        user_id: str = "anonymous"
    ):
        """Record a new annotation added by user."""
        # Archive the image for reliable training later
        archived_path = self._archive_image(image_path, image_id)
        
        record = CorrectionRecord(
            id=str(uuid.uuid4()),
            timestamp=datetime.now().isoformat(),
            image_id=image_id,
            image_hash=self._compute_image_hash(image_path),
            edit_type="add",
            original_annotation=None,
            corrected_annotation=annotation,
            user_id=user_id,
            archived_image_path=archived_path
        )
        
        self._corrections.append(record)
        self._untrained_count += 1
        self._save_corrections()
        
        print(f"[RL] Recorded addition: {image_id} ({self._untrained_count}/{self.threshold})")
    
    def record_deletion(
        self,
        image_id: str,
        image_path: Path,
        annotation: Dict[str, Any],
        user_id: str = "anonymous"
    ):
        """Record an annotation deleted by user (false positive)."""
        # Archive the image for reliable training later
        archived_path = self._archive_image(image_path, image_id)
        
        record = CorrectionRecord(
            id=str(uuid.uuid4()),
            timestamp=datetime.now().isoformat(),
            image_id=image_id,
            image_hash=self._compute_image_hash(image_path),
            edit_type="delete",
            original_annotation=annotation,
            corrected_annotation=None,
            user_id=user_id,
            archived_image_path=archived_path
        )
        
        self._corrections.append(record)
        self._untrained_count += 1
        self._save_corrections()
        
        print(f"[RL] Recorded deletion: {image_id} ({self._untrained_count}/{self.threshold})")
    
    def should_trigger_training(self) -> bool:
        """Check if we've reached the threshold for RL training."""
        return self._untrained_count >= self.threshold
    
    def get_untrained_corrections(self) -> List[CorrectionRecord]:
        """Get all corrections that haven't been used for training yet."""
        # Return last N corrections based on untrained_count
        return self._corrections[-self._untrained_count:] if self._untrained_count > 0 else []
    
    def get_all_corrections(self) -> List[CorrectionRecord]:
        """Get all corrections."""
        return self._corrections
    
    def mark_trained(self):
        """Mark all current corrections as used for training."""
        self._untrained_count = 0
        self._save_corrections()
        print(f"[RL] Marked {len(self._corrections)} corrections as trained")
    
    def get_stats(self) -> Dict[str, Any]:
        """Get statistics about corrections."""
        edit_types = {}
        for c in self._corrections:
            edit_types[c.edit_type] = edit_types.get(c.edit_type, 0) + 1
        
        return {
            'total_corrections': len(self._corrections),
            'untrained_count': self._untrained_count,
            'threshold': self.threshold,
            'should_train': self.should_trigger_training(),
            'edit_types': edit_types
        }


# Singleton instance for easy access
_tracker_instance: Optional[EditTracker] = None

def get_tracker() -> EditTracker:
    """Get the global edit tracker instance."""
    global _tracker_instance
    if _tracker_instance is None:
        _tracker_instance = EditTracker()
    return _tracker_instance


if __name__ == "__main__":
    # Demo usage
    tracker = EditTracker()
    
    print("Edit Tracker Stats:")
    stats = tracker.get_stats()
    for key, value in stats.items():
        print(f"  {key}: {value}")
