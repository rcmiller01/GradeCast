"""
RL Module for Reinforcement Learning from user corrections.

Provides:
- EditTracker: Captures and stores user corrections
- ThresholdManager: Monitors correction count and triggers training
- trainer: Functions for prompt enhancement and YOLO export
"""

from .edit_tracker import EditTracker, CorrectionRecord, get_tracker
from .threshold_manager import ThresholdManager, get_threshold_manager
from .trainer import train_from_corrections, get_prompt_enhancement
from .prediction_cache import PredictionCache, get_prediction_cache

__all__ = [
    'EditTracker', 
    'CorrectionRecord', 
    'get_tracker',
    'ThresholdManager',
    'get_threshold_manager',
    'train_from_corrections',
    'get_prompt_enhancement',
    'PredictionCache',
    'get_prediction_cache'
]
