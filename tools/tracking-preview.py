#!/usr/bin/env python3
# Unio — Copyright (C) 2026 damt.xyz and contributors
# SPDX-License-Identifier: AGPL-3.0-only; see LICENSE and NOTICE.
"""Read-only GitHub issue tracking preview (issue #30, first slice).

`unio track preview --repo OWNER/REPO --release TAG --issue NUMBER
[--gate-revision FULL_SHA --passed N --total N] [--json]` answers one
operator question without changing anything: what would a lightweight Unio
status update for an existing GitHub issue say right now. It is an
observation only. It never posts, edits, merges or publishes anything, it
never closes an issue, it never suggests completion from a passing gate
alone, and it never applies the suggested comment itself.

The preview resolves three read-only facts with the GitHub CLI:
the published release for the exact tag (drafts are refused), the exact
tag commit via the fully qualified `refs/tags/<tag>` endpoint with the
raw-sha media type (a same-named branch cannot shadow the tag), and the
current issue (closed issues and pull requests are refused). Every call is
`gh api` with an explicit github.com hostname and an explicit GET method,
run through an argument array with stdin closed and interactive prompts
disabled (`GH_PROMPT_DISABLED`; no interactive auth, no secrets are
passed, printed or stored). stdout is read streaming under a hard byte
bound, so an unbounded response is refused without being buffered whole,
stderr is discarded, and the time limit holds even when no bytes arrive.
Anything unavailable, timed out, unbounded or malformed - including
deeply nested JSON - is refused without a traceback; gh error output is
never echoed.

Gate check counts are independent operator-supplied numbers. They are
never treated as native proof: without them the gate status is reported as
unknown, never guessed, and with them the status is exactly `partial` or
`all-passed` as reported. A supplied --gate-revision must equal the exact
tag commit resolved from the published release, or the preview refuses.

The suggested update is two distinct things. The required edit is the one
owned marker line (`<!-- unio:tracking v1 ... -->`) in the issue
description: the operator is told to append it on its own line when absent
or to replace only that owned line when stale, and the exact copyable
line is printed separately. The suggested human-readable comment is
optional and informational; a comment alone never updates the issue
description. Contributors' text is respected: only Unio's own status
marker line in the issue body is parsed and compared for the no-op
decision - against the issue body only, because posting a comment never
updates that body - missing or unreadable or duplicated markers are
refused as ambiguous, and no remote body text, previous marker text,
account id, path, URL or authentication data is ever copied into the human
output. The plain preview is the first slice of issue #30 and stays
exactly as it is, including its GETs, its output and the manual body
marker; nothing below changes it.

The optional, explicitly confirmed status-comment workflow is the second
part of issue #30. `unio track preview --comment ...` and `unio track
apply --comment ... --confirm DIGEST --receipt PATH` manage exactly one
status comment on the issue: its unique first line is exactly
`<!-- unio:status-comment v1 -->` - distinct from the legacy issue-body
marker - followed by a deterministic body built only from the validated
release, commit, issue number and the explicitly operator-reported counts
(unknown when absent). Comment mode reads the same three facts plus the
authenticated `user` and one page of the issue's comments (per_page=100);
it validates the canonical issue.repository_url, the positive integer
issue and user ids and the exact issue number to avoid redirects, and
every listed comment must carry the canonical issue url of the target
issue, a unique positive id, an author id, a text body and an updated_at
timestamp. It refuses comment-count mismatches, one hundred comments or
more, duplicated markers, managed comments that belong to another author,
canonical-looking marked bodies naming a different issue or repository,
and malformed or noncanonical bodies (including added prose), and never
touches the issue description, unrelated comments or any contributor
prose.

Preview computes a plan digest (sha256) binding the target repository, the
issue identity, the actor, the issue's updated_at and body digest, the
immutable release (its positive id and published_at included, so a
recreated release invalidates any prior confirmation), the tag commit, the
reported counts, the previous managed comment's id, updated_at, body and
version (or its absence) and the exact proposed bytes. It writes nothing
and shows the destination, the action
(add when absent, replace when stale, none when current), the exact
generated comment and the confirmation digest. Apply fetches the same
facts fresh, recomputes the plan and refuses before any mutation when
`--confirm` does not equal the full 64 lowercase hex digest of the same
inputs and current state; `--receipt` must be a new private local JSONL
file (exclusive 0600 create, verified as an ordinary 0600 file, synced).
After the pending line is recorded,
apply performs at most one confirmed gh api POST or PATCH with a JSON
stdin containing only the body, never retries, verifies the returned id,
author, issue URL and exact body, and appends a synced terminal line:
applied, unchanged (action none; no remote write) or unknown (any
uncertain remote outcome - bad reply, transport or post-write persistence
failure - which always prints Unknown, demands a manual recheck and is
never replayed). No
account ids, raw upstream output, previous prose, paths or credentials
appear in any printed output or receipt, and no cross-machine update is
ever claimed atomic.

The project tracking mode (issue #30) is one small explicit configuration.
`unio track mode [off|lightweight|standard|full] [--repo OWNER/REPO]
[--json]` shows the normalized mode, the configured destination (or
null), whether the project is configured at all, and the concrete
workflow checklist and limitations of the current level; without a
positional mode it only shows and writes nothing. The first non-off
level requires an explicit --repo destination, changing between non-off
levels reuses the configured destination (a different explicit one is
refused), and an explicit off clears the destination. The only persisted
state is the strict schema coord/tracking.json, exactly
{"schema_version":1,"mode":"...","repo":null or "OWNER/REPO"}, written
only by that explicit command and replaced atomically. A missing file
means unconfigured: the local default is off, nothing is ever tracked
automatically at any level, and the one-shot preview and apply above keep
their original unconfigured behavior inside and outside any project.
Once configured, off blocks every remote track operation and a non-off
mode permits only its exact destination - enforced before any gh request.
An unreadable, oversized, symlinked or malformed configuration (including
duplicated keys) is refused and never silently treated as unconfigured.
The complementary project work commands ('unio track work preview ACTION
[OPTIONS] [--json]' and 'unio track work apply ACTION [OPTIONS] --confirm
SHA256 --receipt PATH [--json]') require this configuration and take
their repository only from it, never from the command line. Lightweight
permits the status work action; standard additionally the issue, draft,
label and milestone work actions; full additionally board and the
blocker, review, handoff and decision comments. Every work action runs
only after its matching explicit confirmation - one preview, one
confirmed apply - with no background sync, no automatic writes and no
guarantees; nothing is ever closed, merged, deleted, published or
granted, and operations outside the listed work actions stay manual.
Unconfigured keeps the one-shot release preview and apply above available
while project work is unavailable. The shell wrapper
resolves the project root itself with find_root and passes it internally
('-' when no project surrounds the caller); this helper never guesses a
root from the working directory and offers no root option.

This module is embedded into the standalone installer by
tools/embed-tracking-preview.py.
"""
import hashlib
import json
import os
import re
import selectors
import stat
import subprocess
import sys
import tempfile
import time

SCHEMA_VERSION = 1
MAX_ARGV = 32
USAGE = ("usage: unio track preview --repo OWNER/REPO --release TAG --issue NUMBER "
         "[--gate-revision FULL_SHA --passed N --total N] [--json]")
USAGE_COMMENT = ("usage: unio track preview --comment --repo OWNER/REPO --release TAG "
                 "--issue NUMBER [--gate-revision FULL_SHA --passed N --total N] [--json]")
USAGE_APPLY = ("usage: unio track apply --comment --repo OWNER/REPO --release TAG "
               "--issue NUMBER [--gate-revision FULL_SHA --passed N --total N] "
               "--confirm SHA256 --receipt PATH [--json]")
USAGE_MODE = ("usage: unio track mode [off|lightweight|standard|full] "
              "[--repo OWNER/REPO] [--json]")
USAGE_INTERNAL = ("usage: unio track <preview|apply|mode> <project-root|-> [options]; "
                  "the root is passed internally by the unio wrapper ('-' means "
                  "no surrounding project) and is never chosen by an option")
TRACK_MODES = ("off", "lightweight", "standard", "full")
TRACKING_DIRNAME = "coord"
TRACKING_FILENAME = "tracking.json"
MAX_TRACKING_BYTES = 4096
MIN_TIMEOUT = 1
MAX_TIMEOUT = 600
TIMEOUT_ENV = "UNIO_TRACK_TIMEOUT"
MAX_RESPONSE_BYTES = 1 << 20
CHUNK_BYTES = 65536
JSON_ACCEPT = "application/vnd.github+json"
SHA_ACCEPT = "application/vnd.github.sha"
MAX_BODY_CHARS = 65536
MAX_COUNT_DIGITS = 7
GH_HOSTNAME = "github.com"
GH_TIMEOUT_DEFAULT = 30
API_BASE = "https://api.github.com/repos/"
MAX_COMMENTS = 100
MAX_RECEIPT_PATH = 4096
UNKNOWN_OUTCOME = ("Unknown: the status-comment write outcome could not be verified; "
                   "recheck the issue's comments manually and never replay this apply")
