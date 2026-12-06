#!/bin/bash
# Run Claude annotation in batches of 10 with checkpoint recovery

cd /c/Users/rober/Documents/comic_grader/impressable-node

: "${ANTHROPIC_API_KEY:?Set ANTHROPIC_API_KEY in the caller environment}"

BATCH_SIZE=10
CHECKPOINT_EVERY=5
IMAGE_LIST="data/filtered_images.txt"
OUTPUT_FILE="data/vlm_annotations_claude_sahi_156.json"
CHECKPOINT_FILE="data/vlm_annotations_claude_sahi_156_checkpoint.json"
SKIP_COMPLETED="data/vlm_annotations_gpt4o_sahi_completed_205.json"
LOG_FILE="logs/claude_batch_processing.log"

echo "Starting Claude batch annotation with checkpointing" | tee -a $LOG_FILE
echo "Batch size: $BATCH_SIZE" | tee -a $LOG_FILE
echo "Checkpoint every: $CHECKPOINT_EVERY images" | tee -a $LOG_FILE
echo "Started at: $(date)" | tee -a $LOG_FILE
echo "" | tee -a $LOG_FILE

# Run batches until all images are processed
BATCH_NUM=1
while true; do
    echo "======================================" | tee -a $LOG_FILE
    echo "Starting Batch #$BATCH_NUM" | tee -a $LOG_FILE
    echo "Time: $(date)" | tee -a $LOG_FILE
    echo "======================================" | tee -a $LOG_FILE

    # Run annotation with batch size limit
    poetry run python -u scripts/run_batch_annotation.py \
        --image-list "$IMAGE_LIST" \
        --output "$OUTPUT_FILE" \
        --provider claude \
        --model claude-sonnet-4-5-20250929 \
        --skip-completed "$SKIP_COMPLETED" \
        --batch-size "$BATCH_SIZE" \
        --checkpoint-every "$CHECKPOINT_EVERY" \
        2>&1 | tee -a $LOG_FILE

    EXIT_CODE=$?

    if [ $EXIT_CODE -ne 0 ]; then
        echo "Error: Batch $BATCH_NUM failed with exit code $EXIT_CODE" | tee -a $LOG_FILE
        echo "Waiting 30 seconds before retry..." | tee -a $LOG_FILE
        sleep 30
    fi

    # Check if there are more images to process
    # Count remaining images (total - completed)
    TOTAL=$(wc -l < "$IMAGE_LIST")

    if [ -f "$CHECKPOINT_FILE" ]; then
        COMPLETED=$(python -c "import json; data=json.load(open('$CHECKPOINT_FILE')); print(len(data['images']))")
    else
        COMPLETED=0
    fi

    # Also count images from skip-completed file
    if [ -f "$SKIP_COMPLETED" ]; then
        SKIP_COUNT=$(python -c "import json; data=json.load(open('$SKIP_COMPLETED')); print(len(data['images']))")
    else
        SKIP_COUNT=0
    fi

    REMAINING=$((TOTAL - COMPLETED - SKIP_COUNT))

    echo "" | tee -a $LOG_FILE
    echo "Progress: $COMPLETED completed, $REMAINING remaining (of $TOTAL total, $SKIP_COUNT skipped)" | tee -a $LOG_FILE

    if [ $REMAINING -le 0 ]; then
        echo "" | tee -a $LOG_FILE
        echo "All images processed! Completed at: $(date)" | tee -a $LOG_FILE
        break
    fi

    BATCH_NUM=$((BATCH_NUM + 1))
    echo "Waiting 5 seconds before next batch..." | tee -a $LOG_FILE
    echo "" | tee -a $LOG_FILE
    sleep 5
done

echo "" | tee -a $LOG_FILE
echo "Batch processing complete!" | tee -a $LOG_FILE
