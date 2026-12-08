### Fixed
- Live check-in replies: a streamed marker-only or punctuation/formatting-only chunk no longer counts as a useful reply. The bounded wait keeps running for substantive status text after the per-request marker; only then is the reply `observed`, and a deadline that expires with only the marker stays Unknown. Custom `--file` check-in output stays unconfirmed activity.