FULL_SHA = re.compile(r"(?:[0-9a-f]{40}|[0-9a-f]{64})")
REPO_PART = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,98}")
ISSUE_NUMBER = re.compile(r"[1-9][0-9]{0,9}")
COUNT = re.compile(r"[0-9]{1,%d}" % MAX_COUNT_DIGITS)
TAG_CHARS = re.compile(r"[A-Za-z0-9_.\-/]+")
TAG_FORBIDDEN = ("~", "^", ":", "?", "*", "[", "]", "\\", "@{", "..")
# Unio's owned status marker: exactly one full line, strict fields. Any other
# line carrying the marker signature is an ambiguous marker and is refused.
MARKER_SIGNATURE = "<!-- unio:tracking"
MARKER_LINE = re.compile(r"^[ \t]*<!-- unio:tracking v1 (.*) -->[ \t]*$")
MARKER_FIELDS = re.compile(
    r"^release=(\S+) revision=([0-9a-f]{40}|[0-9a-f]{64}) "
    r"checks=(unknown|[0-9]{1,7}/[0-9]{1,7})$")
AMBIGUOUS = ("the issue carries an unreadable Unio tracking marker; ambiguous "
             "markers are refused")
# The managed status comment (issue #30, comment workflow): the marker is the
# exact unique first line and the rest is one deterministic template.
STATUS_MARKER = "<!-- unio:status-comment v1 -->"
STATUS_SIGNATURE = "<!-- unio:status-comment"
PLAN_HEX = re.compile(r"[0-9a-f]{64}")
COMMENT_NONCANONICAL = ("the Unio status comment on this issue is malformed or "
                        "noncanonical; it is never touched")
PENDING = (
    "nothing is posted, edited, merged or published by this preview; applying "
    "any suggested body marker edit or comment is always a human action",
    "the issue is never closed here and a passing gate alone never implies "
    "completion or readiness",
    "operator-supplied gate counts are never treated as native proof; no gate "
    "is re-run or verified by this preview",
    "release, tag commit and issue freshness are not re-verified beyond this "
    "one read-only pass",
)


class TrackingError(Exception):
    """Refusal: unsafe, ambiguous, mismatched or unavailable preview input."""


class UsageError(Exception):
    """Invalid command line."""


class UnknownOutcome(TrackingError):
    """A comment write whose remote outcome could not be verified."""


def gh_timeout():
    """Whole-second gh time limit; UNIO_TRACK_TIMEOUT overrides the default."""
    raw = os.environ.get(TIMEOUT_ENV)
    if raw is None:
        return GH_TIMEOUT_DEFAULT
    if not COUNT.fullmatch(raw):
        raise TrackingError(
            f"{TIMEOUT_ENV} must be a whole number of seconds ({MIN_TIMEOUT}-{MAX_TIMEOUT})")
    value = int(raw)
    if not MIN_TIMEOUT <= value <= MAX_TIMEOUT:
        raise TrackingError(
            f"{TIMEOUT_ENV} must be a whole number of seconds ({MIN_TIMEOUT}-{MAX_TIMEOUT})")
    return value


def parse_args(sub, options):
    """Strict option parsing; every missing or invalid option is refused
    here, before any gh request. The plain preview path is unchanged."""
    if len(options) > MAX_ARGV:
        raise UsageError(f"too many arguments (bound: {MAX_ARGV})")
    if sub not in ("preview", "apply"):
        raise UsageError(USAGE)
    values = {"--repo": None, "--release": None, "--issue": None,
              "--gate-revision": None, "--passed": None, "--total": None,
              "--confirm": None, "--receipt": None}
    comment = False
    seen_comment = False
    as_json = False
    seen_json = False
    i = 0
    while i < len(options):
        arg = options[i]
        if arg == "--comment":
            if seen_comment:
                raise UsageError("duplicate option '--comment'")
            seen_comment = True
            comment = True
            i += 1
            continue
        if arg == "--json":
            if seen_json:
                raise UsageError("duplicate option '--json'")
            seen_json = True
            as_json = True
            i += 1
            continue
        if arg in values:
            if values[arg] is not None:
                raise UsageError(f"duplicate option '{arg}'")
            if i + 1 >= len(options):
                raise UsageError(f"missing value for '{arg}'")
            values[arg] = options[i + 1]
            i += 2
            continue
        raise UsageError(f"unknown argument '{arg}'")
    if values["--repo"] is None or values["--release"] is None or values["--issue"] is None:
        if sub == "apply":
            raise UsageError(USAGE_APPLY)
        raise UsageError(USAGE_COMMENT if comment else USAGE)
    gate_names = ("--gate-revision", "--passed", "--total")
    gate_values = [values[name] for name in gate_names]
    supplied = [name for name, value in zip(gate_names, gate_values) if value is not None]
    if supplied and len(supplied) != 3:
        listed = ", ".join(supplied)
        raise UsageError(
            f"the gate options --gate-revision, --passed and --total must be supplied "
            f"together (got only: {listed})")
    gate = tuple(gate_values) if supplied else (None, None, None)
    if sub == "apply":
        if not comment:
            raise UsageError("unio track apply works only with --comment; the "
                             "status-comment workflow is the only apply mode")
        if values["--confirm"] is None or values["--receipt"] is None:
            raise UsageError(USAGE_APPLY)
    elif values["--confirm"] is not None or values["--receipt"] is not None:
        bad = "--confirm" if values["--confirm"] is not None else "--receipt"
        raise UsageError(f"'{bad}' is only valid with 'unio track apply --comment'")
    return {"sub": sub, "comment": comment, "repo": values["--repo"],
            "release": values["--release"], "issue": values["--issue"],
            "gate": gate, "json": as_json,
            "confirm": values["--confirm"], "receipt": values["--receipt"]}


def validate_repo(repo):
    if not isinstance(repo, str) or "/" not in repo:
        raise TrackingError("--repo must be exactly OWNER/REPO")
    owner, _, name = repo.partition("/")
    for part, label in ((owner, "owner"), (name, "repository")):
        if not isinstance(part, str) or not REPO_PART.fullmatch(part) \
                or part.endswith(".") or part.endswith(".git"):
            raise TrackingError(f"--repo {label} part is invalid (allowed: letters, digits, "
                                "'.', '_' and '-', not ending in '.' or '.git')")
    return repo


def validate_tag(tag):
    if not isinstance(tag, str) or not 1 <= len(tag) <= 128:
        raise TrackingError("--release must be a non-empty tag of at most 128 characters")
    if not TAG_CHARS.fullmatch(tag):
        raise TrackingError(f"--release tag '{tag}' contains characters outside a safe "
                            "git tag name (letters, digits, '.', '_', '-', '/')")
    if tag.startswith(("/", ".")) or tag.endswith(("/", ".", ".lock")) \
            or any(part in tag for part in TAG_FORBIDDEN):
        raise TrackingError(f"--release tag '{tag}' is not a safe git tag name")
    for part in tag.split("/"):
        if not part or part.startswith(".") or part.endswith(".lock"):
            raise TrackingError(f"--release tag '{tag}' is not a safe git tag name")
    return tag


def validate_issue_number(value):
    if not isinstance(value, str) or not ISSUE_NUMBER.fullmatch(value):
        raise TrackingError("--issue must be one positive issue number (no '#', no sign)")
    return int(value)


def validate_sha(sha):
    if not isinstance(sha, str) or not FULL_SHA.fullmatch(sha):
        raise TrackingError("--gate-revision must be one exact full lowercase hex "
                            "commit id (40 or 64 characters)")
    return sha


def parse_count(name, value):
    if not isinstance(value, str) or not COUNT.fullmatch(value) \
            or (len(value) > 1 and value[0] == "0"):
        raise TrackingError(f"--{name} must be a plain decimal count (no sign, "
                            f"no leading zero, at most {MAX_COUNT_DIGITS} digits)")
    return int(value)


def validate_gate(gate):
    """Return (sha, passed, total) or (None, None, None); refuse invalid numbers."""
    gate_sha, passed_raw, total_raw = gate
    if gate_sha is None:
        return None, None, None
    gate_sha = validate_sha(gate_sha)
    passed = parse_count("passed", passed_raw)
    total = parse_count("total", total_raw)
    if total < 1:
        raise TrackingError("--total must be at least 1 (a gate with zero checks is meaningless)")
    if passed > total:
        raise TrackingError(f"--passed {passed} exceeds --total {total}; counts never "
                            "report more checks passing than exist")
    return gate_sha, passed, total


# ---- project tracking mode (issue #30): one small explicit config ----


def valid_repo_name(repo):
    """True only for a well-formed OWNER/REPO destination."""
    if not isinstance(repo, str) or "/" not in repo:
        return False
    owner, _, name = repo.partition("/")
    for part in (owner, name):
        if not REPO_PART.fullmatch(part) or part.endswith(".") \
                or part.endswith(".git"):
            return False
    return True


