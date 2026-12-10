# Data model, storage and security

## Entities and evidence

`psp_cases` identifies Chamber cases by electoral period and print number. `psp_amendments` and `psp_documents` refer to cases. `psp_document_versions` preserves version identity, content hashes and extraction state. Source references attach evidence to entities and versions. `psp_parliamentary_events` and their case links attach official decisions to proposals independently of the change feed. The calendar uses `events` and `agenda_items`; a confirmed programme position may link to a legislative print. Separate coverage relations record what a source proved rather than inferring it from a stored event count.

The Foundation queue stores durable processing identities and confirmed progress. Source observations, canonical changes, a procedural result and authored interpretation have different evidence requirements. RSS and bulk inventories are prioritization inputs. An individual PN enters canonical evidence only when the relevant authoritative evidence supports its identity and source.

## Document and thematic processing

Collection supports official HTML, PDF and DOCX. PDF text and structured DOCX extraction are cached by content or source identity, with bounded OCR for scanned pages. An explicit verified invitation time takes precedence over programme timing when sources agree; ambiguous conflicts remain visible. Canonical versions and citations remain distinguishable from publicly observed metadata. PN readings use the existing deterministic content and legal-structure processing, with explicit partial and unavailable states.

The existing general thematic taxonomy contains **50 configured rules and 49 distinct topics**. The frontend groups them into 11 navigational areas. The backend evaluates applicable evidence and its freshness. Direct content relevance, linked legislative context and exact title/programme subjects remain distinct internally. Document-derived results are bound to their source version, and unknown relevance remains distinct from an assessed negative. The UI displays topic evidence where available.

## Observed storage snapshot

Read-only aggregate measurement on 10 December 2026:

| Metric | Measurement |
|---|---:|
| PostgreSQL database size | 331,213,971 bytes |
| Public-schema tables and materialized relations, including indexes and TOAST | 295,075,840 bytes |
| Storage-schema relation footprint | 352,256 bytes |
| Storage object catalogue rows | 0 |
| Foundation cases | 372 |
| Canonical amendment records | 1,110 |
| Document versions | 1,953 |
| Calendar events | 491 |
| Agenda items | 1,734 |

Database size includes PostgreSQL overhead; the Storage-schema figure is database metadata rather than object-store byte usage. Counts include historical rows. The application preserves version and evidence history. The runtime prunes source cache entries older than 45 days, shrinks the cached source body set at 100 MB, and clears parsed cache at 40 MB. Workflow diagnostic and backup artifacts have job-specific retention settings. Provider backup retention and long-term archival policy are unverified and excluded from these figures.

## Trust boundaries and integrity

- The browser uses authenticated read projections and allowlist checks. The service credential belongs only in trusted jobs. Schema and migration files show RLS, explicit grants, view filtering and write RPC contracts.
- The production lease serializes writers. Fencing and CAS prevent a stale owner from advancing a verified version. HOLD preserves records under protection. STOP rejects unresolved safety evidence, integrity faults and uncertain writes. Durable write confirmations and checkpoints distinguish a partial source observation from a completed commit.
- Backup/restore tools support verification and dependency-ordered recovery in an isolated database. Historical examples are retained where regression tests depend on their contracts; snapshot identifiers do not authorize a production operation.
- The shared copy has no hosted database configuration. Its Python runner rejects hosted database URLs supplied through its environment. Its Worker has disabled dispatch and no bound cron. Credential-bearing workflow jobs are gated by an explicit independent-installation variable; the regular sync also checks the configured installation repository ID. The Vercel configuration disables Git auto-deployment.

For reproducible schema verification, see the PGlite commands in the [README](../README.md). Use only a separate local database for write-path experiments.
