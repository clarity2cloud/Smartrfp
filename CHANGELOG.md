# Changelog

All notable changes to SmartRFP will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.0.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

---

## [Unreleased]

### Added
- **Open-Source Release** — Published under Apache License 2.0
- Complete RFP parsing and answer generation pipeline
- NVIDIA NIM LLM integration for question extraction and answer generation
- Prompt injection defense mechanisms
- RAG-based answer generation with semantic caching
- Multi-format export (PDF, DOCX, CSV, XLSX)
- Appwrite integration for database and file storage
- Qdrant vector database support for semantic search (optional)
- Local embedding service using sentence-transformers
- PDF text extraction with OCR fallback (PaddleOCR)
- DOCX/DOC parsing support
- Batch answer generation endpoint
- Organization-based multi-tenancy
- Role-based access control (Owner, Admin, Member, Contributor)
- JWT token authentication and refresh tokens
- Knowledge base document indexing and semantic search
- Compliance checking against requirements
- Reviewer comment workflow
- Dashboard with analytics and activity logs
- Email notifications via Resend API
- User invitation system
- File upload and storage in Appwrite
- Comprehensive API documentation (Swagger/OpenAPI)

### Changed
- Migrated from THQ.Digital proprietary infrastructure to open-source
- Updated documentation for self-hosting scenarios
- Made all database and LLM endpoints configurable via environment variables
- Simplified deployment without dependency on THQ infrastructure

### Fixed
- Generalized architecture documentation (removed internal domain references)
- Environment variable template now includes comprehensive comments for every setting

---

## [0.1.0] - 2024-06-26

### Added
- Initial internal THQ.Digital release
- Core RFP processing engine
- Basic RAG-based answer generation
- Question extraction from RFP documents
- Answer generation with confidence scoring
- PDF and DOCX document parsing
- Knowledge base upload and indexing
- Export functionality (DOCX, PDF)
- User authentication and organization management
- API REST endpoints for all core features

### Known Limitations
- LLM models were Modal-specific (thq-digital--*), not portable
- Database endpoints hardcoded to THQ infrastructure
- Documentation referenced internal domains
- No public deployment option

---

## Contributing

When adding new features, please:

1. Follow the existing code structure and naming conventions
2. Add tests for new functionality
3. Update this CHANGELOG.md in the "Unreleased" section
4. Update README.md if user-facing behavior changes
5. Update .env.example if new environment variables are added

---

## Version History

- **0.1.0** — Initial internal release (June 26, 2024)
- **Unreleased** — Open-source release (Apache License 2.0)

---

## Support

For issues, questions, or contributions, please refer to the project repository and documentation.
