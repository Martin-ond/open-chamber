# Operations and known limitations

## Scheduling and limits

The deployed schedule uses Europe/Prague wall-clock slots: **07:15** full collection with PN content continuation, **13:15** and **19:15** short collection. The Worker maps wall-clock slots to UTC, persists one slot identity in a Durable Object, and observes an accepted dispatch. The GitHub workflow shares a concurrency group, rejects incomplete safety evidence and acquires the database lease before processing. The weekly GitHub watchdog is separate from the daily slots. The checked-in Worker configuration in this snapshot starts with empty triggers and disabled dispatch.

| Invocation budget | Full collect | Collect-lite |
|---|---:|---:|
| Processing plus cleanup | 660 s | 150 s |
| Cleanup reserve | 60 s | 60 s |
| Source request budget | 160 | 8 |
| Source response bytes | 64,000,000 | 2,000,000 |
| Active database response bytes | 32,000,000 | 4,000,000 |
| Separate database reconciliation reserve | 4,000,000 | 4,000,000 |

These are configured caps rather than measured resource usage. Per-stage reserves protect later stages. A short active write uses a bounded 10 s connection and 30 s read timeout. Source timeout and retries vary by source and stage.

## Observed production behaviour

This table uses sanitized summaries of completed runs on 9–10 December 2026. Runtime and counters refer to the bounded pipeline. The final row predates the latest invitation parser and cannot validate that version.

| Slot, Prague time | Outcome | Coverage and consumption |
|---|---|---|
| 9 Dec 13:15, short | Safe PARTIAL | 1/2 PN registers and 0/2 days verified; 5 source requests; 209 kB DB responses |
| 9 Dec 19:15, short | Safe PARTIAL | 1/2 PN registers and 0/2 days verified; 5 source requests; 208 kB DB responses |
| 10 Dec 07:15, full | Safe PARTIAL, feed complete | 5 changes emitted; 4/25 calendar days verified; 10 invitations selected, 0 processed; about 16.14 MB active DB responses |

The full run recorded 72 source transport attempts across its stages, 16 connection establishment timeouts, and 100 requests deferred by the host circuit. Those counts describe different measures than logical requests and phase budgets. Plenary collection was incomplete and PN content reached a stage response budget. The receipt recorded no uncertain write and the independent safety verdict passed. A red workflow conclusion can therefore coexist with a confirmed change feed and partial coverage.

## Recovery and review priorities

- Bulk inventories and RSS establish signals; the HTML PN registry and official publications determine evidence coverage. Bounded follow-up controls retry unresolved signals. Cached observations retain their verification scope.
- The source circuit limits repeated connection attempts on an unavailable host. An opportunistic probe after cooling may recover one priority request. Short slots preserve pending controls; they need not repeat every previously confirmed day or register.
- A partial source result preserves successful work. A potentially unacknowledged write, missing safety evidence or integrity violation is blocking. Completion of a sync stage is separate from coverage of every source.
- New invitation extraction reconciles structured calendar time and same-occurrence invitation evidence. Ambiguous source conflicts remain explicit; the calendar export suppresses an unresolved conflicting time and does not infer a final time from an agenda item. The next eligible full scheduled run is required to validate the correction in production.
- Remaining review questions are sustained hosted-runner connectivity, invitation queue throughput, verified coverage of nearby calendar days and final vote/procedure handoff. Historical completeness also depends on the staged PN document and interpretation queue.
