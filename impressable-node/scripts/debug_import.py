
import sys
from pathlib import Path
project_root = Path(__file__).resolve().parents[1]
sys.path.append(str(project_root))

print("Importing Settings...")
try:
    from app.config import Settings
    print("Settings imported.")
except Exception as e:
    print(f"Settings import failed: {e}")

print("Importing VisionEnsemble...")
try:
    from app.services.vision_ensemble import VisionEnsemble
    print("VisionEnsemble imported.")
except Exception as e:
    print(f"VisionEnsemble import failed: {e}")