def tracking_config_path(root):
    return os.path.join(root, TRACKING_DIRNAME, TRACKING_FILENAME)


def read_tracking_config(root):
    """Return (mode, repo) from coord/tracking.json, or None when the file
    is absent (unconfigured). Every other anomaly - unreadable, oversized,
    symlinked, duplicated or malformed - is a refusal; a broken
    configuration never silently falls back to unconfigured."""
    path = tracking_config_path(root)
    coord = os.path.dirname(path)
    try:
        coord_st = os.lstat(coord)
    except OSError:
        raise TrackingError(
            "the coordination directory is unavailable; the tracking "
            "configuration could not be read") from None
    if stat.S_ISLNK(coord_st.st_mode) or not stat.S_ISDIR(coord_st.st_mode):
        raise TrackingError(
            "the coordination directory is not an ordinary directory; the "
            "tracking configuration is refused")
    try:
        st = os.lstat(path)
    except FileNotFoundError:
        return None
    except OSError:
        raise TrackingError(
            "the tracking configuration could not be examined; refusing "
            "rather than treating it as unconfigured") from None
    if stat.S_ISLNK(st.st_mode):
        raise TrackingError(
            "the tracking configuration is a symlink; symlinks are refused")
    if not stat.S_ISREG(st.st_mode):
        raise TrackingError(
            "the tracking configuration is not an ordinary file; refused")
    if st.st_size > MAX_TRACKING_BYTES:
        raise TrackingError(
            f"the tracking configuration exceeds {MAX_TRACKING_BYTES} "
            "bytes; refused as malformed")
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    except OSError:
        raise TrackingError(
            "the tracking configuration could not be opened; refusing "
            "rather than treating it as unconfigured") from None
    chunks = []
    try:
        remaining = MAX_TRACKING_BYTES + 1
        while True:
            chunk = os.read(fd, 8192)
            if not chunk:
                break
            remaining -= len(chunk)
            if remaining < 0:
                raise TrackingError(
                    f"the tracking configuration exceeds {MAX_TRACKING_BYTES} "
                    "bytes; refused as malformed")
            chunks.append(chunk)
    except OSError:
        raise TrackingError(
            "the tracking configuration could not be read; refusing "
            "rather than treating it as unconfigured") from None
    finally:
        try:
            os.close(fd)
        except OSError:
            pass
    try:
        text = b"".join(chunks).decode("utf-8")
    except UnicodeDecodeError:
        raise TrackingError(
            "the tracking configuration is not valid UTF-8; refused as "
            "malformed") from None

    def pairs(items):
        doc = {}
        for key, value in items:
            if key in doc:
                raise TrackingError(
                    f"the tracking configuration duplicates the key '{key}'; "
                    "refused as malformed")
            doc[key] = value
        return doc

    def constant(name):
        raise TrackingError(
            f"the tracking configuration contains the invalid constant "
            f"'{name}'; refused as malformed")

    try:
        doc = json.loads(text, object_pairs_hook=pairs, parse_constant=constant)
    except TrackingError:
        raise
    except ValueError:
        raise TrackingError(
            "the tracking configuration is not valid JSON; refused as "
            "malformed") from None
    if not isinstance(doc, dict):
        raise TrackingError("the tracking configuration must be one JSON object")
    if set(doc) != {"schema_version", "mode", "repo"}:
        raise TrackingError(
            "the tracking configuration must contain exactly the keys "
            "schema_version, mode and repo")
    version = doc["schema_version"]
    if isinstance(version, bool) or not isinstance(version, int) \
            or version != SCHEMA_VERSION:
        raise TrackingError(
            "the tracking configuration schema_version must be the integer 1")
    mode = doc["mode"]
    if not isinstance(mode, str) or mode not in TRACK_MODES:
        raise TrackingError(
            "the tracking configuration mode must be one of: "
            + ", ".join(TRACK_MODES))
    repo = doc["repo"]
    if repo is not None and not valid_repo_name(repo):
        raise TrackingError(
            "the tracking configuration repo must be null or exactly OWNER/REPO")
    if mode == "off" and repo is not None:
        raise TrackingError(
            "the tracking configuration mode 'off' must carry a null repo; "
            "an explicit off clears the destination")
    if mode != "off" and repo is None:
        raise TrackingError(
            "the tracking configuration carries the non-off mode "
            f"'{mode}' without a destination repo; refused as malformed")
    return mode, repo


