"""Canonical grading-pipeline service exports.

The runtime service is the harness-backed premium implementation. The older
``PremiumPipelineService`` remains a shared base/compatibility surface, but it
is not the production grading-pipeline entry point.
"""

from app.services.harness_pipeline import (
    HarnessPipelineService,
    harness_pipeline as grading_pipeline,
)

GradingPipelineService = HarnessPipelineService
