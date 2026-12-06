# Multi-stage build for Python backend
# Use ECR Public Gallery mirror to avoid Docker Hub rate limits in CodeBuild
FROM public.ecr.aws/docker/library/python:3.13-slim AS builder

# Install Poetry
RUN pip install --no-cache-dir poetry==2.1.1

WORKDIR /app

# The backend image uses the repository root as its build context so the
# canonical clean-cover diff module can be packaged with the API.
COPY impressable-node/pyproject.toml ./

# Install dependencies (excluding training extras for lighter container)
# Skip lock file to avoid pytorch repository issues in Docker
RUN poetry config virtualenvs.create false \
    && poetry install --only main --no-root --no-interaction --no-ansi --no-cache

# Install inference dependencies (CPU-only PyTorch for smaller image)
RUN pip install --no-cache-dir \
    torch torchvision --index-url https://download.pytorch.org/whl/cpu \
    && pip install --no-cache-dir \
    ultralytics \
    sahi \
    rfdetr==1.5.2 \
    transformers \
    safetensors \
    albumentations==1.4.24 \
    accelerate \
    pycocotools \
    opencv-python-headless \
    timm \
    scipy

# Final stage
FROM public.ecr.aws/docker/library/python:3.13-slim

# Install system dependencies
RUN apt-get update && apt-get install -y \
    libpq-dev \
    gcc \
    curl \
    libgl1 \
    libglib2.0-0 \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

# Copy installed packages from builder
COPY --from=builder /usr/local/lib/python3.13/site-packages /usr/local/lib/python3.13/site-packages
COPY --from=builder /usr/local/bin /usr/local/bin

# Install awscli for S3 model downloads and alembic for DB migrations
RUN pip install --no-cache-dir awscli alembic

# Copy application code and runtime scripts.
COPY impressable-node/app/ ./app/
COPY impressable-node/scripts/ ./scripts/
COPY scripts/clean_cover_diff.py ./scripts/clean_cover_diff.py

# Copy data files needed at runtime
COPY impressable-node/data/defect_taxonomy.json ./data/defect_taxonomy.json
# Runtime lookup must survive a scratch/archive bind mount over /app/data.
COPY impressable-node/data/defect_taxonomy.json ./app/config/defect_taxonomy.json
COPY impressable-node/data/styles/ ./data/styles/
COPY config/audit_family_policy.json /config/audit_family_policy.json

RUN python -c "from app.core.subtype_resolver import _load_taxonomy; assert _load_taxonomy(), 'Runtime taxonomy is empty'"

# Copy alembic config and migrations
COPY impressable-node/alembic.ini ./
COPY impressable-node/migrations/ ./migrations/

# Copy entrypoint script
COPY impressable-node/entrypoint.sh ./entrypoint.sh
RUN chmod +x ./entrypoint.sh

# Fail the image build if the dynamic Stage 3 comparator import regresses.
RUN python -c "import sys; sys.path.insert(0, '/app/scripts'); import clean_cover_diff"

# Create necessary directories
RUN mkdir -p data logs artifacts/models models/yolo models/mask2former/best

# Create non-root user
RUN useradd -m appuser && chown -R appuser:appuser /app
USER appuser

# Expose port (5031 for local dev, can override)
EXPOSE 5031

# Health check — longer start period to allow model downloads
HEALTHCHECK --interval=30s --timeout=10s --start-period=120s --retries=3 \
    CMD curl -f http://localhost:5031/health || exit 1

# Use entrypoint for model downloads + app start
ENTRYPOINT ["./entrypoint.sh"]
