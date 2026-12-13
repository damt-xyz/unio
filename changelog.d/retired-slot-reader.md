- Native `read_slot_meta` and managed `count_active_slots` now treat a slot at
  zero remaining links as absent only when its exact original path vanished,
  and refuse honestly when a replacement occupies that path; real multi-link,
  malformed, symlink and non-regular state still refuses.
