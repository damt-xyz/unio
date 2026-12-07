# M3-BOUNDED-REVIEW-CONTEXT-20261204

- Review material protocol 2 now binds a bounded, deterministic surrounding
  committed-source context for each changed hunk into the hashed material;
  receipts keep schema 2 / protocol 2 and all currentness contracts
  (docs/development/REVIEW-CONTEXT.md, tools/review-context.py, #18).
- Context blocks read the snapshot's already observed candidate Git SHA (no
  repeated HEAD reads); the offline suite tests/unio-review-context.py runs
  7/7 green against the installed engine.