def write_tracking_config(root, mode, repo):
    """Atomically replace coord/tracking.json with the strict schema; the
    caller has already validated mode and repo. Nothing else is touched
    and no symlink is followed or replaced."""
    path = tracking_config_path(root)
    coord = os.path.dirname(path)
    try:
        coord_st = os.lstat(coord)
    except OSError:
        raise TrackingError(
            "the coordination directory is unavailable; the tracking mode "
            "was not written") from None
    if stat.S_ISLNK(coord_st.st_mode) or not stat.S_ISDIR(coord_st.st_mode):
        raise TrackingError(
            "the coordination directory is not an ordinary directory; the "
            "tracking mode was not written")
    try:
        st = os.lstat(path)
    except FileNotFoundError:
        pass
    except OSError:
        raise TrackingError(
            "the existing tracking configuration could not be examined; "
            "the tracking mode was not written") from None
    else:
        if stat.S_ISLNK(st.st_mode):
            raise TrackingError(
                "the tracking configuration is a symlink; the tracking "
                "mode was not written")
        if not stat.S_ISREG(st.st_mode):
            raise TrackingError(
                "the tracking configuration is not an ordinary file; the "
                "tracking mode was not written")
    payload = (json.dumps({"schema_version": SCHEMA_VERSION, "mode": mode,
                           "repo": repo}, ensure_ascii=True, sort_keys=True)
               + "\n").encode("utf-8")
    tmp_fd = None
    tmp_path = None
    try:
        tmp_fd, tmp_path = tempfile.mkstemp(dir=coord, prefix=".tracking.json.",
                                            suffix=".tmp")
        view = memoryview(payload)
        while view:
            written = os.write(tmp_fd, view)
            if written <= 0:
                raise OSError("the tracking configuration write made no progress")
            view = view[written:]
        os.fsync(tmp_fd)
        os.fchmod(tmp_fd, 0o600)
        os.close(tmp_fd)
        tmp_fd = None
        os.replace(tmp_path, path)
        tmp_path = None
    except OSError:
        raise TrackingError(
            "the tracking configuration could not be written; the tracking "
            "mode was not changed") from None
    finally:
        if tmp_fd is not None:
            try:
                os.close(tmp_fd)
            except OSError:
                pass
        if tmp_path is not None:
            try:
                os.unlink(tmp_path)
            except OSError:
                pass
    try:
        dir_fd = os.open(coord, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(dir_fd)
        finally:
            os.close(dir_fd)
    except OSError:
        pass


def parse_mode_args(options):
    """Strict parsing for 'unio track mode': at most one positional mode
    word plus optional --repo and --json; everything else is refused."""
    if len(options) > MAX_ARGV:
        raise UsageError(f"too many arguments (bound: {MAX_ARGV})")
    level = None
    repo = None
    seen_repo = False
    as_json = False
    seen_json = False
    i = 0
    while i < len(options):
        arg = options[i]
        if arg in TRACK_MODES:
            if level is not None:
                raise UsageError(
                    f"the mode was given twice ('{level}' and '{arg}')")
            level = arg
            i += 1
            continue
        if arg == "--repo":
            if seen_repo:
                raise UsageError("duplicate option '--repo'")
            if i + 1 >= len(options):
                raise UsageError("missing value for '--repo'")
            repo = options[i + 1]
            seen_repo = True
            i += 2
            continue
        if arg == "--json":
            if seen_json:
                raise UsageError("duplicate option '--json'")
            seen_json = True
            as_json = True
            i += 1
            continue
        raise UsageError(f"unknown argument '{arg}'")
    return {"level": level, "repo": repo, "json": as_json}


def mode_guidance(mode, repo, configured):
    """The short practical next steps, the concrete available project
    work actions and the limitations of one level. Every work action is
    one 'unio track work preview' plus its matching explicitly confirmed
    apply; nothing runs in the background or on its own."""
    if mode == "off":
        if configured:
            return ([
                "configured off blocks every remote track operation in "
                "this project, before any request",
                "to track again set a level with its destination: unio "
                "track mode lightweight --repo OWNER/REPO (or standard "
                "or full)",
            ], [
                "release preview/apply and every project work action "
                "are refused while off is configured",
                "no tracking ever starts automatically; there is no "
                "background sync at any level",
            ])
        return ([
            "the explicit one-shot release preview and apply stay "
            "available for any destination",
            "project work is unavailable until a level is configured: "
            "unio track mode lightweight --repo OWNER/REPO",
        ], [
            "a missing configuration means off: no automatic tracking "
            "and no project work actions",
            "release preview and apply stay one-shot explicit commands; "
            "nothing is written without your confirmation",
        ])
    steps = [
        f"each project work action on {repo} runs as 'unio track work "
        "preview ACTION [OPTIONS]' followed by 'unio track work apply "
        "ACTION [OPTIONS] --confirm SHA256 --receipt PATH': one "
        "matching explicit confirmation, never automatic, no "
        "background sync",
        f"the one-shot release status comment above stays available, "
        f"restricted to {repo}",
    ]
    limits = [
        f"only the configured destination {repo} is permitted; any "
        "other repository is refused before any request",
        "commands run only on your matching explicit confirmation; an "
        "unverified write prints Unknown and needs a manual recheck - "
        "no guarantees",
        "nothing is ever closed, merged, deleted, published or granted "
        "automatically; operations outside the listed work actions "
        "(closing, merging, publishing, granting permission) stay manual",
    ]
    if mode == "lightweight":
        steps.append(
            "lightweight offers one work action: status, a short public "
            "update kept as one replaceable status comment on an "
            "existing issue")
        steps.append(
            "example: unio track work preview status --issue 30 --text "
            "'Release v1.0 tracked' [--json]")
        limits.append(
            "the issue, draft, label and milestone work actions need "
            "standard; board and the blocker, review, handoff and "
            "decision comments need full")
    elif mode == "standard":
        steps.append(
            "standard also offers the issue, draft, label and milestone "
            "work actions: create or find one open issue, open a "
            "same-repo draft pull request, add one existing label, "
            "assign one open milestone")
        steps.append(
            "example: unio track work preview issue --key release-plan "
            "--title 'Plan the next release' [--json]")
        limits.append(
            "board and the blocker, review, handoff and decision "
            "comments need full")
    else:
        steps.append(
            "full also offers board and the blocker, review, handoff "
            "and decision work actions: add an existing issue to an "
            "existing ProjectV2 in the same owner account, and keep "
            "each comment type as its own maintained comment")
        steps.append(
            "example: unio track work preview board --issue 30 "
            "--project 1 [--json]")
        limits.append(
            "board adds an existing issue to an existing project only; "
            "boards are never created or deleted")
    return steps, limits


def render_mode(report):
    configured = report["configured"]
    state = "configured" if configured \
        else "unconfigured (local default; no automatic tracking)"
    lines = [f"tracking mode      : {report['mode']} ({state})",
             f"destination        : {report['repo'] if report['repo'] is not None else 'none'}",
             f"configuration      : {TRACKING_DIRNAME}/{TRACKING_FILENAME} "
             f"(schema_version {SCHEMA_VERSION})"
             + ("" if configured else "; absent"),
             "workflow checklist:"]
    for item in report["checklist"]:
        lines.append(f"  - {item}")
    lines.append("limitations        :")
    for item in report["limitations"]:
        lines.append(f"  - {item}")
    return "\n".join(lines)


def mode_command(root, options):
    """Show or set the project tracking mode. Show never writes; a set is
    validated completely before the one atomic replacement, and off always
    clears the destination."""
    if root is None:
        raise UsageError(
            "unio track mode needs a Unio project; no project root was found")
    parsed = parse_mode_args(options)
    level = parsed["level"]
    current = read_tracking_config(root)
    if level is None:
        mode = "off" if current is None else current[0]
        repo = None if current is None else current[1]
        return show_mode(mode, repo, current is not None, parsed["json"])
    if level == "off":
        if parsed["repo"] is not None:
            raise UsageError(
                "--repo is not valid with 'off'; an explicit off clears the "
                "destination")
        repo = None
    else:
        repo_arg = parsed["repo"]
        if repo_arg is not None:
            repo_arg = validate_repo(repo_arg)
        if current is not None and current[0] != "off":
            if repo_arg is not None and repo_arg != current[1]:
                raise TrackingError(
                    f"the tracking destination is already configured as "
                    f"{current[1]}; changing it is refused and nothing was "
                    "written")
            repo = current[1]
        else:
            if repo_arg is None:
                raise UsageError(
                    "the first non-off mode requires an explicit --repo "
                    "OWNER/REPO destination")
            repo = repo_arg
    write_tracking_config(root, level, repo)
    return show_mode(level, repo, True, parsed["json"])


def show_mode(mode, repo, configured, as_json):
    checklist, limitations = mode_guidance(mode, repo, configured)
    report = {"schema_version": SCHEMA_VERSION, "mode": mode, "repo": repo,
              "configured": configured, "checklist": checklist,
              "limitations": limitations}
    if as_json:
        print(json.dumps(report, indent=2, ensure_ascii=True, sort_keys=True))
    else:
        print(render_mode(report))
    return 0


def enforce_tracking_destination(root, repo):
    """Refuse a remote track operation that conflicts with the project's
    explicit tracking configuration, always before any gh request. No
    project root or no configuration keeps the original unconfigured
    one-shot behavior; configured off blocks everything and a non-off mode
    permits only its exact destination."""
    if root is None:
        return
    current = read_tracking_config(root)
    if current is None:
        return
    mode, dest = current
    if mode == "off":
        raise TrackingError(
            "tracking is configured off for this project; every remote "
            "track operation is blocked (re-enable with 'unio track mode "
            "lightweight --repo OWNER/REPO' or a higher level)")
    if repo != dest:
        raise TrackingError(
            f"the tracking destination is configured as {dest}; refusing to "
            f"operate on '{repo}' before any request")


def parse_internal_root(value):
    """The shell wrapper passes its own find_root result here; '-' means no
    surrounding project. A root is never guessed from the working
    directory and no user-facing option can choose it."""
    if value == "-":
        return None
    if (not isinstance(value, str) or not value.startswith("/")
            or value.endswith("/") or "\0" in value
            or value != os.path.normpath(value)):
        raise UsageError(
            "the internal project root must be one absolute normalized "
            "path or '-'")
    return value


def _refuse_child(child, message, kind=TrackingError):
    """Terminate and reap the one gh child, then refuse with message."""
    if child.poll() is None:
        child.terminate()
        try:
            child.wait(timeout=5)
        except subprocess.TimeoutExpired:
            child.kill()
            child.wait()
    raise kind(message)


def gh_api(endpoint, timeout, accept):
    """One read-only gh api GET to github.com; fail closed on any anomaly.

    Interactive prompts are disabled, stdin is closed and stderr is
    discarded. stdout is read streaming under a hard byte bound, so an
    oversized response is refused without ever being buffered whole, and
    the deadline holds even when no bytes arrive. The one child process is
    terminated and reaped whenever the preview refuses.
    """
    argv = ["gh", "api", "--hostname", GH_HOSTNAME, "--method", "GET",
            "-H", f"Accept: {accept}", endpoint]
    env = dict(os.environ)
    env["GH_PROMPT_DISABLED"] = "1"
    try:
        child = subprocess.Popen(argv, stdin=subprocess.DEVNULL,
                                 stdout=subprocess.PIPE,
                                 stderr=subprocess.DEVNULL, env=env)
    except FileNotFoundError:
        raise TrackingError("GitHub CLI (gh) is not available; the tracking preview "
                            "requires gh for read-only GET requests") from None
    except OSError:
        raise TrackingError("GitHub CLI (gh) could not be started; the tracking "
                            "preview requires gh for read-only GET requests") from None
    sel = selectors.DefaultSelector()
    try:
        sel.register(child.stdout, selectors.EVENT_READ)
        deadline = time.monotonic() + timeout
        buf = bytearray()
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0 or not sel.select(remaining):
                _refuse_child(child, "a gh api GET request exceeded the time limit; "
                                    "refusing to continue the preview "
                                    "(no partial response is used)")
            try:
                chunk = child.stdout.read1(CHUNK_BYTES)
            except OSError:
                _refuse_child(child, "a gh api GET response could not be read; "
                                    "refusing to continue the preview "
                                    "(no partial response is used)")
            if not chunk:
                break
            buf += chunk
            if len(buf) > MAX_RESPONSE_BYTES:
                _refuse_child(child, f"a gh api GET response exceeds the response "
                                    f"size bound ({MAX_RESPONSE_BYTES} bytes); "
                                    "unbounded responses are refused")
        try:
            child.wait(timeout=max(0.0, deadline - time.monotonic()))
        except subprocess.TimeoutExpired:
            _refuse_child(child, "a gh api GET request exceeded the time limit; "
                                "refusing to continue the preview "
                                "(no partial response is used)")
        if child.returncode != 0:
            raise TrackingError(
                f"a gh api GET request failed (gh exit {child.returncode}); gh error "
                "output is never printed - check authentication, the repository and "
                "the network yourself")
        return bytes(buf)
    finally:
        sel.close()
        child.stdout.close()


def gh_json(endpoint, timeout):
    """One read-only GET parsed as one JSON object; malformed input refused.

    Deeply nested responses exhaust the parser's recursion and are refused
    like any other malformed JSON, never with a traceback.
    """
    raw = gh_api(endpoint, timeout, JSON_ACCEPT)
    try:
        doc = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError, RecursionError):
        raise TrackingError("a gh api GET response was not valid UTF-8 JSON; malformed "
                            "responses are refused") from None
    if not isinstance(doc, dict):
        raise TrackingError("a gh api GET response was not a JSON object; malformed "
                            "responses are refused")
    return doc


