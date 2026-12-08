# M3-BOUNDED-REVIEW-CONTEXT-20261204

- `unio review-packet WORKER TASK --include-context` (engine op
  `review-packet-context`) now produces an opt-in context packet — material
  protocol 3: exactly the unchanged legacy protocol-2 payload plus a bounded,
  deterministic surrounding committed-source section, with the packet
  manifest binding the SHA-256 and byte length of exactly the supplied
  material (docs/development/REVIEW-CONTEXT.md, tools/review-context.py,
  tools/report-reviews.py, #18).
- Context packets are manual evidence only: `reviews-bind` refuses
  protocol-3 packets and they never confer native acceptance, while
  ordinary protocol 1/2 material, existing receipt freshness, review sets
  and approval are unchanged (tests/unio-review-context.py: 11/11 green
  offline against the installed engine).
