# Local schema and protected read cutover

The SQL and PGlite tests are the reference for this review snapshot. Start with `schema.sql` and the ordered files in `migrations/`. The schema-only snapshot supports regression against a second starting state. Neither path contains a data dump.

The protected read boundary is prepared by the ordinary migrations. `manual_migrations/20261123170100_client_read_boundary_cutover.sql` is an explicit manual cutover that revokes obsolete raw read grants. The adjacent manual migrations and rollbacks are retained for analysis and compatibility testing. Run those checks against an isolated test database. Applying the reviewed migration to an independently operated environment requires its own access, rollback and restoration validation.
