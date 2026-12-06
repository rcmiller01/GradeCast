#!/usr/bin/env python
"""Run the detection service (alpha plan M3, item 3.4; decision D7, "Subscription endpoint").

    python scripts/detector_service.py

It loads the RF-DETR models the worker would load (PREMIUM_RFDETR_MODEL_DIRS, or the hosted layout in
PREMIUM_RFDETR_SPECIALIST_DIR), holds their raw predictions to the floor set PREMIUM_REGION_SCORE_FLOORS
names, and answers self-hosted copies on DETECTOR_SERVICE_PORT (default 5040). Keys come from
DETECTOR_KEYS_FILE (scripts/detector_keys.py makes them) and the monthly counts go to DETECTOR_USAGE_DB.

It refuses to start without a model or without its two files' settings: a detection service with
nothing to detect with, or with no way to check a key, must not look healthy.
"""
import logging
import os
import sys


def build_detectors():
    from app.harness.agents import MultiClassRFDETRAgent, RFDETRDetectorAgent
    from app.harness.crop_service import CropService
    from app.services.harness_pipeline import _load_rfdetr_specs

    crops = CropService()
    detectors, models = [], []
    for spec in _load_rfdetr_specs():
        common = dict(model_path=str(spec.checkpoint_path), crop_service=crops,
                      model_variant=spec.model_variant, model_id=spec.model_id)
        if spec.emit_classes:
            detectors.append(MultiClassRFDETRAgent(emit_class_names=list(spec.emit_classes),
                                                   num_classes=spec.num_classes, **common))
        else:
            detectors.append(RFDETRDetectorAgent(target_class_name=spec.class_name,
                                                 target_class_id=spec.class_id, **common))
        models.append({"model_id": spec.model_id, "sha256": spec.sha256 or ""})
    return detectors, models


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    from app.services import detector_service as ds

    missing = [name for name in ("DETECTOR_KEYS_FILE", "DETECTOR_USAGE_DB") if not os.getenv(name, "").strip()]
    if missing:
        raise SystemExit(f"detection service cannot start: set {', '.join(missing)}")
    detectors, models = build_detectors()
    if not detectors:
        raise SystemExit("detection service cannot start: no RF-DETR model was found (see MODELS.md)")
    floor_set, floors = ds.service_floors()
    app = ds.create_app(detectors=detectors, models=models, keys=ds.KeyStore(os.environ["DETECTOR_KEYS_FILE"]),
                        meter=ds.Meter(os.environ["DETECTOR_USAGE_DB"]), floors=floors, floor_set=floor_set)
    logging.getLogger("detector_service").info(
        "detection service ready models=%d floor_set=%s", len(models), floor_set or "none")
    import uvicorn

    uvicorn.run(app, host=os.getenv("DETECTOR_SERVICE_HOST", "0.0.0.0"),
                port=int(os.getenv("DETECTOR_SERVICE_PORT", "5040")), log_level="info")
    return 0


if __name__ == "__main__":
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    sys.exit(main())
