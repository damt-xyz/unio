- The plain output of `unio save usage` now adds one remaining-room line when the
  observation is known: free archive entries and bytes (floored MiB tenths next
  to the exact byte count, so a nonzero remainder never reads as zero and a
  near-full archive is never rounded up), active save bytes, an
  archive-limits-only disclaimer (not free disk space or a guaranteed save
  count), and exhaustion wording that never implies saves fail; Unknown, busy,
  unsafe or corrupt observations print no numeric estimate. JSON schema, fields,
  refusal exit codes and all previous lines are unchanged.
