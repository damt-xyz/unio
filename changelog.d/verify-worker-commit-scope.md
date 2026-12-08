- Check the paths touched by introduced worker commits during verification,
  including changes a later commit reverses. Accepted base changes from a
  normal sync stay outside the worker's scope check.
- Run `unio verify` again before reviewing an implementation task whose earlier
  PASS did not include the new history check. Earlier receipts stay readable.
  Report-only tasks keep their existing validation rules.
