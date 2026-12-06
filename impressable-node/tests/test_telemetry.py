import json
import shutil
import unittest
from pathlib import Path

from app.core.telemetry import LOG_FILE, TelemetryLogger


class TestTelemetry(unittest.TestCase):
    def setUp(self):
        # Backup existing log if any
        if LOG_FILE.exists():
            shutil.copy(LOG_FILE, str(LOG_FILE) + ".bak")
            # Clear log file for test
            with open(LOG_FILE, "w") as f:
                f.write("")

        self.telemetry = TelemetryLogger()

    def tearDown(self):
        # Restore backup if needed or clean up
        pass

    def test_log_inference_structure(self):
        self.telemetry.log_inference(
            comic_id="test_comic_1",
            view="front_cover",
            model_version="vTest",
            duration_ms=120.5,
            defect_count=2,
            avg_confidence=0.85,
        )

        with open(LOG_FILE, "r") as f:
            lines = f.readlines()
            last_line = lines[-1]
            data = json.loads(last_line)

            self.assertEqual(data["event"], "inference")
            self.assertEqual(data["comic_id"], "test_comic_1")
            self.assertEqual(data["defect_count"], 2)
            self.assertIn("timestamp", data)

    def test_log_session_summary_enhanced(self):
        self.telemetry.log_session_summary(
            comic_id="test_summary",
            total_defects=5,
            final_grade="9.2",
            duration_total_ms=5000.0,
            defect_distribution={"spine_tick": 3, "corner_blunt": 2},
            correction_stats={"added": 1},
        )

        with open(LOG_FILE, "r") as f:
            lines = f.readlines()
            last_line = lines[-1]
            data = json.loads(last_line)

            self.assertEqual(data["event"], "session_summary")
            self.assertEqual(data["final_grade"], "9.2")
            self.assertEqual(data["defect_distribution"]["spine_tick"], 3)
            self.assertEqual(data["correction_stats"]["added"], 1)

    def test_rotating_handler_configured(self):
        # Verify handler type
        handlers = self.telemetry.logger.handlers
        from logging.handlers import RotatingFileHandler

        has_rotating = any(isinstance(h, RotatingFileHandler) for h in handlers)
        self.assertTrue(has_rotating, "Logger should have a RotatingFileHandler")


if __name__ == "__main__":
    unittest.main()
