"""
VLM cost tracking and daily budget guardrail.

Records per-call token usage to vlm_usage_log, computes estimated costs,
and enforces a configurable daily spend limit (VLM_DAILY_BUDGET_USD).

When budget is exhausted, callers can gracefully skip VLM stages rather
than incur runaway API spend.
"""

import logging
from datetime import date, datetime, timezone
from decimal import Decimal
from typing import Optional, Tuple

from sqlalchemy import func, cast, Date
from sqlalchemy.orm import Session

from app.core.config import settings
from app.models.db_models import VlmUsageLog

logger = logging.getLogger(__name__)


class VlmCostTracker:
    """Tracks VLM API spend and enforces daily budget."""

    def record_usage(
        self,
        db: Session,
        model: str,
        input_tokens: int,
        output_tokens: int,
        user_id: Optional[str] = None,
        context: Optional[str] = None,
    ) -> float:
        """Log a VLM call and its estimated cost.

        Returns the estimated cost in USD for this call.
        """
        cost = self._estimate_cost(model, input_tokens, output_tokens)
        log = VlmUsageLog(
            user_id=user_id,
            model=model,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            estimated_cost_usd=Decimal(str(cost)),
            context=context,
        )
        db.add(log)
        try:
            db.commit()
        except Exception:
            db.rollback()
            logger.exception("Failed to record VLM usage")
            raise
        logger.debug(
            "VLM usage: model=%s in=%d out=%d cost=$%.6f context=%s",
            model, input_tokens, output_tokens, cost, context,
        )
        return cost

    def get_daily_spend(
        self,
        db: Session,
        user_id: Optional[str] = None,
    ) -> float:
        """Sum estimated_cost_usd for today (UTC).

        If user_id is None, returns global daily spend.
        """
        today = date.today()
        query = db.query(
            func.coalesce(func.sum(VlmUsageLog.estimated_cost_usd), 0)
        ).filter(
            cast(VlmUsageLog.created_at, Date) == today,
        )
        if user_id is not None:
            query = query.filter(VlmUsageLog.user_id == user_id)
        result = query.scalar()
        return float(result)

    def check_budget(
        self,
        db: Session,
        user_id: Optional[str] = None,
    ) -> Tuple[bool, float, float]:
        """Check if daily VLM budget is still available.

        Returns:
            (allowed, spent_today, daily_limit)
            - allowed: True if more calls are permitted
            - spent_today: total estimated spend today in USD
            - daily_limit: configured daily limit in USD
        """
        spent = self.get_daily_spend(db, user_id)
        limit = settings.VLM_DAILY_BUDGET_USD
        allowed = spent < limit
        if not allowed:
            logger.warning(
                "VLM daily budget exhausted: $%.4f / $%.2f (user=%s)",
                spent, limit, user_id,
            )
        return (allowed, spent, limit)

    @staticmethod
    def _estimate_cost(
        model: str,
        input_tokens: int,
        output_tokens: int,
    ) -> float:
        """Estimate cost for a single VLM call.

        Pricing per model:
          - Qwen2.5-VL-32B (OpenRouter): $0.20 / MTok in, $0.60 / MTok out
          - Claude Haiku:                 $0.80 / MTok in, $4.00 / MTok out
        """
        model_lower = model.lower()
        if "qwen" in model_lower:
            in_rate = settings.VLM_QWEN_INPUT_COST_PER_MTOK
            out_rate = settings.VLM_QWEN_OUTPUT_COST_PER_MTOK
        else:
            # Haiku / default
            in_rate = settings.VLM_HAIKU_INPUT_COST_PER_MTOK
            out_rate = settings.VLM_HAIKU_OUTPUT_COST_PER_MTOK

        in_cost = (input_tokens / 1_000_000) * in_rate
        out_cost = (output_tokens / 1_000_000) * out_rate
        return round(in_cost + out_cost, 6)


# Module-level singleton
vlm_cost_tracker = VlmCostTracker()