def gh_json_list(endpoint, timeout):
    """One read-only GET parsed as one JSON list; malformed input refused.

    Deeply nested responses exhaust the parser's recursion and are refused
    like any other malformed JSON, never with a traceback.
    """
    raw = gh_api(endpoint, timeout, JSON_ACCEPT)
    try:
        doc = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError, RecursionError):
        raise TrackingError("a gh api GET response was not valid UTF-8 JSON; malformed "
                            "responses are refused") from None
    if not isinstance(doc, list):
        raise TrackingError("a gh api GET response was not a JSON list; malformed "
                            "responses are refused")
    return doc


def gh_api_input(endpoint, method, payload, timeout):
    """One gh api POST or PATCH to github.com with a JSON stdin payload.

    Used only by the confirmed comment apply, once, with no retries. The
    same bounds and time limits as the GETs apply; stdin carries only the
    small prepared payload. Because the request may have reached GitHub
    whatever happens next, any anomaly - a missing gh, a timeout, an
    oversized reply, a nonzero exit, malformed JSON - is an uncertain
    outcome (UnknownOutcome), never a plain refusal.
    """
    argv = ["gh", "api", "--hostname", GH_HOSTNAME, "--method", method,
            "-H", f"Accept: {JSON_ACCEPT}", "--input", "-", endpoint]
    env = dict(os.environ)
    env["GH_PROMPT_DISABLED"] = "1"
    try:
        child = subprocess.Popen(argv, stdin=subprocess.PIPE,
                                 stdout=subprocess.PIPE,
                                 stderr=subprocess.DEVNULL, env=env)
    except FileNotFoundError:
        raise UnknownOutcome(UNKNOWN_OUTCOME) from None
    except OSError:
        raise UnknownOutcome(UNKNOWN_OUTCOME) from None
    sel = selectors.DefaultSelector()
    try:
        try:
            child.stdin.write(payload)
        except OSError:
            pass  # the child may already be gone; the outcome is read below
        finally:
            try:
                child.stdin.close()
            except OSError:
                pass
        sel.register(child.stdout, selectors.EVENT_READ)
        deadline = time.monotonic() + timeout
        buf = bytearray()
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0 or not sel.select(remaining):
                _refuse_child(child, UNKNOWN_OUTCOME, UnknownOutcome)
            try:
                chunk = child.stdout.read1(CHUNK_BYTES)
            except OSError:
                _refuse_child(child, UNKNOWN_OUTCOME, UnknownOutcome)
            if not chunk:
                break
            buf += chunk
            if len(buf) > MAX_RESPONSE_BYTES:
                _refuse_child(child, UNKNOWN_OUTCOME, UnknownOutcome)
        try:
            child.wait(timeout=max(0.0, deadline - time.monotonic()))
        except subprocess.TimeoutExpired:
            _refuse_child(child, UNKNOWN_OUTCOME, UnknownOutcome)
        if child.returncode != 0:
            raise UnknownOutcome(UNKNOWN_OUTCOME)
        try:
            doc = json.loads(bytes(buf).decode("utf-8"))
        except (UnicodeDecodeError, ValueError, RecursionError):
            raise UnknownOutcome(UNKNOWN_OUTCOME) from None
        if not isinstance(doc, dict):
            raise UnknownOutcome(UNKNOWN_OUTCOME)
        return doc
    finally:
        sel.close()
        child.stdout.close()


def fetch_release(repo, tag, timeout, comment=False):
    doc = gh_json(f"repos/{repo}/releases/tags/{tag}", timeout)
    draft = doc.get("draft")
    if draft is not True and draft is not False:
        raise TrackingError("the release response is malformed: the draft flag is missing")
    if draft:
        raise TrackingError(f"release '{tag}' is a draft; the tracking preview only "
                            "reports published releases")
    published = doc.get("published_at")
    if not isinstance(published, str) or not published:
        raise TrackingError(f"release '{tag}' is not published (no publication timestamp); "
                            "the tracking preview only reports published releases")
    if doc.get("tag_name") != tag:
        raise TrackingError("the release response is malformed: it reports a different tag")
    facts = {"tag": tag, "draft": False, "published": True}
    if comment:
        # Comment mode only: the release identity is bound into the plan
        # digest so a deleted and recreated release invalidates any prior
        # confirmation. The plain preview is unchanged.
        release_id = _positive_int(doc.get("id"))
        if release_id is None:
            raise TrackingError("the release response is malformed: no positive "
                                "release id")
        facts["id"] = release_id
        facts["published_at"] = published
    return facts


def fetch_tag_commit(repo, tag, timeout):
    """Resolve the exact tag commit from the fully qualified refs/tags/<tag>.

    The Accept header requests the raw-sha media type, so the response is
    just the exact full commit id and a same-named branch cannot shadow
    the tag.
    """
    raw = gh_api(f"repos/{repo}/commits/refs/tags/{tag}", timeout, SHA_ACCEPT)
    try:
        sha = raw.decode("utf-8").strip()
    except UnicodeDecodeError:
        raise TrackingError("the tag commit response was not valid UTF-8 text; "
                            "malformed responses are refused") from None
    if not FULL_SHA.fullmatch(sha):
        raise TrackingError("the tag commit response is malformed: no exact full commit "
                            "id for the release tag")
    return sha


def _positive_int(value):
    """A positive plain integer (booleans excluded); anything else is None."""
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        return None
    return value


def _issue_body(doc, number):
    """The shared issue checks; returns the validated body text."""
    if doc.get("number") != number:
        raise TrackingError("the issue response is malformed: it reports a different issue")
    state = doc.get("state")
    if state == "closed":
        raise TrackingError(f"issue #{number} is closed; the tracking preview only "
                            "reports open issues")
    if state != "open":
        raise TrackingError("the issue response is malformed: the issue state is unknown")
    if "pull_request" in doc:
        raise TrackingError(f"issue #{number} is a pull request; the tracking preview "
                            "only reports issues")
    body = doc.get("body")
    if body is None:
        body = ""
    if not isinstance(body, str):
        raise TrackingError("the issue response is malformed: the body is not text")
    if len(body) > MAX_BODY_CHARS:
        raise TrackingError(f"the issue body exceeds the input bound ({MAX_BODY_CHARS} "
                            "characters); unbounded input is refused")
    return body


def fetch_issue(repo, number, timeout):
    doc = gh_json(f"repos/{repo}/issues/{number}", timeout)
    return _issue_body(doc, number)


def fetch_issue_comment(repo, number, timeout):
    """The comment-mode issue facts: the same checks plus identity fields.

    The canonical repository_url, the positive integer ids and the exact
    issue number catch redirected or cross-repository responses.
    """
    doc = gh_json(f"repos/{repo}/issues/{number}", timeout)
    body = _issue_body(doc, number)
    if doc.get("repository_url") != API_BASE + repo:
        raise TrackingError("the issue response does not carry the canonical repository "
                            "url of the requested repository; redirected or mismatched "
                            "responses are refused")
    issue_id = _positive_int(doc.get("id"))
    if issue_id is None:
        raise TrackingError("the issue response is malformed: no positive issue id")
    author = doc.get("user")
    author_id = _positive_int(author.get("id")) if isinstance(author, dict) else None
    if author_id is None:
        raise TrackingError("the issue response is malformed: no positive author id")
    updated = doc.get("updated_at")
    if not isinstance(updated, str) or not updated:
        raise TrackingError("the issue response is malformed: no updated_at timestamp")
    count = doc.get("comments")
    if isinstance(count, bool) or not isinstance(count, int) or count < 0:
        raise TrackingError("the issue response is malformed: no comment count")
    if count >= MAX_COMMENTS:
        raise TrackingError(f"issue #{number} carries {count} comments; the status-comment "
                            f"workflow reads one page of at most {MAX_COMMENTS} comments "
                            "and refuses issues at or beyond that bound")
    return {"id": issue_id, "author_id": author_id, "updated_at": updated,
            "comments": count, "body": body}


def fetch_user(timeout):
    """The authenticated account id; the login is never kept or printed."""
    doc = gh_json("user", timeout)
    actor_id = _positive_int(doc.get("id"))
    if actor_id is None:
        raise TrackingError("the authenticated user response is malformed: no positive "
                            "account id; the status-comment workflow is refused")
    return actor_id


