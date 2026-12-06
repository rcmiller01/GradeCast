"""
Threshold Manager - Monitors correction count and triggers RL training.

Provides centralized threshold management for both local and cloud deployments.
"""

import os
from pathlib import Path
from typing import Callable, Optional
from .edit_tracker import EditTracker, get_tracker


# Configuration via environment variables
DEFAULT_THRESHOLD = int(os.getenv('RL_EDIT_THRESHOLD', '100'))
CLOUD_SYNC_ENABLED = os.getenv('RL_CLOUD_SYNC', 'false').lower() == 'true'


class ThresholdManager:
    """
    Manages RL training thresholds and triggers.
    
    Monitors the edit tracker and triggers training when threshold is reached.
    Supports callbacks for custom training logic.
    
    Usage:
        manager = ThresholdManager()
        manager.on_threshold_reached(my_training_function)
        
        # After each user edit
        manager.check_and_trigger()
    """
    
    def __init__(
        self,
        tracker: Optional[EditTracker] = None,
        threshold: Optional[int] = None
    ):
        self.tracker = tracker or get_tracker()
        self.threshold = threshold or DEFAULT_THRESHOLD
        self._callbacks: list[Callable] = []
    
    def on_threshold_reached(self, callback: Callable):
        """Register a callback to be called when threshold is reached."""
        self._callbacks.append(callback)
    
    def check_and_trigger(self) -> bool:
        """
        Check if threshold is reached and trigger training if so.
        
        Returns True if training was triggered.
        """
        if self.tracker.should_trigger_training():
            self._trigger_training()
            return True
        return False
    
    def _trigger_training(self):
        """Execute all registered training callbacks."""
        corrections = self.tracker.get_untrained_corrections()
        
        print(f"[RL] Threshold reached! Triggering training with {len(corrections)} corrections...")
        
        for callback in self._callbacks:
            try:
                callback(corrections)
            except Exception as e:
                print(f"[RL] Training callback error: {e}")
        
        # Mark corrections as trained
        self.tracker.mark_trained()
    
    def get_progress(self) -> dict:
        """Get current progress toward training threshold."""
        stats = self.tracker.get_stats()
        return {
            'current': stats['untrained_count'],
            'threshold': self.threshold,
            'progress_pct': min(100, int(100 * stats['untrained_count'] / self.threshold)),
            'ready': stats['should_train']
        }
    
    def force_trigger(self):
        """Force trigger training regardless of threshold."""
        self._trigger_training()


# Singleton instance
_manager_instance: Optional[ThresholdManager] = None

def get_threshold_manager() -> ThresholdManager:
    """Get the global threshold manager instance."""
    global _manager_instance
    if _manager_instance is None:
        _manager_instance = ThresholdManager()
    return _manager_instance


if __name__ == "__main__":
    # Demo usage
    manager = ThresholdManager()
    
    print("Threshold Manager Progress:")
    progress = manager.get_progress()
    for key, value in progress.items():
        print(f"  {key}: {value}")
