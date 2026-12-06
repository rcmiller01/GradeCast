#!/usr/bin/env python3
"""
Simple wrapper to run batch annotation with proper async handling
"""
import asyncio
import sys
from pathlib import Path

# Add to path
PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT))
sys.path.insert(0, str(PROJECT_ROOT / "scripts"))

from annotate_with_gpt4o_sahi import main

if __name__ == "__main__":
    asyncio.run(main())
