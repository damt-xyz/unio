### Fixed (M3-BOUNDED-REVIEW-CONTEXT-20261204, review-context fixture corrections)

- tests/unio-review-context.py: attach test uses fresh reviewer IDs (duplicate agents.conf keys never
  reached the report provider), adder/secretor printf newlines stay encoded so worker commands keep one
  config line, and the huge case asserts the unchanged legacy 300000-byte default-packet refusal.
