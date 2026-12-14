- First opt-in independently compressed checkpoints for #42, inside the
  embedded SAVES_PY helper in `unio-install.sh`:
  - `UNIO_SAVE_COMPRESSION=zlib` is the only opt-in. Unset, empty and `off`
    keep schema 1 and raw bytes on every new capture (manual and the common
    publish path); any other nonempty value is refused clearly before locks,
    store effects or any prior recovery data is touched.
  - Each unique body of at least 4096 bytes is tried at zlib level 1 and
    stored compressed only when strictly smaller even after its manifest
    entry. Bodies keep the digest of the original bytes; entry byte lengths,
    content hashes, Git OIDs and the logical 4 MiB body / 32 MiB pool+bundle
    bounds stay on original bytes. Context and the Git bundle remain raw, and
    the v1 create path stays byte compatible.
  - Schema 2 is used only when some body is actually compressed, adds exactly
    one top-level `zlib_bytes` map of original digest -> actual compressed
    byte length, and falls back to raw before writing pooled bodies whenever
    the compressed manifest would exceed the 1 MiB cap.
  - Reading, inspecting, usage, retention, archive and restore accept mixed
    v1 and v2 saves regardless of the current writer option; no migration,
    pruning, shared files, hard links or retention/lock changes.
  - Schema 2 validation is strict (bool is never an int, unknown digests,
    empty maps, non-smaller or small-body members all refuse). Deep loads
    decode at most the declared original length + 1 byte per body, demand
    exact EOF with no trailing or concatenated members, and recheck exact
    length, sha256 and original Git identities. Store accounting (metadata
    only and deep) is actual bytes including compressed members, manifest,
    context and bundle; metadata-only paths never read bodies.
  - Added one terse help line for the new variable and bounded offline
    regression coverage in `tests/unio-save-performance.py` (installed CLI
    v2 create/restore, untouched raw/incompressible bodies, mixed v1/v2 reads
    with opt-in off, exact usage, and invalid/damaged/truncated/trailing
    compressed evidence).