def fetch_comment_list(repo, number, timeout):
    """One page of issue comments with every entry validated; fail closed
    on a page that cannot prove completeness. Each listed comment must
    carry the canonical issue url of the target issue, a unique positive
    id, an author id, a text body and an updated_at timestamp; a mismatch
    or an ambiguity is refused before any write is considered."""
    doc = gh_json_list(f"repos/{repo}/issues/{number}/comments?per_page=100", timeout)
    if len(doc) >= MAX_COMMENTS:
        raise TrackingError(f"the issue comments page holds {len(doc)} entries; one page "
                            "cannot prove completeness and the status-comment workflow "
                            "is refused")
    expected_url = f"{API_BASE}{repo}/issues/{number}"
    comments = []
    seen = set()
    for entry in doc:
        if not isinstance(entry, dict):
            raise TrackingError("the issue comments response is malformed: not a list "
                                "of objects")
        cid = _positive_int(entry.get("id"))
        if cid is None:
            raise TrackingError("the issue comments response is malformed: no positive "
                                "comment id")
        if cid in seen:
            raise TrackingError("the issue comments response is malformed: a comment "
                                "id appears more than once")
        seen.add(cid)
        if entry.get("issue_url") != expected_url:
            raise TrackingError("a listed issue comment does not carry the canonical "
                                "issue url of the target issue; mismatched comments "
                                "are refused")
        author = entry.get("user")
        author_id = _positive_int(author.get("id")) if isinstance(author, dict) else None
        if author_id is None:
            raise TrackingError("the issue comments response is malformed: no positive "
                                "author id")
        body = entry.get("body")
        if not isinstance(body, str):
            raise TrackingError("the issue comments response is malformed: a comment "
                                "body is missing or is not text")
        if len(body) > MAX_BODY_CHARS:
            raise TrackingError(f"a comment body exceeds the input bound ({MAX_BODY_CHARS} "
                                "characters); unbounded input is refused")
        updated = entry.get("updated_at")
        if not isinstance(updated, str) or not updated:
            raise TrackingError("the issue comments response is malformed: no comment "
                                "updated_at timestamp")
        comments.append({"id": cid, "author_id": author_id, "body": body,
                         "updated_at": updated})
    return comments


def marker_line(release, revision, passed, total):
    checks = "unknown" if passed is None else f"{passed}/{total}"
    return f"<!-- unio:tracking v1 release={release} revision={revision} checks={checks} -->"


def find_marker(body):
    """Return the one owned marker, None when absent; refuse ambiguity.

    Only Unio's own marker signature is scanned. Contributors' prose is
    never altered or echoed; a line that carries the signature without
    parsing exactly, or more than one such line, is ambiguous and refused.
    """
    candidates = [line for line in body.splitlines() if MARKER_SIGNATURE in line]
    if len(candidates) > 1:
        raise TrackingError(
            f"the issue carries {len(candidates)} Unio tracking marker lines; exactly one "
            "owned marker is required and ambiguous markers are refused")
    if not candidates:
        return None
    outer = MARKER_LINE.match(candidates[0])
    fields = MARKER_FIELDS.match(outer.group(1)) if outer else None
    if fields is None:
        raise TrackingError(AMBIGUOUS)
    release, revision, checks = fields.groups()
    passed = total = None
    if checks != "unknown":
        passed_raw, total_raw = checks.split("/")
        passed, total = int(passed_raw), int(total_raw)
    try:
        validate_tag(release)
        validate_sha(revision)
        if passed is not None and (total < 1 or passed > total):
            raise TrackingError("marker counts")
    except TrackingError:
        raise TrackingError(AMBIGUOUS) from None
    return {"release": release, "revision": revision,
            "passed": passed, "total": total,
            "line": marker_line(release, revision, passed, total)}


def gate_status(passed, total):
    if passed is None:
        return "unknown"
    return "all-passed" if passed == total else "partial"


def gate_source_label(passed):
    if passed is None:
        return "not supplied; the status is unknown and never guessed"
    return "operator-supplied check counts; never treated as native proof"


def suggested_comment(number, tag, sha, passed, total):
    """Optional short bounded human-readable comment.

    Informational only: posting it alone never updates the issue
    description, and it never suggests closing or completion.
    """
    if passed is None:
        status = "unknown (no operator check counts supplied)"
        proof = "Status unknown: no counts were supplied, and none are guessed."
    elif passed == total:
        status = f"{passed}/{total} (all reported checks passed)"
        proof = "Operator-supplied counts, not verified here."
    else:
        status = f"{passed}/{total} (partial)"
        proof = "Operator-supplied counts, not verified here."
    lines = [
        f"Tracked release `{tag}` (revision `{sha}`) for issue #{number}.",
        f"Unio gate check status: {status}. {proof}",
        "Informational only: this issue stays open until a human decides.",
        marker_line(tag, sha, passed, total),
    ]
    return "\n".join(lines)


def status_comment_body(repo, number, tag, sha, passed, total):
    """The one deterministic managed status-comment body (issue #30).

    Only validated inputs appear: repo, issue number, the release tag, the
    exact tag commit and the explicitly operator-reported counts.
    """
    if passed is None:
        checks = "unknown (no operator-reported counts)"
    else:
        checks = f"{passed}/{total} passed (operator-reported)"
    return "\n".join([
        STATUS_MARKER,
        f"Unio status comment for issue #{number} in {repo}.",
        f"Tracked release: {tag} (revision {sha}).",
        f"Unio gate checks: {checks}.",
    ])


STATUS_ISSUE_LINE = re.compile(
    r"Unio status comment for issue #([1-9][0-9]{0,9}) in (\S+)\.")
STATUS_RELEASE_LINE = re.compile(
    r"Tracked release: (\S+) \(revision ([0-9a-f]{40}|[0-9a-f]{64})\)\.")
STATUS_CHECKS_LINE = re.compile(
    r"Unio gate checks: unknown \(no operator-reported counts\)\."
    r"|Unio gate checks: ([0-9]{1,7})/([0-9]{1,7}) passed \(operator-reported\)\.")


def parse_status_body(body):
    """The canonical fields of a managed comment body, or None.

    Only the exact template parses; any other shape - added prose, a
    missing field, a reordered line - is noncanonical and refused by the
    caller. Unrelated comments never carry the marker signature.
    """
    lines = body.split("\n")
    if len(lines) != 4 or lines[0] != STATUS_MARKER:
        return None
    head = STATUS_ISSUE_LINE.fullmatch(lines[1])
    release = STATUS_RELEASE_LINE.fullmatch(lines[2])
    checks = STATUS_CHECKS_LINE.fullmatch(lines[3])
    if head is None or release is None or checks is None:
        return None
    number = int(head.group(1))
    repo = head.group(2)
    tag = release.group(1)
    sha = release.group(2)
    passed = total = None
    if checks.group(1) is not None:
        passed, total = int(checks.group(1)), int(checks.group(2))
        if total < 1 or passed > total:
            return None
    try:
        validate_repo(repo)
        validate_tag(tag)
        validate_sha(sha)
    except TrackingError:
        return None
    return {"repo": repo, "number": number, "tag": tag, "sha": sha,
            "passed": passed, "total": total}


def resolve_managed_comment(comments, actor_id, repo, number, tag, sha,
                            passed, total):
    """Return (previous managed comment or None, action, proposed body).

    Refuses duplicates, managed comments owned by another author and
    malformed or noncanonical bodies (including added prose); unrelated
    comments and contributor prose are never echoed or touched.
    """
    candidates = [c for c in comments if STATUS_SIGNATURE in c["body"]]
    if len(candidates) > 1:
        raise TrackingError(f"the issue carries {len(candidates)} Unio status-comment "
                            "markers; duplicate markers are refused")
    proposed = status_comment_body(repo, number, tag, sha, passed, total)
    if not candidates:
        return None, "add", proposed
    prev = candidates[0]
    if prev["author_id"] != actor_id:
        raise TrackingError("the Unio status comment on this issue belongs to a "
                            "different author; it is never touched")
    fields = parse_status_body(prev["body"])
    if fields is None or prev["body"] != status_comment_body(
            fields["repo"], fields["number"], fields["tag"], fields["sha"],
            fields["passed"], fields["total"]):
        raise TrackingError(COMMENT_NONCANONICAL)
    if fields["repo"] != repo or fields["number"] != number:
        raise TrackingError("the Unio status comment on this issue names a different "
                            "issue or repository; it is never touched or overwritten")
    action = "none" if prev["body"] == proposed else "replace"
    return prev, action, proposed


def _utf8(text):
    """UTF-8 bytes of one external text field; text that cannot be encoded
    (for example a JSON string carrying an unpaired surrogate) is refused
    without a traceback."""
    try:
        return text.encode("utf-8")
    except UnicodeError:
        raise TrackingError("a GitHub text field cannot be encoded as UTF-8; "
                            "malformed input is refused") from None


