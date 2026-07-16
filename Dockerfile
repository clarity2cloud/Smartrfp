# SmartRFP Backend - Production-ready Dockerfile
# Multi-stage build for optimized image size

FROM python:3.11-slim as builder

WORKDIR /build

# Install build dependencies
RUN apt-get update && apt-get install -y --no-install-recommends \
    build-essential \
    libpq-dev \
    && rm -rf /var/lib/apt/lists/*

# Copy requirements and install Python dependencies
COPY requirements.txt .
RUN pip install --no-cache-dir --user -r requirements.txt


# Final stage - production image
FROM python:3.11-slim

WORKDIR /app

# Install runtime dependencies:
#   libpq5              - Appwrite/Postgres client runtime
#   curl                - container healthcheck
#   tesseract-ocr        - OCR fallback engine (pytesseract)
#   libgl1, libglib2.0-0, libsm6, libxext6, libxrender1 - OpenCV runtime libs (required by easyocr)
RUN apt-get update && apt-get install -y --no-install-recommends \
    libpq5 \
    curl \
    tesseract-ocr \
    libgl1 \
    libglib2.0-0 \
    libsm6 \
    libxext6 \
    libxrender1 \
    && rm -rf /var/lib/apt/lists/*

# Copy Python dependencies from builder stage
COPY --from=builder /root/.local /root/.local

# Copy application code
COPY . .

# Set environment variables
ENV PATH=/root/.local/bin:$PATH \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    HOST=0.0.0.0 \
    PORT=8000

# Pre-download the EasyOCR model weights at build time (~100MB) so the first
# real request doesn't pay the download cost. Cached under /root/.EasyOCR.
# Falls back to lazy download at runtime if this step fails (e.g. offline build).
RUN python -c "import easyocr; easyocr.Reader(['en'], gpu=False, verbose=False)" || \
    echo "EasyOCR pre-download skipped — will download on first use at runtime"

# Expose port
EXPOSE 8000

# Health check
HEALTHCHECK --interval=30s --timeout=10s --start-period=5s --retries=3 \
    CMD curl -f http://localhost:8000/health || exit 1

# Run the application
CMD ["python", "run.py"]
