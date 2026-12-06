#!/bin/bash
set -e

MODEL_BUCKET="${AWS_S3_BUCKET_MODELS:-comic-grader-training-data}"
YOLO_S3_KEY="${YOLO_S3_KEY:-results/v6_yolov26m/yolov26m/runs/train_20260227_010815/weights/best.pt}"
M2F_S3_PREFIX="${M2F_S3_PREFIX:-results/v6_mask2former/best/}"
DOWNLOAD_MODELS_ON_START="${DOWNLOAD_MODELS_ON_START:-true}"
S3_ENDPOINT="${S3_ENDPOINT_URL:-${AWS_ENDPOINT_URL:-}}"

YOLO_LOCAL="${YOLO_MODEL_PATH:-/app/models/yolo/best.pt}"
M2F_LOCAL="${M2F_MODEL_DIR:-/app/models/mask2former/best}"

echo "=== Model Download ==="
echo "  Bucket: ${MODEL_BUCKET}"
echo "  Enabled: ${DOWNLOAD_MODELS_ON_START}"

AWS_ENDPOINT_ARGS=()
if [ -n "$S3_ENDPOINT" ]; then
    AWS_ENDPOINT_ARGS=(--endpoint-url "$S3_ENDPOINT")
    echo "  Endpoint: ${S3_ENDPOINT}"
fi

if [ "$DOWNLOAD_MODELS_ON_START" = "true" ] || [ "$DOWNLOAD_MODELS_ON_START" = "1" ]; then
    # Download YOLO model if not present
    if [ ! -f "$YOLO_LOCAL" ]; then
        echo "Downloading YOLO model from s3://${MODEL_BUCKET}/${YOLO_S3_KEY}..."
        mkdir -p "$(dirname "$YOLO_LOCAL")"
        aws s3 cp "s3://${MODEL_BUCKET}/${YOLO_S3_KEY}" "$YOLO_LOCAL" \
            --region "${AWS_REGION:-us-east-1}" \
            --only-show-errors \
            "${AWS_ENDPOINT_ARGS[@]}"
        echo "  YOLO model downloaded ($(du -h "$YOLO_LOCAL" | cut -f1))"
    else
        echo "  YOLO model already present"
    fi

    # Download Mask2Former model if not present
    if [ ! -f "${M2F_LOCAL}/model.safetensors" ]; then
        echo "Downloading Mask2Former model from s3://${MODEL_BUCKET}/${M2F_S3_PREFIX}..."
        mkdir -p "$M2F_LOCAL"
        aws s3 sync "s3://${MODEL_BUCKET}/${M2F_S3_PREFIX}" "$M2F_LOCAL" \
            --region "${AWS_REGION:-us-east-1}" \
            --only-show-errors \
            "${AWS_ENDPOINT_ARGS[@]}"
        echo "  Mask2Former model downloaded ($(du -sh "$M2F_LOCAL" | cut -f1))"
    else
        echo "  Mask2Former model already present"
    fi
else
    echo "  Skipping model downloads"
fi

if [ ! -f "$YOLO_LOCAL" ]; then
    for candidate in \
        /models/yolov26m_v6_best.pt \
        /weights/main/yolov26m_v6_best.pt \
        /app/artifacts/v6_yolov26m_best.pt
    do
        if [ -f "$candidate" ]; then
            YOLO_LOCAL="$candidate"
            echo "  Using mounted YOLO checkpoint: $YOLO_LOCAL"
            break
        fi
    done
fi

if [ ! -f "${M2F_LOCAL}/model.safetensors" ] && [ ! -f "${M2F_LOCAL}/pytorch_model.bin" ]; then
    for candidate in \
        /models/mask2former_v6_best \
        /models/mask2former_comic/best \
        /app/models/mask2former/best
    do
        if [ -f "${candidate}/model.safetensors" ] || [ -f "${candidate}/pytorch_model.bin" ]; then
            M2F_LOCAL="$candidate"
            echo "  Using mounted Mask2Former checkpoint: $M2F_LOCAL"
            break
        fi
    done
fi

export YOLO_MODEL_PATH="$YOLO_LOCAL"
export M2F_MODEL_DIR="$M2F_LOCAL"
# Force Python to flush stdout/stderr immediately for CloudWatch log visibility
export PYTHONUNBUFFERED=1

echo "=== Models Ready ==="
echo "  YOLO: $YOLO_MODEL_PATH"
echo "  M2F:  $M2F_MODEL_DIR"

if [ "$#" -gt 0 ]; then
    exec "$@"
fi

exec uvicorn app.main:app --host "${BIND_HOST:-0.0.0.0}" --port "${BIND_PORT:-5031}"
