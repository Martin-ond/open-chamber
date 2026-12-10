# Foundation fixtures

Public PSP sources only; no application data or credentials.
HTML snapshots are parser inputs, not a claim of current PSP coverage.
Fixture hashes normalize line endings to LF for Windows/Linux Git compatibility;
raw response hashes preserve the originally fetched bytes.
`manifest.json` records source URL, capture time, transformation and SHA-256.
Snapshots retain the main content including pagination; site navigation is removed.
They must never be loaded into production as current observations.

The existing `../print145.html` is a real previously captured print history:
main document 145/0, collected proposals 145/3, guarantor statement 145/4,
individual written SD proposals and a September plenary action on a March case.
`../statement145.txt` and `../steno145.html` provide separate supporting evidence.
Their original capture predates this fixture set; no new capture timestamp is
invented for them. The manifest records them as reused snapshots.

`scope_cases.json` is entirely synthetic: invented IDs and lifecycle states
exercise the approved September boundary; they are not claims about real prints.
The publication adapter tests will simulate failed/truncated/shifted pages from
these snapshots. Fixtures test finite source scopes, never completeness of PSP.

Registry UNL fixtures are a UTF-8/LF conversion of a selected eight-case subset
from official tisky.zip, captured 2026-09-24; codebooks are complete, histories
and subsequent documents selected by those case IDs. registry-manifest.json
records the source ZIP hash and normalized hashes. This subset is NOT a full
registry. Original encoding is Windows-1250; escaped field values are retained.
