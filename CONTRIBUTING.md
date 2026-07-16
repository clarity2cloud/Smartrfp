# Contributing to SmartRFP

Thank you for your interest in contributing to SmartRFP! This document provides guidelines and instructions for contributing.

## Code of Conduct

Be respectful, inclusive, and constructive in all interactions. We're building this together.

## Getting Started

### Prerequisites

- Python 3.11+
- Git
- An Appwrite instance (cloud or self-hosted) and an NVIDIA NIM API key — see [README.md](README.md#self-hosting-setup)

### Local Development Setup

```bash
# Clone the repo
git clone https://github.com/clarity2cloud/open-source-smartrfp-thq-backend.git
cd open-source-smartrfp-thq-backend

# Create and activate a virtual environment
python -m venv venv
venv\Scripts\activate        # Windows
# source venv/bin/activate   # Mac / Linux

# Install dependencies
pip install -r requirements.txt

# Create .env from example
cp .env.example .env
# Edit .env with your credentials (NVIDIA API key, Appwrite, etc.)

# Start the server
python run.py

# Backend available at http://localhost:8000
# Swagger UI at http://localhost:8000/docs
```

> There is no `Dockerfile` or `docker-compose.yml` in this repository — run the server directly with Python as shown above.

## How to Contribute

### 1. Reporting Bugs

**Found a bug?** Please open a GitHub issue with:
- Clear description of the problem
- Steps to reproduce
- Expected vs actual behavior
- Your environment (Python version, OS)
- Stack trace if applicable

### 2. Suggesting Enhancements

Have an idea? Open a GitHub issue with:
- Clear description of the enhancement
- Why it would be useful
- Possible implementation approach (optional)

### 3. Submitting Code Changes

**For small fixes (typos, small bugs):**
1. Fork the repo
2. Create a branch: `git checkout -b fix/issue-description`
3. Make your changes with clear commits
4. Test locally
5. Submit a PR

**For larger features:**
1. Open an issue first to discuss the approach
2. Wait for feedback before starting work
3. Fork the repo
4. Create a feature branch: `git checkout -b feature/your-feature`
5. Implement with tests
6. Submit a PR with clear description

### 4. Code Style

We use:
- **Black** for formatting (line length: 100)
- **isort** for import sorting
- **MyPy** for type checking (strict mode)
- **Pylint** for linting
- **Flake8** for code quality

### 5. Commit Messages

Follow conventional commits:

```
type(scope): description

More detailed explanation if needed.

Fixes #123
```

Types: `feat`, `fix`, `docs`, `refactor`, `test`, `chore`, `perf`

## Areas We'd Love Help With

### High Priority
- Better LLM prompts for question extraction
- Performance optimizations for large documents
- Improved error handling and messages
- Test coverage

### Medium Priority
- Additional document formats (PPT, Excel, HTML)
- More export formats
- Better semantic search in RAG
- Monitoring and metrics

### Good for Beginners
- Documentation improvements
- Type hints
- Code comments
- Tests

---

Thank you for contributing! 🎉