def plan_digest(repo, number, release, sha, passed, total, issue, actor_id,
                prev, proposed):
    """The plan sha256 binding every input and the exact proposed bytes.

    The digest binds the target repository, the issue identity, the actor,
    the issue's updated_at and body digest, the immutable release (its
    positive id and published_at included, so a recreated release
    invalidates any prior confirmation), the tag commit, the reported
    counts, the previous managed comment's id, updated_at, body and
    version (or its absence) and the exact proposed bytes.
    """
    h = hashlib.sha256()

    def feed(line):
        h.update(_utf8(line))
        h.update(b"\n")

    feed(f"unio status-comment plan v{SCHEMA_VERSION}")
    feed(f"repo={repo}")
    feed(f"issue={number}:{issue['id']}")
    feed(f"actor={actor_id}")
    feed(f"issue_updated_at={issue['updated_at']}")
    h.update(_utf8(f"issue_body_sha256="
                   f"{hashlib.sha256(_utf8(issue['body'])).hexdigest()}"))
    h.update(b"\n")
    feed(f"release={release['tag']}")
    feed(f"release_id={release['id']}")
    feed(f"release_published_at={release['published_at']}")
    feed(f"tag_commit={sha}")
    feed("counts=unknown" if passed is None else f"counts={passed}/{total}")
    if prev is None:
        feed("previous=absent")
    else:
        h.update(_utf8(f"previous=id:{prev['id']}:v1:"
                       f"updated_at={prev['updated_at']}:"
                       f"body_sha256="
                       f"{hashlib.sha256(_utf8(prev['body'])).hexdigest()}"))
        h.update(b"\n")
    proposed_bytes = _utf8(proposed)
    feed(f"proposed_bytes={len(proposed_bytes)}")
    h.update(proposed_bytes)
    h.update(b"\n")
    return h.hexdigest()


def comment_facts(repo, tag, number, gate, timeout):
    """The validated comment-mode facts and the freshly computed plan."""
    release = fetch_release(repo, tag, timeout, comment=True)
    sha = fetch_tag_commit(repo, tag, timeout)
    gate_sha, passed, total = gate
    if gate_sha is not None and gate_sha != sha:
        raise TrackingError(
            f"mismatched gate revision: --gate-revision {gate_sha} does not equal the "
            f"tag commit {sha} resolved from the published release '{tag}'")
    issue = fetch_issue_comment(repo, number, timeout)
    actor_id = fetch_user(timeout)
    comments = fetch_comment_list(repo, number, timeout)
    if issue["comments"] != len(comments):
        raise TrackingError("the issue's comment count does not match the fetched comment "
                            "page; the state changed while reading and the status-comment "
                            "workflow is refused")
    prev, action, proposed = resolve_managed_comment(
        comments, actor_id, repo, number, tag, sha, passed, total)
    plan = plan_digest(repo, number, release, sha, passed, total, issue, actor_id,
                       prev, proposed)
    return {"release": release, "sha": sha, "issue": issue, "actor_id": actor_id,
            "prev": prev, "action": action, "proposed": proposed, "plan": plan}


def validate_confirm(value):
    if not isinstance(value, str) or not PLAN_HEX.fullmatch(value):
        raise TrackingError("--confirm must be the full 64 lowercase hex plan digest "
                            "printed by the matching preview")
    return value


def validate_receipt_path(value):
    if not isinstance(value, str) or not value or len(value) > MAX_RECEIPT_PATH \
            or "\x00" in value:
        raise TrackingError("--receipt must be a non-empty local file path for a new file")
    return value


def receipt_open(path):
    """Create the new receipt file exclusively and verify, before anything
    is attempted, that it is an ordinary file with mode 0600."""
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        raise TrackingError("--receipt must be a new file; an existing path is never "
                            "reused and nothing was attempted") from None
    except OSError:
        raise TrackingError("--receipt could not be created; nothing was "
                            "attempted") from None
    try:
        os.fchmod(fd, 0o600)
        st = os.fstat(fd)
    except OSError:
        os.close(fd)
        raise TrackingError("--receipt could not be made private; nothing was "
                            "attempted") from None
    if not stat.S_ISREG(st.st_mode) or stat.S_IMODE(st.st_mode) != 0o600:
        os.close(fd)
        raise TrackingError("--receipt is not a private ordinary file (0600); nothing "
                            "was attempted")
    return fd


def receipt_append(fd, record):
    """Append one JSON line to the receipt and sync it to disk. A write
    that makes no progress is a failure, never a silent loop."""
    data = (json.dumps(record, ensure_ascii=True, sort_keys=True) + "\n").encode("utf-8")
    view = memoryview(data)
    while view:
        written = os.write(fd, view)
        if written <= 0:
            raise OSError("the receipt write made no progress")
        view = view[written:]
    os.fsync(fd)


def write_status_comment(action, repo, number, prev_id, actor_id, body, timeout):
    """At most one confirmed POST or PATCH; verify the reply first.

    The JSON stdin carries only the body. No retries. Any anomaly and any
    mismatch of the returned id, author, issue URL or exact body is an
    uncertain outcome, never a success claim.
    """
    if action == "add":
        method, endpoint = "POST", f"repos/{repo}/issues/{number}/comments"
    else:
        method, endpoint = "PATCH", f"repos/{repo}/issues/comments/{prev_id}"
    payload = json.dumps({"body": body}, ensure_ascii=True).encode("utf-8")
    doc = gh_api_input(endpoint, method, payload, timeout)
    cid = _positive_int(doc.get("id"))
    if cid is None or (action == "replace" and cid != prev_id):
        raise UnknownOutcome(UNKNOWN_OUTCOME)
    author = doc.get("user")
    author_id = _positive_int(author.get("id")) if isinstance(author, dict) else None
    if author_id != actor_id:
        raise UnknownOutcome(UNKNOWN_OUTCOME)
    if doc.get("issue_url") != f"{API_BASE}{repo}/issues/{number}":
        raise UnknownOutcome(UNKNOWN_OUTCOME)
    if doc.get("body") != body:
        raise UnknownOutcome(UNKNOWN_OUTCOME)
    return cid


def comment_report(state, facts, repo, number, tag, gate):
    """The JSON success report for the comment workflow; it includes the
    repo, the issue number, the action, the plan digest, the exact
    proposed body and the state, and no raw comment ids, account ids or
    paths; the verified comment id lives only in the private receipt."""
    _, passed, total = gate
    action = facts["action"]
    existing = {"add": "absent", "none": "current", "replace": "stale"}[action]
    report = {
        "schema_version": SCHEMA_VERSION,
        "kind": "status-comment",
        "state": state,
        "repo": repo,
        "issue": {"number": number, "state": "open", "is_pull_request": False},
        "release": {"tag": tag, "published": True, "draft": False},
        "revision": facts["sha"],
        "gate": {
            "status": gate_status(passed, total),
            "passed": passed,
            "total": total,
            "source": gate_source_label(passed),
        },
        "destination": f"one managed status comment on issue #{number} in {repo}",
        "managed_comment": {"state": existing, "action": action},
        "action": action,
        "plan_sha256": facts["plan"],
        "proposed_body": facts["proposed"],
    }
    if state == "preview":
        report["observation"] = True
        report["note"] = ("this preview writes nothing; the apply is a separate "
                           "explicit step that requires this confirmation digest "
                           "and a new receipt file")
    return report


def render_comment_preview(report):
    gate = report["gate"]
    if gate["status"] == "unknown":
        gate_text = "unknown (no counts supplied)"
    else:
        word = "all-passed" if gate["status"] == "all-passed" else "partial"
        gate_text = f"{gate['passed']}/{gate['total']} passed ({word})"
    actions = {"add": "add the managed status comment below",
               "replace": "replace the managed status comment with the comment below",
               "none": "none (the managed status comment is already current)"}
    lines = [
        "status comment preview (no writes; apply is a separate explicit step)",
        f"repo                : {report['repo']}",
        f"issue               : #{report['issue']['number']} (open; not a pull request)",
        f"destination         : {report['destination']}",
        f"release             : {report['release']['tag']} (published; not a draft)",
        f"tag commit          : {report['revision']}",
        f"existing comment    : {report['managed_comment']['state']}",
        f"gate status         : {gate_text} (operator-supplied; not verified)",
        f"action              : {actions[report['action']]}",
        "proposed comment    :",
    ]
    for line in report["proposed_body"].splitlines():
        lines.append(f"  {line}")
    lines.append(f"confirmation digest : {report['plan_sha256']}")
    lines.append("next step           : to apply, rerun with 'unio track apply --comment' "
                 "and the same")
    lines.append("                      inputs, adding --confirm <digest> and a new "
                 "--receipt PATH;")
    lines.append("                      nothing is written by this preview")
    return "\n".join(lines)


def render_comment_apply(report):
    lines = [
        "status comment apply",
        f"repo          : {report['repo']}",
        f"issue         : #{report['issue']['number']}",
        f"destination   : {report['destination']}",
        f"action        : {report['action']}",
        f"state         : {report['state']}",
    ]
    lines.append(f"plan digest   : {report['plan_sha256']}")
    return "\n".join(lines)


def comment_preview(args):
    repo = validate_repo(args["repo"])
    tag = validate_tag(args["release"])
    number = validate_issue_number(args["issue"])
    gate = validate_gate(args["gate"])
    timeout = gh_timeout()
    facts = comment_facts(repo, tag, number, gate, timeout)
    report = comment_report("preview", facts, repo, number, tag, gate)
    if args["json"]:
        print(json.dumps(report, indent=2, ensure_ascii=True, sort_keys=True))
    else:
        print(render_comment_preview(report))
    return 0


