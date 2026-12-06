#!/usr/bin/env python3
"""
Test script to compare VLM providers on comic defect detection.

Tests OpenAI GPT-4o, Claude 3.5 Sonnet, and Ollama on 10 sample images
to determine which provider gives best quality annotations.

Usage:
    poetry run python scripts/test_vlm_providers.py
"""

import asyncio
import json
import os
import sys
from pathlib import Path
from typing import List, Dict, Any

from dotenv import load_dotenv
from PIL import Image

# Add project root to path
PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT))
sys.path.insert(0, str(PROJECT_ROOT / "scripts"))

# Load environment variables
load_dotenv(PROJECT_ROOT / ".env")

from vlm_providers import get_provider, VLMResponse


# Comic defect detection prompt (same as current SAHI pipeline)
DEFECT_DETECTION_PROMPT = """You are analyzing a comic book image for physical defects.

Identify all visible defects from the following categories:
- spine_stress: Spine stress lines, creases along spine
- spine_roll: Spine rolled or rounded (not flat)
- spine_tick: Small tears or stress marks on spine
- corner_crease: Corner bent or creased
- surface_crease: Creases on front/back surface
- surface_dirt: Dirt, stains, or discoloration
- color_loss: Faded colors or color loss
- tear: Tears or rips in the paper
- chip_out: Missing pieces or chips
- water_damage: Water stains or damage
- writing: Pen, marker, or stamp marks
- tape: Tape or adhesive residue

For each defect, provide:
1. Defect type (from the list above)
2. Bounding box: [x1, y1, x2, y2] in pixels from top-left origin
3. Severity: "minor", "moderate", or "major"
4. Confidence: 0.0 to 1.0
5. Brief description

Respond in JSON format:
{
  "defects": [
    {
      "type": "spine_stress",
      "bbox": [100, 50, 150, 300],
      "severity": "moderate",
      "confidence": 0.85,
      "description": "Multiple stress lines visible along spine"
    }
  ]
}

Be precise and only report defects you are confident about. If no defects are visible, return an empty defects array."""


async def test_provider_on_image(
    provider_name: str,
    image_path: Path,
    model: str = None
) -> Dict[str, Any]:
    """Test a single provider on one image."""

    print(f"\n{'='*70}")
    print(f"Testing {provider_name.upper()} on {image_path.name}")
    print(f"{'='*70}")

    try:
        # Load image
        image = Image.open(image_path)
        print(f"Image size: {image.size}")

        # Get provider
        provider = get_provider(provider_name, model=model)
        print(f"Using model: {provider.model}")

        # Analyze
        response = await provider.analyze_image(image, DEFECT_DETECTION_PROMPT)

        # Parse JSON response
        try:
            # Try to extract JSON from response
            text = response.text.strip()

            # Handle markdown code blocks
            if "```json" in text:
                text = text.split("```json")[1].split("```")[0].strip()
            elif "```" in text:
                text = text.split("```")[1].split("```")[0].strip()

            defects_data = json.loads(text)
        except json.JSONDecodeError:
            print(f"[WARNING] Failed to parse JSON response")
            defects_data = {"defects": [], "parse_error": True}

        # Print results
        defect_count = len(defects_data.get("defects", []))
        print(f"\n[RESULTS]")
        print(f"Defects found: {defect_count}")
        print(f"Tokens used: {response.tokens_used}")
        print(f"Cost: ${response.cost_usd:.4f}" if response.cost_usd else "Cost: $0.00 (local)")
        print(f"Latency: {response.latency_ms}ms")

        if defect_count > 0:
            print(f"\nDefect breakdown:")
            for i, defect in enumerate(defects_data["defects"][:5], 1):  # Show first 5
                print(f"  {i}. {defect.get('type', 'unknown')} - {defect.get('severity', 'unknown')} (conf: {defect.get('confidence', 0):.2f})")

            if defect_count > 5:
                print(f"  ... and {defect_count - 5} more")

        return {
            "provider": provider_name,
            "model": provider.model,
            "image": str(image_path),
            "defect_count": defect_count,
            "tokens": response.tokens_used,
            "cost_usd": response.cost_usd,
            "latency_ms": response.latency_ms,
            "defects": defects_data.get("defects", []),
            "raw_response": response.text,
            "success": True
        }

    except Exception as e:
        print(f"[ERROR] {provider_name} failed: {e}")
        import traceback
        traceback.print_exc()

        return {
            "provider": provider_name,
            "image": str(image_path),
            "success": False,
            "error": str(e)
        }


async def compare_providers_on_images(
    image_paths: List[Path],
    providers: List[Dict[str, str]]
) -> Dict[str, Any]:
    """Compare multiple providers on multiple images."""

    results = []

    for image_path in image_paths:
        for provider_config in providers:
            provider_name = provider_config["name"]
            model = provider_config.get("model")

            result = await test_provider_on_image(provider_name, image_path, model)
            results.append(result)

            # Small delay between providers
            await asyncio.sleep(1)

    from datetime import datetime
    return {
        "timestamp": datetime.now().isoformat(),
        "total_tests": len(results),
        "results": results
    }


