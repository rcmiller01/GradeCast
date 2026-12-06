#!/bin/bash
# Wrapper script for Claude batch annotation

cd /c/Users/rober/Documents/comic_grader/impressable-node

: "${ANTHROPIC_API_KEY:?Set ANTHROPIC_API_KEY in the caller environment}"

# Run with unbuffered output
poetry run python -u scripts/run_batch_annotation.py \
    --image-list data/filtered_images.txt \
    --output data/vlm_annotations_claude_sahi_156.json \
    --provider claude \
    --model claude-sonnet-4-5-20250929 \
    --skip-completed data/vlm_annotations_gpt4o_sahi_completed_205.json \
    2>&1 | tee logs/claude_batch_tier2.log

echo "Batch processing completed at $(date)"
