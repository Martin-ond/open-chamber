# Architecture and local development

## Data flow

1. The scraper reads official ZIP exports, the Chamber's bill RSS and HTML registers, calendar and programme pages, parliamentary documents, transcripts and vote results. Sources include the [Chamber of Deputies](https://www.psp.cz/), the [Senate](https://www.senat.cz/) and their [open-data portal](https://www.psp.cz/sqw/hp.sqw?k=1300).
2. The collection stages establish what was checked, preserve evidence and create work for existing document processing. Official RSS and bulk exports can help prioritize checks. A preliminary observation has a distinct status until it is confirmed.
3. Document processing keeps source links and version hashes, extracts text, and applies the maintained thematic rules. The scheduler uses a full collection pass and shorter continuation passes. Interrupted work can resume from confirmed checkpoints.
4. The workspace reads authenticated Supabase projections. It provides briefing, changes, bills, amendments, calendar, search and a browser-local watchlist. The production static site is shipped through Vercel. A Cloudflare Worker dispatches the existing GitHub Actions schedule.

## Repository layout

| Path | Contents |
| --- | --- |
| `app/` | Static frontend, authenticated read adapters and legislative views |
| `scraper/` | Collection, source validation, document processing and orchestration |
| `config/` | Thematic rules and versioned configuration |
| `supabase/` | Schema, migrations and protected read projections |
| `cloudflare/foundation-trigger/` | Scheduler code |
| `tests/` | Local fixtures, parser regressions, browser and database checks |

## Configuration and safe development

- The fixture workspace binds to `127.0.0.1`, installs a synthetic application session and restricts network connections to its own origin. Build it as described in the [README](../README.md).
- Inspect the collection plan offline with `python scraper/run_sync.py --mode collect` or `--mode collect-lite`. The unmodified command is a dry run. The separate `--apply` flag performs production-capable operations and belongs only in an explicitly authorized environment.
- Use a separate local database for write-path development. `.env.example` describes settings. This review build uses a blank same-origin browser configuration; it works with the documented fixture server without secrets. The app expects an authenticated read projection and allowlist in a separately configured installation.
- The Vercel artifact contains an explicit allowlist of static application files. The reference Worker keeps its Durable Object and dispatch logic, with a placeholder GitHub destination and disabled triggers. Hosted operations require separately configuring and approving an independent destination, database and credential scope. The open review repository can leave all operational jobs disabled while running ordinary CI.
- PDF and DOCX parsing use Python tools. On Linux, run `bash scripts/ensure-document-tools.sh` when testing container-style conversion and OCR. The standard test workflow installs the required tools and runs offline fixtures.
- Some source snapshots in tests contain official legislative text. Keep provenance when updating them. Prefer a minimized excerpt or synthetic data for new fixtures when that can exercise the same behavior.
- The code and the general regression tests for historical recovery are available for review. Exact replays of past production campaigns need privately held receipts and sealed activation inputs. Those inputs and their replay-only tests are outside this review snapshot.