def print_summary(comparison_results: Dict[str, Any]):
    """Print a summary comparison of all providers."""

    print(f"\n{'='*70}")
    print("SUMMARY COMPARISON")
    print(f"{'='*70}\n")

    # Group by provider
    by_provider = {}
    for result in comparison_results["results"]:
        if not result["success"]:
            continue

        provider = result["provider"]
        if provider not in by_provider:
            by_provider[provider] = []
        by_provider[provider].append(result)

    # Calculate averages
    for provider, results in by_provider.items():
        total_defects = sum(r["defect_count"] for r in results)
        avg_defects = total_defects / len(results)
        total_cost = sum(r.get("cost_usd", 0) for r in results)
        avg_latency = sum(r["latency_ms"] for r in results) / len(results)

        print(f"{provider.upper()}:")
        print(f"  Images tested: {len(results)}")
        print(f"  Avg defects/image: {avg_defects:.1f}")
        print(f"  Total cost: ${total_cost:.4f}")
        print(f"  Avg latency: {avg_latency:.0f}ms")
        print()

    # Recommendation
    print("RECOMMENDATION:")

    # Sort by defect count (higher is better for recall)
    provider_scores = []
    for provider, results in by_provider.items():
        avg_defects = sum(r["defect_count"] for r in results) / len(results)
        total_cost = sum(r.get("cost_usd", 0) for r in results)

        provider_scores.append({
            "provider": provider,
            "avg_defects": avg_defects,
            "cost": total_cost
        })

    provider_scores.sort(key=lambda x: x["avg_defects"], reverse=True)

    best = provider_scores[0]
    print(f"  Best for quality: {best['provider'].upper()} ({best['avg_defects']:.1f} defects/image)")

    # Cost per defect
    for score in provider_scores:
        if score["avg_defects"] > 0:
            cost_per_defect = score["cost"] / (score["avg_defects"] * len(by_provider[score["provider"]]))
            print(f"  {score['provider'].upper()}: ${cost_per_defect:.4f} per defect")


async def main():
    """Main test function."""

    print("VLM Provider Comparison for Comic Defect Detection")
    print("="*70)

    # Check for API keys
    print("\nChecking API keys...")
    has_openai = bool(os.getenv("OPENAI_API_KEY"))
    has_claude = bool(os.getenv("ANTHROPIC_API_KEY"))

    print(f"  OpenAI API Key: {'[OK] Found' if has_openai else '[X] Not set (set OPENAI_API_KEY)'}")
    print(f"  Claude API Key: {'[OK] Found' if has_claude else '[X] Not set (set ANTHROPIC_API_KEY)'}")

    # Find test images
    test_images_dir = PROJECT_ROOT / "data" / "test_images"

    if not test_images_dir.exists():
        print(f"\nError: {test_images_dir} not found")
        return

    # Get 10 sample images
    all_images = list(test_images_dir.glob("*.jpg")) + list(test_images_dir.glob("*.png"))

    if len(all_images) == 0:
        print(f"\nError: No images found in {test_images_dir}")
        return

    # Sample 10 images (or fewer if not available)
    sample_count = min(10, len(all_images))
    sample_images = all_images[:sample_count]

    print(f"\nTesting on {sample_count} sample images from {test_images_dir}")
    for img in sample_images:
        print(f"  - {img.name}")

    # Define providers to test
    providers = []

    if has_openai:
        providers.append({"name": "openai", "model": "gpt-4o"})

    if has_claude:
        providers.append({"name": "claude", "model": "claude-3-5-sonnet-20241022"})

    # Test Ollama only if it's running locally
    try:
        import httpx
        with httpx.Client(timeout=2.0) as client:
            response = client.get("http://localhost:11434/api/tags")
            if response.status_code == 200:
                providers.append({"name": "ollama", "model": "llava:7b"})
                print("  Ollama: [OK] Running locally")
            else:
                print("  Ollama: [X] Not running (skipping)")
    except Exception:
        print("  Ollama: [X] Not running (skipping)")

    if not providers:
        print("\nError: No providers available. Set OPENAI_API_KEY or ANTHROPIC_API_KEY")
        return

    print(f"\nTesting providers: {[p['name'] for p in providers]}")

    # Run comparison
    results = await compare_providers_on_images(sample_images, providers)

    # Save results
    output_file = PROJECT_ROOT / "data" / "vlm_provider_comparison.json"
    output_file.parent.mkdir(parents=True, exist_ok=True)

    with open(output_file, "w") as f:
        json.dump(results, f, indent=2)

    print(f"\nResults saved to: {output_file}")

    # Print summary
    print_summary(results)


if __name__ == "__main__":
    asyncio.run(main())
