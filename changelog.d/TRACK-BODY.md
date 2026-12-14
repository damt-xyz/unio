- `unio track preview` fix (TRACK-BODY): the plain-text action no longer
  says "add/replace a Unio status comment", which was misleading because
  marker freshness is compared against the issue body only - posting a
  comment never makes the next preview current. The action now names the
  required edit in the issue description: append the proposed marker line
  on its own line preserving all existing text when absent, replace only
  the single owned marker line when stale, and no edit and no call to
  action when current. The exact copyable marker line is printed
  separately, the suggested human-readable comment is labeled optional and
  informational with the note that a comment alone never updates the
  issue description, and neither the previous marker line nor any other
  body content is copied into the human output. JSON keeps the established
  schema, fields and action values and adds an additive
  `marker.destination` field naming the issue description as the edit
  destination, with no remote body output. The helper description, the
  installer help line and docs/TRACKING.md are aligned with the behavior,
  and tests cover absent/stale/current instructions plus operator-copy
  round trips against fixture issue bodies.
