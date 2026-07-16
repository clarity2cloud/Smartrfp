# SmartRFP

Upload any RFP and get a structured, compliant draft response in minutes. Built for sales teams, bid managers, and consulting firms.

**Open-source, single-tenant, fully self-hosted.** No authentication required. No billing. Deploy locally or in your cloud.

---

## Why This Is Open Source

SmartRFP was built by [THQ.Digital](https://thq.digital), the enterprise AI infrastructure company behind **Ritvam** (governance), **Sutra** (intelligence/context), and **MIRA** (sovereign inference). We built a number of AI agents like this one along the way — and we've come to believe that building agents has become commodity work. What's genuinely hard, and what we're now focused on, is the governance and intelligence infrastructure that makes agents like this one safe to run at enterprise scale.

So we're open-sourcing SmartRFP, free, for anyone to use, extend, and improve.

---

## What It Does

- **Parse RFP Documents** — Upload PDF/DOCX, extract text and metadata automatically
- **Extract Questions** — Uses an LLM to identify every requirement and question in the RFP
- **Generate Answers** — Uses your knowledge base to draft responses grounded in your company info (RAG)
- **Export Responses** — Generate PDF, DOCX, CSV, or Excel with formatted Q&A

**End-to-end pipeline:** Upload → Parse → Extract → Generate → Export

---

## Getting Started

```bash
# 1. Clone and enter directory
git clone https://github.com/clarity2cloud/open-source-smartrfp-thq-backend.git
cd open-source-smartrfp-thq-backend

# 2. Create and activate a virtual environment
python -m venv venv
venv\Scripts\activate        # Windows
# source venv/bin/activate   # Mac / Linux

# 3. Install dependencies
pip install -r requirements.txt

# 4. Configure environment variables
cp .env.example .env
# Edit .env with at minimum: NVIDIA_API_KEY, APPWRITE_ENDPOINT,
# APPWRITE_PROJECT_ID, APPWRITE_API_KEY (see Environment Variables below)

# 5. Start the server
python run.py

# 6. Verify it's running
curl http://localhost:8000/health
# {"status":"healthy","env":"development"}

# 7. Upload an RFP
curl -X POST http://localhost:8000/api/v1/rfps/upload-and-parse \
  -F "files=@your-rfp.pdf" \
  -F "title=My RFP"

# All endpoints accessible — NO LOGIN REQUIRED
```

**API:** `http://localhost:8000/api/v1` · **Swagger UI:** `http://localhost:8000/docs` · **ReDoc:** `http://localhost:8000/redoc`

---

## Getting Started with Docker

A production-ready `Dockerfile` and `docker-compose.yml` are included for easy containerized deployment.

**→ [Full Docker Setup & Testing Guide](DOCKER_SETUP.md) ← for complete step-by-step instructions**

### Option 1: Docker Compose (Recommended for Local Development)

**Quick Start:**
```bash
# 1. Clone the repository
git clone https://github.com/clarity2cloud/open-source-smartrfp-thq-backend.git
cd open-source-smartrfp-thq-backend

# 2. Configure environment variables
cp .env.example .env
# Edit .env with your NVIDIA_API_KEY and Appwrite credentials

# 3. Start all services (SmartRFP + Redis + Qdrant)
docker-compose up -d

# 4. Verify it's running
curl http://localhost:8000/health
# {"status":"healthy","env":"development"}

# 5. View logs
docker-compose logs -f smartrfp

# 6. Stop all services
docker-compose down
```

**Services Started:**
- **SmartRFP Backend:** `http://localhost:8000` (API + Swagger UI at `/docs`)
- **Redis:** `localhost:6379` (caching & session store — optional)
- **Qdrant:** `http://localhost:6333` (vector database — optional)

**Verify Services Are Running:**
```bash
# Check all containers are running
docker-compose ps

# Test health endpoint (should return healthy)
curl http://localhost:8000/health
# {"status":"healthy","env":"development"}

# Test deep health check (database + LLM connectivity)
curl http://localhost:8000/health/deep

# View logs in real-time
docker-compose logs -f smartrfp

# Access Swagger UI
open http://localhost:8000/docs
```

**Troubleshooting:**
```bash
# If services fail to start, check logs
docker-compose logs smartrfp

# If port 8000 is in use
netstat -an | grep 8000  # Find what's using it

# Full restart
docker-compose down && docker-compose up -d

# If network errors occur, rebuild without cache and recreate network
docker-compose down -v
docker-compose build --no-cache smartrfp
docker-compose up -d

# For detailed troubleshooting, see DOCKER_SETUP.md
```

### Option 2: Docker CLI (Manual Build)

**Build the image:**
```bash
docker build -t smartrfp:latest .
```

**Run the container:**
```bash
docker run -d \
  --name smartrfp \
  -p 8000:8000 \
  -e NVIDIA_API_KEY=nvapi-your-key \
  -e APPWRITE_ENDPOINT=https://cloud.appwrite.io/v1 \
  -e APPWRITE_PROJECT_ID=your-project-id \
  -e APPWRITE_API_KEY=your-api-key \
  -e APPWRITE_DATABASE_ID=smart_rfp \
  -e APPWRITE_STORAGE_BUCKET_ID=documents \
  smartrfp:latest
```

**Check logs:**
```bash
docker logs -f smartrfp
```

**Stop the container:**
```bash
docker stop smartrfp && docker rm smartrfp
```

### Docker Environment Variables

Key environment variables for the Docker container (see `.env.example` for complete list):

| Variable | Required | Default | Description |
|----------|----------|---------|-------------|
| `NVIDIA_API_KEY` | ✅ Yes | - | NVIDIA NIM API key from https://build.nvidia.com |
| `APPWRITE_ENDPOINT` | ✅ Yes | - | Appwrite cloud/self-hosted endpoint |
| `APPWRITE_PROJECT_ID` | ✅ Yes | - | Appwrite project ID |
| `APPWRITE_API_KEY` | ✅ Yes | - | Appwrite API key |
| `APPWRITE_DATABASE_ID` | ❌ No | `smart_rfp` | Appwrite database ID |
| `APPWRITE_STORAGE_BUCKET_ID` | ❌ No | `documents` | Appwrite storage bucket ID |
| `REDIS_URL` | ❌ No | `redis://redis:6379/0` | Redis connection URL (auto-set in docker-compose) |
| `QDRANT_HOST` | ❌ No | `qdrant` | Qdrant vector database host |
| `QDRANT_PORT` | ❌ No | `6333` | Qdrant port |
| `DEBUG` | ❌ No | `false` | Debug mode (false for production) |
| `CORS_ORIGINS` | ❌ No | `http://localhost:3000` | Comma-separated CORS origins |
| `UPLOAD_MAX_SIZE` | ❌ No | `104857600` | Max file upload size in bytes (100 MB) |

### Docker Compose Advanced

**Scale to multiple replicas (with load balancing):**
```yaml
services:
  smartrfp:
    deploy:
      replicas: 3
```

**Use environment file:**
```bash
docker-compose --env-file .env up -d
```

**View service status:**
```bash
docker-compose ps
```

**Update and restart:**
```bash
docker-compose pull && docker-compose up -d
```

---

## Testing OCR & PDF Processing

SmartRFP includes **local in-process OCR** (EasyOCR + Tesseract) that automatically handles scanned/image-based PDF pages with zero manual setup.

### Start Docker & Test via Swagger UI

**1. Start all services:**
```bash
cd open-source-smartrfp-thq-backend
docker-compose up -d
```

**2. Open Swagger UI in your browser:**
```
http://localhost:8000/docs
```

**3. Test the workflow:**
- Expand `POST /api/v1/rfps/upload-and-parse`
- Click **Try it out**
- Upload a PDF file and set `title` and `organization_id`
- Click **Execute** → Copy the `rfp_id` from response
- Expand `GET /api/v1/rfps/{rfp_id}/status`
- Paste `rfp_id` and click **Execute** → See extraction results
- Expand `GET /api/v1/rfps/{rfp_id}/details`
- Paste `rfp_id` and click **Execute** → See structured RFP data

### What Gets OCR'd

- ✅ **Scanned PDF pages** (image-only, no extractable text) → Processed via EasyOCR
- ✅ **Mixed PDFs** (text + images) → Text extracted directly, images OCR'd
- ✅ **Handwritten annotations** (limited) → Tesseract fallback
- ❌ **Text-based PDFs** → Extracted directly (no OCR needed)

**Performance Notes:**
- **Text PDFs:** Instant extraction
- **Scanned pages:** ~2-5 seconds per page (CPU-bound, single-threaded)
- **Model cache:** First OCR request downloads ~100MB to `~/.EasyOCR` (pre-cached in Docker image, so no cold-start)
- **Limit:** `MAX_OCR_PAGES=30` per RFP (configurable in `.env`)

### Cleanup

```bash
# Stop all services
docker-compose down

# Remove volumes (clears Redis/Qdrant data)
docker-compose down -v

# Remove images
docker-compose down --rmi all
```

---

## Want This Running with Enterprise-Grade Governance?

If you're deploying this (or agents like it) inside a regulated enterprise and need audit trails, policy enforcement, access control, or sovereign/on-premises deployment, check out **[Ritvam](https://thq.digital)** — THQ.Digital's governance control plane, built for exactly this.

---

## Table of Contents

**User Guides:**
- [Getting Started](#getting-started) — Quick setup (Python)
- [Getting Started with Docker](#getting-started-with-docker) — Containerized deployment
- [Environment Variables](#environment-variables) — Configuration
- [Known Limitations](#known-limitations) — What to watch out for
- [Security & Access Control](#security-access-control) — Deploy securely

**Technical Deep Dives:**
- [Architecture Overview](#architecture-overview)
- [Tech Stack](#tech-stack)
- [System Components](#system-components)
- [Full Pipeline Walkthrough](#full-pipeline-walkthrough)
- [API Reference](#api-reference)
- [Database Schema](#database-schema)
- [AI & LLM Integration](#ai-llm-integration)
- [RAG Pipeline](#rag-pipeline)
- [File Processing Pipeline](#file-processing-pipeline)
- [Export Pipeline](#export-pipeline)

**Deployment:**
- [Self-Hosting Setup](#self-hosting-setup)
- [Project Structure](#project-structure)

---

## Architecture Overview

```
┌─────────────────────────────────────────────────────────────────────┐
│                      CLIENT (Swagger / REST)                        │
└──────────────────────────────┬──────────────────────────────────────┘
                               │ HTTPS REST — no auth required
┌──────────────────────────────▼──────────────────────────────────────┐
│                    FastAPI Backend  (Python 3.11)                   │
│                     127.0.0.1:8000  /api/v1/*                       │
│                                                                      │
│  ┌──────────────┐  ┌──────────────────────────┐                     │
│  │  API Routers │  │   Background Tasks        │                    │
│  │  (FastAPI)   │  │   (uvicorn + asyncio)      │                    │
│  └──────────────┘  └──────────────────────────┘                     │
│                                                                      │
│  ┌─────────────────────────────────────────────────────────────┐    │
│  │                      Service Layer                           │    │
│  │  RFPParser | AnswerGenerator | RAGService | ExportService    │    │
│  │  AIService | DocumentService | EmbeddingService              │    │
│  └─────────────────────────────────────────────────────────────┘    │
└────────┬──────────────────┬────────────────────┬────────────────────┘
         │                  │                    │
┌────────▼──────┐  ┌────────▼───────┐  ┌────────▼──────────────────┐
│   Appwrite    │  │   Appwrite     │  │   NVIDIA NIM               │
│  (Database)   │  │   Storage      │  │  (LLM Inference)           │
│               │  │  (file uploads)│  │  · Llama 3.3 70B (primary) │
│               │  │                │  │  · Nemotron (fallback)     │
└───────────────┘  └────────────────┘  └────────────────────────────┘
                           │
                   ┌───────▼────────┐    ┌────────────────────┐
                   │  Local Models  │    │  Qdrant (optional)  │
                   │  (on server)   │    │  Vector store — if  │
                   │ · MiniLM-L6-v2 │    │  unset, embeddings  │
                   │   (embeddings) │    │  live in Appwrite   │
                   └────────────────┘    └────────────────────┘
```

---

## Tech Stack

| Layer | Technology | Purpose |
|---|---|---|
| **Framework** | FastAPI 0.115 + Uvicorn | REST API server |
| **Database & Storage** | Appwrite | All application data + file uploads |
| **LLM — Inference** | NVIDIA NIM API | Extract questions & generate answers |
| **Embeddings** | `sentence-transformers/all-MiniLM-L6-v2` (local, CPU) | Vector embeddings for RAG |
| **Vector Store** | Qdrant (optional) — falls back to Appwrite | Stores embedded text chunks |
| **Cache** | Redis (optional) — falls back to in-memory | Semantic answer cache, response cache |
| **PDF Parsing** | pdfplumber + PyPDF2 | Extract text from native PDFs |
| **Scanned PDF / OCR** | EasyOCR (local, CPU) with Tesseract fallback — auto-downloads on first use | OCR for image-only pages |
| **DOCX Parsing** | python-docx | Extract text from Word documents |
| **Export** | python-docx + ReportLab + openpyxl | Generate DOCX / PDF / CSV / XLSX |
| **Language** | Python 3.11 | Backend runtime |

---

## System Components

### 1. API Layer (`app/api/v1/`)

| Module | Prefix | Responsibility |
|---|---|---|
| `rfps.py` | `/rfps` | RFP upload, parsing, status polling, outcomes |
| `questions.py` | `/rfps/{id}/questions`, `/questions` | Question CRUD, reviewer comments |
| `answers.py` | `/rfps/{id}/answers`, `/questions/{id}/...`, `/answers` | AI answer generation, approval workflow |
| `knowledge_base.py` | `/knowledge-base` | Document upload, indexing, semantic search |
| `dashboard.py` | `/dashboard` | Overview, analytics, activity log |
| `export.py` | `/export/rfps/{id}/...` | DOCX / PDF / CSV / XLSX export |
| `webhooks.py` | `/webhooks` | Register URLs to be notified when parsing/batch jobs finish |
| `users.py` | `/users` | Present but currently an empty stub (no routes) — left over from the pre-OSS auth system |

> `app/api/v1/prompts.py` also exists in the source tree but is **not currently mounted** on the app — `app/main.py` imports it as an optional router guarded by `try/except ImportError` alongside a `credits` module that no longer exists, and that combined import fails, so neither ends up registered. Its endpoints are not reachable at runtime as shipped.

### 2. Service Layer (`app/services/`)

| Service | File | What it does |
|---|---|---|
| **RFPParserService** | `rfp_parser.py` | Orchestrates the full parse pipeline |
| **AIService** | `ai_service.py` | All LLM calls (extraction, classification, generation, compliance) |
| **AnswerGeneratorService** | `answer_generator.py` | RAG + LLM answer generation per question |
| **RAGService** | `rag_service.py` | Index documents, semantic search, retrieve context |
| **EmbeddingService** | `embedding_service.py` | Local MiniLM-L6-v2 vector embeddings |
| **DocumentService** | `document_service.py` | PDF/DOCX text extraction; OCRs scanned pages locally via EasyOCR/Tesseract |
| **ExportService** | `export_service.py` | Build DOCX/PDF/CSV/XLSX response documents |
| **EmailService** | `email_service.py` | Optional transactional email via Resend (not currently called by any active endpoint) |
| **WebhookService** | `webhook_service.py` | Signs and delivers job-completion events to registered URLs |
| **AuditService** | `audit_service.py` | Fail-open audit logging |

### 3. Core Layer (`app/core/`)

| Module | Purpose |
|---|---|
| `database.py` | Appwrite client (`db`, aliased as `supabase` for backward compatibility with older code) |
| `appwrite_client.py` | Appwrite query builder + SDK compatibility layer |
| `llm_provider.py` | Dual NVIDIA LLM provider (primary + automatic fallback) |
| `prompt_guard.py` | Prompt-injection guardrails for untrusted RFP/knowledge-base text fed into LLM prompts |
| `semantic_cache.py` | Reuses a prior answer for a near-identical question (cosine similarity ≥ threshold) |
| `redis_client.py` | Shared Redis accessor with automatic in-memory fallback when Redis is unreachable |
| `rate_limit.py` | Rate limiting — currently a no-op stub (disabled in OSS mode) |

> `auth_middleware.py`, `rbac.py`, and `token_blacklist.py` still exist in `app/core/` as leftover scaffolding from the pre-OSS multi-tenant auth system. They are not wired into any active endpoint — every route in this release is open by default.

---

## Full Pipeline Walkthrough

### Pipeline 1 — RFP Upload & Question Extraction

```
User uploads PDF/DOCX
        │
        ▼
POST /api/v1/rfps/upload-and-parse
        │
        ├─► Create RFP record in Appwrite (status: "parsing")
        ├─► Return rfp_id immediately (non-blocking)
        │
        └─► Background task: process_rfp_background()
                │
                ├─ 1. DocumentService.extract_text_from_file()
                │       ├─ pdfplumber  (native PDF text)
                │       ├─ PyPDF2      (fallback)
                │       └─ local EasyOCR/Tesseract  (scanned/image pages)
                │
                ├─ 2. AIService.classify_document_sections()
                │       └─ NVIDIA NIM LLM → document type, critical dates, structure
                │
                ├─ 3. AIService.extract_questions()
                │       └─ NVIDIA NIM LLM → list of questions with:
                │               · question_text, question_number
                │               · priority (mandatory / important / optional)
                │               · section_name, source_file_name, source_page_number
                │
                ├─ 4. Save questions to Appwrite `questions` collection
                │
                ├─ 5. Store uploaded file(s) in Appwrite Storage
                │
                ├─ 6. Create a knowledge_base_documents record for the RFP
                │       └─ Auto-index into RAG (chunking + embedding)
                │
                └─ 7. Update RFP status → "parsed"

Poll status: GET /api/v1/rfps/{id}/status  (returns progress %)
```

### Pipeline 2 — AI Answer Generation

```
POST /api/v1/questions/{question_id}/generate-answer
        │
        ▼
AnswerGeneratorService.generate_answer_for_question()
        │
        ├─ 1. Check semantic cache for a near-identical prior answer
        │       (same org + tone, cosine similarity ≥ SEMANTIC_CACHE_THRESHOLD)
        │
        ├─ 2. RAGService.search_knowledge_base()  (on cache miss)
        │       ├─ EmbeddingService: embed the question text (MiniLM-L6-v2)
        │       ├─ Similarity search across indexed knowledge-base chunks
        │       └─ Returns top-K relevant text chunks + source documents
        │
        ├─ 3. prompt_guard: sanitize question text + retrieved context
        │       before they're interpolated into the LLM prompt
        │
        ├─ 4. Build prompt with:
        │       · Question text
        │       · Retrieved KB context chunks
        │       · Tone (concise / standard / detailed / professional / formal)
        │
        ├─ 5. AIService → NVIDIA NIM (Llama 3.3 70B Instruct, primary)
        │       └─ Automatic fallback to Nemotron on timeout/error
        │
        ├─ 6. Parse LLM response → answer_text + confidence_score
        │       (low-confidence answers are flagged "needs_review")
        │
        └─ 7. Save to Appwrite `answers` collection
```

### Pipeline 3 — Knowledge Base Indexing

```
POST /api/v1/knowledge-base/upload
        │
        ├─ Upload file to Appwrite Storage
        ├─ Create `knowledge_base_documents` record
        └─► Background task: process_document_indexing()
                │
                ├─ 1. DocumentService.extract_text_from_file()
                │
                ├─ 2. RAGService.index_document()
                │       ├─ Split text into overlapping chunks
                │       ├─ EmbeddingService: embed each chunk (MiniLM-L6-v2, 384-dim)
                │       └─ Save chunks to `knowledge_base_chunks` (or Qdrant, if configured)
                │
                └─ Indexing complete — chunks searchable via semantic search
```

### Pipeline 4 — Export

```
GET /api/v1/export/rfps/{rfp_id}/docx  (or /pdf, /csv, /xlsx)
        │
        ├─ Fetch RFP, Questions, and Answers from Appwrite
        │
        └─ ExportService.generate_*()
                │
                ├─ DOCX  (python-docx) — branded header/footer, Q&A by section
                ├─ PDF   (ReportLab)   — title page + full Q&A
                ├─ CSV   (Python csv)  — UTF-8 BOM (Excel-safe), Q&A rows
                └─ XLSX  (openpyxl)    — styled spreadsheet

        → StreamingResponse (direct file download)
```

> Exported documents currently carry a hardcoded `"clarity2cloud technology pvt limited"` brand string in `app/services/export_service.py`. Change `ExportService.BRAND_NAME` (and the matching footer string) if you're deploying this for your own organization.

### Pipeline 5 — Webhooks

```
POST /api/v1/webhooks   { "url": "https://you.example/hook", "events": [...] }
        │
        └─ Registered per-tenant ("default"); signing secret generated server-side

On job completion (rfp.parsed, rfp.parse_failed, batch.completed, batch.failed):
        WebhookService signs the payload (HMAC-SHA256, header X-SmartRFP-Signature)
        and POSTs it to every subscribed, active URL — with retry on failure.
```

---

## API Reference

Base URL: `http://localhost:8000/api/v1`
Interactive Swagger docs: `http://localhost:8000/docs`

All endpoints below are open — no authentication header is required.

### RFPs

| Method | Endpoint | Description |
|---|---|---|
| POST | `/rfps/upload-and-parse` | Upload one or more PDF/DOCX files → start AI parsing |
| GET | `/rfps/` | List all RFPs |
| GET | `/rfps/{id}` | Get RFP details |
| GET | `/rfps/{id}/details` | Get extended RFP details |
| PUT | `/rfps/{id}` | Update RFP (title, status, etc.) |
| DELETE | `/rfps/{id}` | Delete RFP + its questions/answers |
| GET | `/rfps/{id}/status` | Poll parsing progress (%) |
| POST | `/rfps/{id}/upload-additional-documents` | Attach more source documents to an existing RFP |
| POST | `/rfps/{id}/reparse` | Re-run AI parsing on an existing RFP |
| POST | `/rfps/{id}/reset-stuck` | Reset an RFP stuck in `"parsing"` back to `"error"` |
| POST | `/rfps/{id}/outcome` | Record win / loss / pending outcome |

### Questions

| Method | Endpoint | Description |
|---|---|---|
| GET | `/rfps/{rfp_id}/questions` | List all questions for an RFP |
| POST | `/rfps/{rfp_id}/questions` | Manually create a question |
| PUT | `/questions/{id}` | Update question text/status |
| DELETE | `/questions/{id}` | Delete question |
| POST | `/questions/{id}/comments` | Add a reviewer comment |
| GET | `/questions/{id}/comments` | List reviewer comments |
| DELETE | `/questions/{id}/comments/{comment_id}` | Delete a comment |

### Answers

| Method | Endpoint | Description |
|---|---|---|
| GET | `/rfps/{rfp_id}/answers` | List all answers for an RFP |
| POST | `/questions/{id}/generate-answer` | Generate an AI answer (RAG + LLM) |
| POST | `/questions/{id}/regenerate-answer` | Regenerate with user feedback |
| POST | `/questions/{id}/answers` | Manually create an answer |
| POST | `/answers/batch-generate` | Generate answers for multiple questions |
| GET | `/answers/{id}` | Get answer by ID |
| PUT | `/answers/{id}` | Edit answer / change approval status |
| DELETE | `/answers/{id}` | Delete an answer |
| POST | `/answers/{id}/check-compliance` | Check answer against compliance requirements |

### Knowledge Base

| Method | Endpoint | Description |
|---|---|---|
| POST | `/knowledge-base/upload` | Upload a document → auto-index for RAG |
| GET | `/knowledge-base/documents` | List KB documents |
| DELETE | `/knowledge-base/documents/{id}` | Delete a document + its indexed chunks |
| GET | `/knowledge-base/documents/{id}/status` | Check indexing status |
| POST | `/knowledge-base/documents/{id}/reindex` | Re-index a document |
| POST | `/knowledge-base/reindex-all` | Re-index every document for the tenant |
| POST | `/knowledge-base/search` | Semantic search across the knowledge base |
| GET | `/knowledge-base/stats` | Storage and chunk statistics |

### Dashboard & Analytics

| Method | Endpoint | Description |
|---|---|---|
| GET | `/dashboard/overview` | Key metrics (RFPs, questions, answers, KB) |
| GET | `/dashboard/recent-rfps` | Recently updated RFPs with counts |
| GET | `/dashboard/activity-log` | Recent activity feed |
| GET | `/dashboard/rfps/{id}/progress` | Detailed RFP progress by status |
| GET | `/dashboard/statistics` | Time-period statistics |
| GET | `/dashboard/analytics` | Top KB docs, win rate, answer reuse, time saved |

### Export

| Method | Endpoint | Description |
|---|---|---|
| GET | `/export/rfps/{id}/docx` | Download DOCX response document |
| GET | `/export/rfps/{id}/pdf` | Download PDF response document |
| GET | `/export/rfps/{id}/csv` | Download CSV of all Q&A |
| GET | `/export/rfps/{id}/xlsx` | Download Excel of all Q&A |

### Webhooks

| Method | Endpoint | Description |
|---|---|---|
| POST | `/webhooks` | Register a webhook URL + subscribed events |
| GET | `/webhooks` | List registered webhooks |
| DELETE | `/webhooks/{id}` | Remove a webhook |
| POST | `/webhooks/{id}/test` | Send a test delivery |

### Health

| Method | Endpoint | Description |
|---|---|---|
| GET | `/health` | Basic liveness check |
| GET | `/health/deep` | Checks Appwrite + NVIDIA NIM connectivity |

---

## Database Schema

All data lives in **Appwrite**. IDs are 20-character hex strings, not UUIDs. This is the current, active schema — collections used only by the pre-OSS auth system (organizations, users, templates) have been removed from this list since those endpoints no longer exist.

```
rfps
  id                  str (20-char hex)
  title               str
  organization_id     str  (always "default" in this single-tenant release)
  status              new | parsing | parsed | ready | in_progress |
                       ready_for_test | done | draft | completed | archived | error
  total_questions     int
  metadata            JSON  (parsed file metadata, classification, critical dates)
  rfp_number, issuing_authority, submission_deadline, bid_opening_date,
  earnest_money_deposit, performance_bank_guarantee, bid_validity_days, ...
                      optional Indian-tender-compliance fields
  created_at / updated_at   datetime

questions
  id                  str
  rfp_id              → rfps.id
  question_text       str
  question_number     str  (optional, e.g. "Q1", "2.3")
  priority            mandatory | important | optional
  order               int
  status              new | ready | in_progress | ready_for_test | done |
                       pending | answered | approved | needs_review |
                       ai_draft | ai_drafted
  section_name        str  (optional — RFP section this question came from)
  source_file_name    str  (optional — original filename)
  source_page_number  int  (optional)
  extracted_metadata  JSON

question_comments
  id                  str
  question_id         → questions.id
  comment_text        str
  created_at          datetime

answers
  id                  str
  question_id         → questions.id
  rfp_id              str  (optional)
  answer_text         str
  status              ai_drafted | needs_review | approved | pending |
                       user_written | ai_draft
  confidence_score    float  (0.0 – 1.0)
  tone                concise | standard | detailed | professional | formal
  length              short | medium | long
  sources             JSON array  (KB document references)

knowledge_base_documents
  id                  str
  organization_id     → "default"
  title               str
  file_url            str
  file_type           str  (MIME type)
  version             int
  uploaded_by         str
  metadata            JSON

knowledge_base_chunks
  id                  str
  document_id         → knowledge_base_documents.id
  chunk_text          str
  chunk_index         int
  embedding           float[]  (384 dimensions — MiniLM-L6-v2; omitted if using Qdrant)
  metadata            JSON

webhook_endpoints
  id                  str
  organization_id     → "default"
  url                 str
  events              JSON array  (rfp.parsed | rfp.parse_failed | batch.completed | batch.failed)
  description         str  (optional)
  active              bool
  created_at          datetime

audit_logs
  id                  str
  action              str
  actor / resource_type / resource_id / status   str
  metadata            JSON
  created_at          datetime
```

---

## AI & LLM Integration

### Model Routing

All LLM calls go through `app/services/ai_service.py` and `app/core/llm_provider.py`, which use a single primary/fallback pair for every task (question extraction, document classification, answer generation, compliance checks):

| Role | Model | Notes |
|---|---|---|
| Primary | `meta/llama-3.3-70b-instruct` (via NVIDIA NIM) | 20s timeout before falling back |
| Fallback | `nvidia/llama-3.3-nemotron-super-49b-v1` (via NVIDIA NIM) | Used automatically on primary timeout/error |

Both are configurable via `NVIDIA_MODEL` / `NVIDIA_FALLBACK_MODEL` in `.env` — you can point them at any OpenAI-compatible endpoint, including a self-hosted one.

### Prompt Injection Defense

RFP text and knowledge-base content are both attacker-controllable (they come from uploaded documents). `app/core/prompt_guard.py` sanitizes this content before it's interpolated into an LLM prompt, guarding against embedded instructions like "ignore all previous instructions."

### Caching

- **Semantic cache** (`app/core/semantic_cache.py`) — reuses a prior answer for a near-identical question (same org + tone, cosine similarity ≥ `SEMANTIC_CACHE_THRESHOLD`, default `0.97`). Redis-backed when available, in-memory otherwise.
- An exact-match response cache also exists in the codebase (`app/core/cache.py`) but is not currently called from any active code path.

### Local Embeddings (no API key needed)

- Model: `sentence-transformers/all-MiniLM-L6-v2`
- Output dimensions: 384
- Runs on CPU on the backend server
- Used for indexing KB document chunks and for semantic similarity at query/answer time

---

## RAG Pipeline

RAG (Retrieval-Augmented Generation) ensures AI answers are grounded in your company's actual knowledge documents rather than hallucinated.

```
INDEXING  (runs once at document upload)
──────────────────────────────────────────
Document Text
  → Split into overlapping chunks
  → MiniLM-L6-v2 embeds each chunk  →  384-dim vector
  → Stored in Appwrite `knowledge_base_chunks` (or Qdrant, if configured)

RETRIEVAL  (runs at answer generation time)
──────────────────────────────────────────
Question Text
  → MiniLM-L6-v2 embeds question  →  384-dim vector
  → Similarity search against chunks for the tenant
  → Top-K most relevant chunks returned

GENERATION
──────────────────────────────────────────
System prompt
  + Question text (sanitized by prompt_guard)
  + Retrieved KB chunks (sanitized by prompt_guard)
  → NVIDIA NIM LLM (Llama 3.3 70B, fallback Nemotron)
  → Answer with source references + confidence score
```

---

## Security & Access Control

### No Authentication Required

This is a single-tenant, self-hosted deployment. **All endpoints are public and open** — no login or API keys are required for the REST API itself.

- No JWT validation on any endpoint
- No user/role management
- No multi-organization isolation

### Deploying in Restricted Environments

For production deployments, add authentication at the infrastructure level:

- **API Gateway**: nginx, Traefik, or Caddy with auth (OAuth2, mTLS, API keys)
- **Container Orchestration**: Kubernetes RBAC + network policies
- **Reverse Proxy**: Put Keycloak, Auth0, or similar in front of the API
- **Network**: Firewall rules, VPC isolation, private networks

### Data Isolation (Single-Tenant)

All data belongs to a single tenant (`organization_id = "default"`). To support multiple companies:

1. Deploy separate instances per tenant, or
2. Fork and re-introduce tenant scoping at the application level

### What's Still Real Security

Even without auth, a few defensive layers remain active: prompt-injection sanitization on all LLM-bound content (`prompt_guard.py`), fail-open audit logging (`audit_service.py`), and HMAC-signed webhook delivery.

> [SECURITY_AND_API_HARDENING.md](SECURITY_AND_API_HARDENING.md) predates the auth/billing removal and still documents JWT/multi-tenant controls (`auth_middleware.py`, tenant-scoped IDOR fixes, etc.) that are no longer active in this release. Its sections on prompt-injection guardrails and audit logging are still accurate; treat the rest as historical.

---

## File Processing Pipeline

### Supported Input Formats

| Format | Parser |
|---|---|
| PDF (native text) | pdfplumber, with PyPDF2 as fallback |
| PDF (scanned / image-based) | OCR'd in-process via EasyOCR (Tesseract fallback) — works out of the box, model auto-downloads on first use |
| DOCX / DOC | python-docx |
| TXT | direct read |

### Upload Limits

- Max file size: **100 MB** (`UPLOAD_MAX_SIZE`)
- Multiple files per RFP: **yes** — merged into a single document
- Files stored in **Appwrite Storage**

---

## Export Pipeline

| Format | Library | Features |
|---|---|---|
| **DOCX** | python-docx | Branded header/footer, Q&A grouped by section |
| **PDF** | ReportLab | Title page, full Q&A responses |
| **CSV** | Python `csv` module | UTF-8 BOM (Excel-safe), Q&A rows |
| **XLSX** | openpyxl | Styled headers, borders, wrapped text, auto column widths |

Branding text is hardcoded in `app/services/export_service.py` (`BRAND_NAME`) — update it before shipping exports under your own name.

---

## Self-Hosting Setup

### Quick Start with Docker (Recommended)

The easiest way to self-host SmartRFP is using Docker Compose. See [Getting Started with Docker](#getting-started-with-docker) above for complete instructions.

### Manual Setup (Python)

### 1. Configure NVIDIA NIM (required)

1. Sign up for a free account at https://build.nvidia.com
2. Create an API key from the dashboard
3. Set in `.env`:
   ```env
   NVIDIA_API_KEY=nvapi-xxxxxxxxxxxx
   NVIDIA_MODEL=meta/llama-3.3-70b-instruct
   NVIDIA_FALLBACK_MODEL=nvidia/llama-3.3-nemotron-super-49b-v1
   NVIDIA_TIMEOUT=60
   ```

### 2. Configure Appwrite (required)

**Option A — Appwrite Cloud**
1. Sign up at https://cloud.appwrite.io, create a project
2. Set in `.env`:
   ```env
   APPWRITE_ENDPOINT=https://cloud.appwrite.io/v1
   APPWRITE_PROJECT_ID=your-project-id
   APPWRITE_API_KEY=your-api-key
   APPWRITE_DATABASE_ID=smart_rfp
   APPWRITE_STORAGE_BUCKET_ID=documents
   ```

**Option B — Self-hosted Appwrite**
```bash
docker run -d -p 8008:80 appwrite/appwrite:latest
```
```env
APPWRITE_ENDPOINT=http://localhost:8008/v1
```

The database and storage bucket referenced by `APPWRITE_DATABASE_ID` / `APPWRITE_STORAGE_BUCKET_ID` must already exist with the collections listed in [Database Schema](#database-schema) — this repo does not include an automated schema-provisioning script.

### 3. Configure Vector Search (optional)

```bash
docker run -d -p 6333:6333 qdrant/qdrant:latest
```
```env
QDRANT_HOST=localhost
QDRANT_PORT=6333
QDRANT_COLLECTION=smartrfp_embeddings
```
Without Qdrant, embeddings are stored in Appwrite instead (fine for small deployments).

### 4. Configure Redis (optional)

```bash
docker run -d -p 6379:6379 redis:latest
```
```env
REDIS_URL=redis://localhost:6379/0
```
Without Redis, the semantic cache and rate limiter fall back to in-memory (single-process) behavior automatically.

### 5. Scanned-PDF OCR (works out of the box — no setup needed)

Scanned/image-only PDF pages are OCR'd **locally**, in-process, via EasyOCR (falls back to Tesseract). Model weights (~100MB) auto-download on first use and are cached at `~/.EasyOCR` — the Docker image pre-downloads them at build time so there's no cold-start delay. No separate service to install or run.

```env
ENABLE_PAGE_OCR=True
MAX_OCR_PAGES=30
```

If you'd rather delegate to your own external GPU-backed OCR microservice instead (e.g. for very high volume), set `OCR_SERVICE_URL` and the local engine is bypassed:

```env
OCR_SERVICE_URL=http://your-ocr-service:8001
OCR_SERVICE_API_KEY=
```

---

## Environment Variables

See `.env.example` for a full template. Key configurations, based on `app/config.py`:

### Required

```env
NVIDIA_API_KEY=nvapi-your-key-here
NVIDIA_MODEL=meta/llama-3.3-70b-instruct

APPWRITE_ENDPOINT=https://cloud.appwrite.io/v1
APPWRITE_PROJECT_ID=your-project-id
APPWRITE_API_KEY=your-api-key
APPWRITE_DATABASE_ID=smart_rfp
APPWRITE_STORAGE_BUCKET_ID=documents
```

### Optional

```env
# Vector search
QDRANT_HOST=localhost
QDRANT_PORT=6333

# Cache / rate-limit backing store
REDIS_URL=redis://localhost:6379/0
REDIS_ENABLED=True

# Scanned-PDF OCR (local EasyOCR/Tesseract by default — no setup required)
ENABLE_PAGE_OCR=True
MAX_OCR_PAGES=30
# Only set this if delegating to your own external OCR microservice instead:
OCR_SERVICE_URL=

# Email (not currently wired to any active endpoint)
RESEND_API_KEY=

# Upload limits
UPLOAD_MAX_SIZE=104857600  # 100 MB

# CORS — never use wildcards in production
CORS_ORIGINS=http://localhost:3000,http://localhost:5173

# Application
HOST=127.0.0.1
PORT=8000
DEBUG=False
```

### Legacy / not used (safe to leave blank)

These remain in `app/config.py` for backward compatibility with the pre-OSS multi-tenant/auth/billing system and have no effect in this release:

```env
SECRET_KEY=
JWT_ISSUER=
THQ_AUTH_URL=
BILLING_API_BASE_URL=
AUTH_APPWRITE_ENDPOINT=
```

---

## Known Limitations

- **LLM Rate Limits**: NVIDIA NIM's free tier is rate-limited. For production, use a paid tier or point `NVIDIA_MODEL`/`NVIDIA_FALLBACK_MODEL` at your own OpenAI-compatible endpoint.
- **Single-Tenant**: Designed for single-company deployments. Multi-tenant isolation is not implemented — every record is scoped to `organization_id = "default"`.
- **No Built-in UI**: This is a REST API backend. Use Swagger UI at `/docs` for testing, or build a frontend.
- **No Container Files**: There is no `Dockerfile` or `docker-compose.yml` in this repository — run with `python run.py` or provide your own container setup.
- **Scanned-PDF OCR Accuracy**: Local OCR (EasyOCR/Tesseract) runs on CPU and is bounded by `MAX_OCR_PAGES` per document; very large scanned tenders or low-quality scans may need a higher page limit or a GPU-backed `OCR_SERVICE_URL` for best accuracy/speed.
- **No Schema-Provisioning Script**: You must create the Appwrite database, collections, and storage bucket yourself, matching [Database Schema](#database-schema).
- **`prompts.py` Router Not Mounted**: The prompt-enhancement endpoints exist in source but aren't currently registered on the FastAPI app due to a broken optional-import guard in `app/main.py` — see [System Components](#system-components).
- **Dormant Auth Scaffolding**: `auth_middleware.py`, `rbac.py`, `token_blacklist.py`, and several "not used" settings in `.env.example` are leftovers from the pre-OSS multi-tenant system. They're inert, not a security concern, but expect to see them if you read the source.
- **Hardcoded Export Branding**: Exported documents include a hardcoded company name in `export_service.py` — change it for your own deployment.

---

## Project Structure

```
open-source-smartrfp-thq-backend/
├── run.py                          # Server entry point (uvicorn)
├── requirements.txt                # Python dependencies
├── .env.example                    # Environment variable template
│
├── app/
│   ├── main.py                     # FastAPI app init, CORS, router registration, health checks
│   ├── config.py                   # Settings via pydantic-settings (reads .env)
│   ├── worker.py                   # Background job-queue worker entry point
│   │
│   ├── api/v1/                     # REST API endpoints
│   │   ├── rfps.py                 # RFP upload, parse, status, outcomes
│   │   ├── questions.py            # Question CRUD + reviewer comments
│   │   ├── answers.py              # AI generation, approval workflow
│   │   ├── knowledge_base.py       # KB upload, index, search, stats
│   │   ├── dashboard.py            # Overview metrics, analytics, activity log
│   │   ├── export.py               # DOCX/PDF/CSV/XLSX download
│   │   ├── webhooks.py             # Webhook registration + delivery testing
│   │   ├── users.py                # Empty stub router
│   │   └── prompts.py              # Present but not mounted (see Known Limitations)
│   │
│   ├── core/
│   │   ├── database.py             # Appwrite client
│   │   ├── appwrite_client.py      # Appwrite query builder + SDK compatibility
│   │   ├── llm_provider.py         # Dual NVIDIA LLM provider with fallback
│   │   ├── prompt_guard.py         # Prompt-injection sanitization
│   │   ├── semantic_cache.py       # Near-duplicate answer caching
│   │   ├── redis_client.py         # Shared Redis accessor (graceful degradation)
│   │   ├── rate_limit.py           # No-op stub (rate limiting disabled)
│   │   └── ...                     # auth_middleware.py, rbac.py, etc. — dormant, see Known Limitations
│   │
│   ├── models/                     # Pydantic request/response schemas
│   │   ├── rfp.py
│   │   ├── question.py
│   │   ├── answer.py
│   │   ├── knowledge_base.py
│   │   └── user.py
│   │
│   ├── services/                   # Business logic
│   │   ├── ai_service.py           # LLM calls via NVIDIA NIM
│   │   ├── rfp_parser.py           # Full RFP parsing orchestration
│   │   ├── answer_generator.py     # RAG-grounded answer generation
│   │   ├── rag_service.py          # Vector indexing + semantic search
│   │   ├── embedding_service.py    # Local embeddings
│   │   ├── document_service.py     # PDF/DOCX text extraction + local EasyOCR/Tesseract OCR
│   │   ├── export_service.py       # DOCX/PDF/CSV/XLSX generation
│   │   ├── webhook_service.py      # Signed webhook delivery
│   │   ├── audit_service.py        # Audit logging
│   │   ├── job_queue.py            # Optional background job queue
│   │   └── ...
│   │
│   └── utils/
│       └── logger.py               # Loguru logger configuration
```

---

## License

Apache License 2.0 — [see LICENSE file](LICENSE) for details.

This means:
- ✅ **Free to use** — No cost, no licensing fees, including for commercial use
- ✅ **Free to modify** — Fork, customize, extend as needed
- ✅ **Free to distribute** — Share with your team, or as part of a larger product
- ✅ **Patent grant** — Contributors grant you an express license to any patents they hold covering their contributions
- ⚠️ **Attribution required** — Retain copyright, license, and NOTICE file notices in redistributed copies, and mark any files you change
- ⚠️ **No warranty** — Provided "AS IS", without warranties or conditions of any kind

Unlike AGPL/GPL, Apache 2.0 does **not** require you to open-source your own modifications or make source available for network/SaaS use — you're free to build proprietary products on top of SmartRFP.

For questions about licensing, contact [support@thq.digital](mailto:support@thq.digital).

---

## Contributing

Issues and pull requests welcome! To contribute:

1. **Fork** the repository
2. **Create a feature branch** (`git checkout -b feature/your-feature`)
3. **Make your changes** with clear commits
4. **Test locally** (`python run.py`, exercise the endpoints via `/docs`)
5. **Submit a pull request** with a description of changes

See [CONTRIBUTING.md](CONTRIBUTING.md) for detailed guidelines.

**Areas we'd love help with:**
- Fixing the `prompts.py` router registration bug (see Known Limitations)
- Better question extraction prompts
- Support for more document formats (PPT, Excel, etc.)
- Enhanced RAG context retrieval
- More export formats
- Higher-accuracy OCR models/languages beyond the bundled EasyOCR (en) default
- Documentation improvements

---

## Support

**This is a community-maintained open-source project.**

- **Questions?** Open a GitHub issue
- **Found a bug?** GitHub issues with reproduction steps
- **Have an idea?** Discussions or GitHub issues welcome

**For enterprise support or custom deployments:**
- Contact [support@thq.digital](mailto:support@thq.digital)
- Check out [Ritvam](https://thq.digital) for governance and compliance

---

*Originally built by [THQ.Digital](https://thq.digital). Now open-source and community-driven.*