def comment_apply(args):
    repo = validate_repo(args["repo"])
    tag = validate_tag(args["release"])
    number = validate_issue_number(args["issue"])
    gate = validate_gate(args["gate"])
    confirm = validate_confirm(args["confirm"])
    receipt_path = validate_receipt_path(args["receipt"])
    timeout = gh_timeout()
    facts = comment_facts(repo, tag, number, gate, timeout)
    if facts["plan"] != confirm:
        raise TrackingError("the confirmation digest does not match the freshly computed "
                            "plan; the tracked state changed since the preview and "
                            "nothing was written")
    action = facts["action"]
    plan = facts["plan"]
    fd = receipt_open(receipt_path)
    try:
        try:
            receipt_append(fd, {"state": "pending", "repo": repo, "issue": number,
                                "action": action, "plan_sha256": plan})
        except OSError:
            raise TrackingError("the receipt could not be written; nothing was "
                                "attempted") from None
        if action == "none":
            try:
                receipt_append(fd, {"state": "unchanged", "repo": repo,
                                    "issue": number, "action": action,
                                    "plan_sha256": plan})
            except OSError:
                raise TrackingError("the receipt could not be written; nothing was "
                                    "attempted remotely") from None
            report = comment_report("unchanged", facts, repo, number, tag, gate)
            if args["json"]:
                print(json.dumps(report, indent=2, ensure_ascii=True, sort_keys=True))
            else:
                print(render_comment_apply(report))
            return 0
        try:
            comment_id = write_status_comment(action, repo, number,
                                              facts["prev"]["id"] if facts["prev"]
                                              else None,
                                              facts["actor_id"],
                                              facts["proposed"], timeout)
        except UnknownOutcome:
            try:
                receipt_append(fd, {"state": "unknown", "repo": repo, "issue": number,
                                    "action": action, "plan_sha256": plan,
                                    "reason": "Unknown: the remote outcome could not "
                                              "be verified; manual recheck required; "
                                              "never replay this apply"})
            except OSError:
                pass
            print(f"unio track apply: {UNKNOWN_OUTCOME}", file=sys.stderr)
            return 1
        try:
            receipt_append(fd, {"state": "applied", "repo": repo, "issue": number,
                                "action": action, "plan_sha256": plan,
                                "comment_id": comment_id})
        except OSError:
            print("unio track apply: Unknown: the comment was written but the receipt "
                  "could not be synced; recheck the issue's comments manually and "
                  "never replay this apply", file=sys.stderr)
            return 1
        report = comment_report("applied", facts, repo, number, tag, gate)
        if args["json"]:
            print(json.dumps(report, indent=2, ensure_ascii=True, sort_keys=True))
        else:
            print(render_comment_apply(report))
        return 0
    finally:
        try:
            os.close(fd)
        except OSError:
            pass


def build_report(repo, number, release, sha, body_marker, gate, comment, action, checked):
    gate_sha, passed, total = gate
    status = gate_status(passed, total)
    return {
        "schema_version": SCHEMA_VERSION,
        "kind": "tracking-preview",
        "observation": True,
        "repo": repo,
        "issue": {"number": number, "state": "open", "is_pull_request": False},
        "release": release,
        "revision": sha,
        "gate": {
            "status": status,
            "passed": passed,
            "total": total,
            "revision": gate_sha,
            "source": gate_source_label(passed),
        },
        "marker": {
            "state": "absent" if body_marker is None else
                     ("current" if action == "none" else "stale"),
            "existing": body_marker,
            "proposed": marker_line(release["tag"], sha, passed, total),
            "noop": action == "none",
            "destination": "issue description" if action != "none" else None,
        },
        "action": action,
        "suggested_markdown": comment,
        "checked": checked,
        "pending": list(PENDING),
        "note": "a preview is an observation; it never posts, edits, merges or closes "
                "anything, and a passing gate alone never implies completion",
    }


def render_text(report):
    gate = report["gate"]
    if gate["status"] == "unknown":
        gate_text = "unknown (no counts supplied)"
    else:
        word = "all-passed" if gate["status"] == "all-passed" else "partial"
        gate_text = f"{gate['passed']}/{gate['total']} passed ({word})"
    # The action names the required edit in the issue description, never a
    # bare comment: freshness is compared against the issue body only, so
    # posting a comment alone never makes the next preview current.
    actions = {"add": "append the proposed marker line to the issue description",
               "replace": "replace the single owned marker line in the issue "
                          "description",
               "none": "none (the tracked marker is already current)"}
    lines = [
        "tracking preview (observation; never posts, edits or closes)",
        f"repo               : {report['repo']}",
        f"issue              : #{report['issue']['number']} (open; not a pull request)",
        f"release            : {report['release']['tag']} (published; not a draft)",
        f"tag commit         : {report['revision']}",
        f"existing marker    : {report['marker']['state']}",
        f"gate status        : {gate_text} (operator-supplied; not verified)",
        f"action             : {actions[report['action']]}",
    ]
    if report["action"] == "add":
        lines.append("body edit           : append the copyable marker line below on its "
                     "own line in")
        lines.append("                     the issue description, preserving all existing "
                     "text")
    elif report["action"] == "replace":
        lines.append("body edit           : replace only the single owned marker line in "
                     "the issue")
        lines.append("                     description with the copyable marker line "
                     "below")
    if report["action"] != "none":
        lines.append("marker line         :")
        lines.append(f"  {report['marker']['proposed']}")
    if report["suggested_markdown"] is not None:
        lines.append("suggested comment  : optional and informational; posting a comment "
                     "alone never")
        lines.append("                     updates the issue description")
        for line in report["suggested_markdown"].splitlines():
            lines.append(f"  {line}")
    lines.append("checked            :")
    for item in report["checked"]:
        lines.append(f"  - {item}")
    lines.append("still pending      :")
    for item in report["pending"]:
        lines.append(f"  - {item}")
    lines.append(f"note               : {report['note']}")
    return "\n".join(lines)


def preview(root, sub, options):
    args = parse_args(sub, options)
    repo = validate_repo(args["repo"])
    enforce_tracking_destination(root, repo)
    if not args["comment"]:
        return preview_plain(args)
    if sub == "preview":
        return comment_preview(args)
    return comment_apply(args)


def preview_plain(args):
    repo = validate_repo(args["repo"])
    tag = validate_tag(args["release"])
    number = validate_issue_number(args["issue"])
    gate = validate_gate(args["gate"])
    timeout = gh_timeout()

    release = fetch_release(repo, tag, timeout)
    sha = fetch_tag_commit(repo, tag, timeout)
    gate_sha, passed, total = gate
    if gate_sha is not None and gate_sha != sha:
        raise TrackingError(
            f"mismatched gate revision: --gate-revision {gate_sha} does not equal the "
            f"tag commit {sha} resolved from the published release '{tag}'")
    body = fetch_issue(repo, number, timeout)
    body_marker = find_marker(body)

    if body_marker is None:
        action = "add"
        comment = suggested_comment(number, tag, sha, passed, total)
    elif (body_marker["release"], body_marker["revision"],
          body_marker["passed"], body_marker["total"]) == (tag, sha, passed, total):
        action = "none"
        comment = None
    else:
        action = "replace"
        comment = suggested_comment(number, tag, sha, passed, total)

    checked = [
        f"three read-only gh api GET requests to {GH_HOSTNAME} resolved the release, "
        f"the exact tag commit and issue #{number}; no writes and no other request methods",
        f"release '{tag}' is published and not a draft",
        f"tag commit resolved to the exact full commit id {sha}",
        f"issue #{number} is open and is not a pull request",
        "only Unio's own tracking marker was parsed and compared; contributor text is "
        "never echoed, altered or removed",
        "the owned marker was compared against the issue body only; posting a comment "
        "never updates that body",
    ]
    if passed is None:
        checked.append("no gate counts supplied: the gate status is unknown and never guessed")
    else:
        checked.append(f"operator-supplied gate counts {passed}/{total} recorded as reported "
                       "(never treated as native proof)")

    report = build_report(repo, number, release, sha, body_marker, gate, comment,
                          action, checked)
    if args["json"]:
        print(json.dumps(report, indent=2, ensure_ascii=True, sort_keys=True))
    else:
        print(render_text(report))
    return 0


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    label = argv[0] if argv and argv[0] in ("preview", "apply", "mode") \
        else "preview"
    try:
        if len(argv) < 2 or argv[0] not in ("preview", "apply", "mode"):
            raise UsageError(USAGE_INTERNAL)
        root = parse_internal_root(argv[1])
        if argv[0] == "mode":
            return mode_command(root, argv[2:])
        return preview(root, argv[0], argv[2:])
    except UsageError as exc:
        print(f"unio track {label}: {exc}", file=sys.stderr)
        return 2
    except TrackingError as exc:
        print(f"unio track {label}: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
