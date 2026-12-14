- The plain output of `unio save usage` now adds remaining-room lines when the
  observation is known: free archive entries and bytes on one concise line, and
  the active save bytes on their own line. Values of 1 MiB or more keep floored
  MiB tenths beside the exact byte count, so a near-full archive is never
  rounded up; smaller values print as exact bytes, including the singular
  "1 byte", so a positive remainder never reads as "0.0 MiB", and entry counts
  use the singular "1 archive entry". A note states the figures describe the
  archive allowance, not free disk space or a guaranteed future save count;
  when the allowance is exhausted it says the archive limit is reached and
  existing saves are unchanged, without promising saves stay readable. Unknown,
  busy, unsafe or corrupt observations print no numeric estimate. JSON schema,
  fields, refusal exit codes and all previous lines are unchanged.
