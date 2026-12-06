#!/bin/bash
# Run Claude annotation for next 150 images in batches of 10 with checkpoint recovery

cd /c/Users/rober/Documents/comic_grader/impressable-node

: "${ANTHROPIC_API_KEY:?Set ANTHROPIC_API_KEY in the caller environment}"

BATCH_SIZE=5
CHECKPOINT_EVERY=3
IMAGE_LIST="data/next_150_images.txt"
OUTPUT_FILE="data/vlm_annotations_claude_next150.json"
CHECKPOINT_FILE="data/vlm_annotations_claude_next150_checkpoint.json"
SKIP_COMPLETED="data/vlm_annotations_skip_376.json"
LOG_FILE="logs/claude_batch_next150.log"

echo "Starting Claude batch annotation - Next 150 images" | tee -a $LOG_FILE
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

    # Merge results into skip file after each batch (whether successful or not)
    if [ -f "$OUTPUT_FILE" ]; then
        echo "Merging batch results into skip file..." | tee -a $LOG_FILE
        poetry run python scripts/merge_batch_results.py "$SKIP_COMPLETED" "$OUTPUT_FILE" "$SKIP_COMPLETED" | tee -a $LOG_FILE
    fi

    if [ $EXIT_CODE -ne 0 ]; then
        echo "Error: Batch $BATCH_NUM failed with exit code $EXIT_CODE" | tee -a $LOG_FILE
        echo "Waiting 30 seconds before retry..." | tee -a $LOG_FILE
        sleep 30
    fi

    # Check if there are more images to process
    TOTAL=$(wc -l < "$IMAGE_LIST")

    # Count completed images from checkpoint OR output file
    if [ -f "$CHECKPOINT_FILE" ]; then
        COMPLETED=$(poetry run python -c "import json; data=json.load(open('$CHECKPOINT_FILE')); print(len(data['images']))")
    elif [ -f "$OUTPUT_FILE" ]; then
        COMPLETED=$(poetry run python -c "import json; data=json.load(open('$OUTPUT_FILE')); print(len(data['images']))")
    else
        COMPLETED=0
    fi

    REMAINING=$((TOTAL - COMPLETED))

    echo "" | tee -a $LOG_FILE
    echo "Progress: $COMPLETED completed, $REMAINING remaining (of $TOTAL total)" | tee -a $LOG_FILE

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
