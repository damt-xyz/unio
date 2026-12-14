- Opt-in compression for save bodies (#42). Setting `UNIO_SAVE_COMPRESSION=zlib`
  opts in to smaller independent new checkpoints when useful, storing each
  qualifying body zlib-compressed only when that is strictly smaller. The
  default remains raw, existing saves stay unchanged, and all readers must be
  upgraded before enabling it.
