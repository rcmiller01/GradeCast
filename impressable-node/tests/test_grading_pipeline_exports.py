from app.api import routes_premium_grading
from app.services.grading_pipeline import GradingPipelineService, grading_pipeline
from app.services.harness_pipeline import HarnessPipelineService, harness_pipeline


def test_canonical_grading_pipeline_exports_harness_runtime():
    assert GradingPipelineService is HarnessPipelineService
    assert grading_pipeline is harness_pipeline
    assert routes_premium_grading.premium_pipeline is harness_pipeline
