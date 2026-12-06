#!/usr/bin/env python
"""Say what the worker would load from a model folder, without loading any weights (MODELS.md).

    python scripts/check_model_folder.py /path/to/models [more folders...]

Reads the folders the way the worker does with PREMIUM_RFDETR_MODEL_DIRS set to them, and prints each
model it would use (its id, class or classes, and validation mAP50) and each one it would skip, with the
reason. Exit status 0 when at least one model would load, 1 when none would.
"""
import logging
import os
import sys


class _Reasons(logging.Handler):
    def __init__(self) -> None:
        super().__init__(level=logging.INFO)
        self.lines = []

    def emit(self, record: logging.LogRecord) -> None:
        self.lines.append(record.getMessage())


def main(argv=None) -> int:
    folders = list(sys.argv[1:] if argv is None else argv)
    if not folders:
        raise SystemExit(__doc__)
    from app.services import harness_pipeline as hp

    previous = os.environ.get("PREMIUM_RFDETR_MODEL_DIRS")
    os.environ["PREMIUM_RFDETR_MODEL_DIRS"] = ",".join(folders)
    reasons = _Reasons()
    hp.logger.addHandler(reasons)
    level = hp.logger.level
    hp.logger.setLevel(logging.INFO)          # a low mAP50 is told at INFO
    try:
        specs = hp._load_rfdetr_specs()
    finally:
        hp.logger.removeHandler(reasons)
        hp.logger.setLevel(level)
        if previous is None:
            os.environ.pop("PREMIUM_RFDETR_MODEL_DIRS", None)
        else:
            os.environ["PREMIUM_RFDETR_MODEL_DIRS"] = previous
    for spec in specs:
        classes = ", ".join(spec.emit_classes) if spec.emit_classes else spec.class_name
        print(f"loads  {spec.model_id:40}  {classes}  (mAP50 {spec.map50:.2f}, {spec.model_variant})")
    for line in reasons.lines:
        print(f"skips  {line}")
    if not specs:
        print("No model would load from these folders. MODELS.md describes the layout.")
        return 1
    return 0


if __name__ == "__main__":
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    sys.exit(main())
