#!/usr/bin/env python3
# Unio — Copyright (C) 2026 damt.xyz and contributors
# SPDX-License-Identifier: AGPL-3.0-only; see LICENSE and NOTICE.
"""Offline allowlisted publication preview: read-only, never publishes.

`unio publish preview --remote REMOTE --base OID --candidate OID --path PATH`
answers one operator question without publishing anything: which exact
literal selected file paths would change between an exact owner-requested
base commit and an exact candidate commit, against the pinned owner-approved
release or same-remote destination from the project's existing remote policy.

The preview reuses the canonical remote guard for policy loading, destination
pinning, URL normalization and URL redaction. It is an observation only: it is
not permission, not a successful validation, and it does not change push or
release behavior. It never pushes, fetches, lists remote refs, moves refs or
the index, touches the working tree, creates temporary Git objects, reads
blob contents, applies textconv or filters, or contacts any provider or
network service. Destination URLs, credential fields and allowlist file
bodies are never printed; omitted (unselected) changed paths are never
printed either, only counted.

Inherited per-repository git overrides (GIT_DIR and the other
repository-location variables) are refused at the preview entry point,
before any project or git inspection: a checked preview must never silently
combine the loaded project policy with a repository picked by ambient
environment overrides, and its refusal diagnostics never echo raw git
stderr, so a local path cannot leak through a git failure.

This module is embedded into the standalone installer by
tools/embed-publication-preview.py. When it runs inside the engine it
receives the embedded remote guard core as the REMOTE_GUARD_MODULE namespace;
standalone it imports the canonical tools/remote-guard.py beside itself.
"""
import hashlib
import importlib.util
import json
import os
import re
import subprocess
import sys
from pathlib import Path

SCHEMA_VERSION = 1
MAX_SELECTED_PATHS = 512
MAX_PATH_CHARS = 1024
MAX_SELECTED_TOTAL = 65536
MAX_DELTA_ENTRIES = 100000
MAX_ARGV = 2 * MAX_SELECTED_PATHS + 16
USAGE = ("usage: unio publish preview --remote REMOTE --base OID --candidate OID "
         "--path PATH [--path PATH ...] [--json]")
REGULAR_MODES = ("100644", "100755")
SUPPORTED_STATUS = ("M", "A", "D", "T")
ALLOWED_GIT = ("rev-parse", "merge-base", "diff-tree")
GIT_READ_TIMEOUT = 60
FULL_OID = re.compile(r"(?:[0-9a-f]{40}|[0-9a-f]{64})")
REMOTE_NAME = re.compile(r"[A-Za-z0-9_.-]{1,128}")
DIFF_ENTRY = re.compile(r":([0-7]{6}) ([0-7]{6}) ([0-9a-f]{40,64}) ([0-9a-f]{40,64}) ([A-Z])$")
# The native `unio init` secret pattern (tools/review-context.py), reused so a
# single refusal rule governs every surface that handles operator file names.
SECRET_PATH = re.compile(r"(^|/)\.env(\.|$)|(^|/)id_(rsa|ed25519|ecdsa)($|\."
                         r")|\.(pem|p12|pfx)$"
                         r"|(^|/)(credentials|secrets?)\.(json|ya?ml|toml|txt)$",
                         re.I)
PENDING = (
    "actual publication (push) to the pinned destination is not performed",
    "destination reachability, authentication and credential state are unknown (offline preview)",
    "the cached remote-tracking fact may be stale; refresh it yourself with a fetch",
    "release review and owner approval are not run by this preview",
    "the pre-push guard and the release validation gates still run at real publish time",
)
# Inherited per-repository git overrides — git's repository-location,
# namespace, index and grafts/shallow variables — can point every git read,
# this module's allowlisted reads and the reused remote guard's own
# `git remote get-url` subprocess alike, at a repository other than the
# project checkout whose policy was loaded. They are refused before any
# project or git inspection, so the guard's destination read and this
# module's object reads always inspect the same checkout; explicit config
# paths (GIT_CONFIG_*) select no repository and stay supported.
REPOSITORY_ENV_OVERRIDES = (
    "GIT_ALTERNATE_OBJECT_DIRECTORIES", "GIT_COMMON_DIR", "GIT_DIR",
    "GIT_GRAFTS", "GIT_INDEX_FILE", "GIT_NAMESPACE", "GIT_OBJECT_DIRECTORY",
    "GIT_SHALLOW_FILE", "GIT_WORK_TREE",
)


class PreviewError(Exception):
    """Refusal: unsafe, ambiguous, changed or unsupported preview input."""


class UsageError(Exception):
    """Invalid command line."""


def load_remote_guard():
    """Return the canonical remote guard namespace, reused, never reimplemented."""
    injected = globals().get("REMOTE_GUARD_MODULE")
    if isinstance(injected, dict) and callable(injected.get("load_policy")):
        return injected
    location = globals().get("__file__")
    if location:
        here = Path(location).resolve().parent
        for candidate in (here / "remote-guard.py", here.parent / "tools" / "remote-guard.py"):
            if candidate.is_file():
                spec = importlib.util.spec_from_file_location("unio_remote_guard", candidate)
                module = importlib.util.module_from_spec(spec)
                spec.loader.exec_module(module)
                return vars(module)
    raise PreviewError("remote policy checker unavailable: the publication preview requires the remote guard")


def git_read_env():
    """Local-only environment for git reads: never implicitly fetch objects.

    GIT_NO_LAZY_FETCH stops promisor lazy fetches on current Git; an empty
    GIT_ALLOW_PROTOCOL makes older Git fail closed (no protocol is allowed,
    so a lazy fetch cannot reach any remote); GIT_OPTIONAL_LOCKS prevents
    optional index/lock writes during reads.
    """
    env = dict(os.environ)
    env["GIT_NO_LAZY_FETCH"] = "1"
    env["GIT_OPTIONAL_LOCKS"] = "0"
    env["GIT_ALLOW_PROTOCOL"] = ""
    return env


def refuse_inherited_repository_overrides():
    """Refuse ambient per-repository git overrides before any inspection.

    Running inside project A with GIT_DIR pointing at repository B — even one
    whose remote is pinned to the same destination URL — previously let B's
    cached remote-tracking branch and commit ids pass alongside A's policy,
    because both the reused guard's destination read and this module's object
    reads resolved against B. The refusal names the override variables without
    ever printing their values, so the diagnostic itself cannot echo the
    unrelated checkout.
    """
    present = sorted(name for name in REPOSITORY_ENV_OVERRIDES if os.environ.get(name))
    if present:
        listed = ", ".join(present)
        raise PreviewError(
            f"ambient git override {listed} is set in the environment; a publication "
            "preview must inspect the project checkout it runs in, never a repository "
            f"picked by inherited per-repository overrides. Unset {listed} (override "
            "values are never printed) and rerun the preview from inside the project "
            "checkout or one of its linked worktrees"
        )


def git_try(repo_dir, *args):
    """Run one allowlisted read-only git subcommand; None-safe failure form."""
    if not args or args[0] not in ALLOWED_GIT:
        raise PreviewError(f"internal: unsupported git subcommand '{args[0] if args else ''}'")
    try:
        return subprocess.run(["git", "--no-replace-objects", "-C", str(repo_dir), *args],
                              capture_output=True, env=git_read_env(), timeout=GIT_READ_TIMEOUT)
    except subprocess.TimeoutExpired:
        raise PreviewError("a read-only git command timed out; refusing to continue the preview") from None


def git_failure_reason(subcommand, stderr):
    """Turn raw git stderr into one safe refusal reason; never echo stderr.

    Arbitrary git stderr can embed a local path (a loose-object path, a
    repository location) or a credential-bearing URL, so it is never echoed.
    Only refusal classes recognized from safe structured text are reported
    specifically; every unrecognized failure becomes a generic refusal.
    """
    text = stderr.decode("utf-8", "replace")
    if "promisor" in text or "lazy fetch" in text:
        return ("a git read needed a missing object and implicit object fetching is "
                "refused; this preview never fetches (refresh a partial clone's "
                "objects yourself)")
    if "://" in text or "transport" in text:
        return ("a git read failed; details are withheld to avoid exposing a "
                "repository location")
    return (f"a read-only git {subcommand} read failed; git error details are "
            "withheld to avoid exposing repository locations, object paths or "
            "credentials")


def git(repo_dir, *args):
    """Run one allowlisted read-only git subcommand; refuse on failure."""
    cp = git_try(repo_dir, *args)
    if cp.returncode != 0:
        raise PreviewError(git_failure_reason(args[0], cp.stderr))
    return cp.stdout


def parse_args(argv):
    if len(argv) > MAX_ARGV:
        raise UsageError(f"too many arguments (bound: {MAX_ARGV})")
    if not argv or argv[0] != "preview":
        raise UsageError(USAGE)
    remote = base = candidate = None
    paths = []
    as_json = False
    seen = set()
    i = 1
    while i < len(argv):
        arg = argv[i]
        if arg == "--json":
            if "--json" in seen:
                raise UsageError("duplicate option '--json'")
            seen.add("--json")
            as_json = True
            i += 1
            continue
        if arg in ("--remote", "--base", "--candidate"):
            if arg in seen:
                raise UsageError(f"duplicate option '{arg}'")
            seen.add(arg)
            if i + 1 >= len(argv):
                raise UsageError(f"missing value for '{arg}'")
            value = argv[i + 1]
            if arg == "--remote":
                remote = value
            elif arg == "--base":
                base = value
            else:
                candidate = value
            i += 2
            continue
        if arg == "--path":
            if i + 1 >= len(argv):
                raise UsageError("missing value for '--path'")
            paths.append(argv[i + 1])
            i += 2
            continue
        raise UsageError(f"unknown argument '{arg}'")
    if remote is None or base is None or candidate is None or not paths:
        raise UsageError(USAGE)
    if len(paths) > MAX_SELECTED_PATHS:
        raise UsageError(f"too many selected paths (bound: {MAX_SELECTED_PATHS})")
    return remote, base, candidate, paths, as_json


def validate_remote_name(remote):
    if not isinstance(remote, str) or not REMOTE_NAME.fullmatch(remote) or remote.startswith("-"):
        raise PreviewError(f"invalid remote name '{remote}'")
    return remote


def validate_oid(label, oid):
    if not isinstance(oid, str) or not FULL_OID.fullmatch(oid):
        raise PreviewError(
            f"{label} must be one exact full lowercase hex commit id (40 or 64 characters); "
            "abbreviations, branch names and tags are refused"
        )
    return oid


def validate_selected_path(path):
    if not path or len(path) > MAX_PATH_CHARS:
        raise PreviewError(f"selected path must be non-empty and at most {MAX_PATH_CHARS} characters")
    if any(ord(c) < 0x20 or ord(c) == 0x7f for c in path):
        raise PreviewError(f"selected path '{path}' contains control characters")
    if path.startswith("/") or path.startswith("~") or re.match(r"^[A-Za-z]:", path):
        raise PreviewError(f"selected path '{path}' must be a relative path")
    if "\\" in path:
        raise PreviewError(f"selected path '{path}' contains a backslash")
    if any(c in path for c in "*?["):
        raise PreviewError(f"selected path '{path}' contains glob characters; no glob expansion is performed")
    for part in path.split("/"):
        if part in ("", ".", ".."):
            raise PreviewError(f"selected path '{path}' must be safe: no empty, '.' or '..' components")
        if part == ".git":
            raise PreviewError(f"selected path '{path}' is inside the .git directory")
    if SECRET_PATH.search(path):
        raise PreviewError(f"secret-looking selected path refused: '{path}'")
    return path


def validate_selected_paths(paths):
    seen = set()
    total = 0
    for path in paths:
        validate_selected_path(path)
        if path in seen:
            raise PreviewError(f"duplicate selected path '{path}'")
        seen.add(path)
        total += len(path.encode("utf-8")) + 1
        if total > MAX_SELECTED_TOTAL:
            raise PreviewError(f"selected paths exceed the input size bound ({MAX_SELECTED_TOTAL} bytes)")
    return sorted(seen)


def resolve_destination(guard, root, repo_dir, remote):
    """Pin the destination against the existing remote policy; refuse ambiguity."""
    policy_error = guard.get("PolicyError") or (RuntimeError,)
    try:
        return _resolve_destination(guard, root, repo_dir, remote)
    except policy_error as exc:
        raise PreviewError(f"remote policy refused the preview: {exc}") from None


def _resolve_destination(guard, root, repo_dir, remote):
    policy = guard["load_policy"](root, require=False)
    if not policy or not policy.get("enabled", True):
        raise PreviewError("no enabled remote policy: refusing to preview against an unpinned destination")
    push_urls = guard["get_git_remote_push_urls"](repo_dir, remote)
    if not push_urls:
        raise PreviewError(f"remote '{remote}' has no configured push destination in this repository")
    if len(push_urls) != 1:
        raise PreviewError(
            f"the preview requires exactly one resolved push destination; remote '{remote}' resolves "
            f"to {len(push_urls)} push URLs, and even equally pinned URLs are refused"
        )
    _, cfg = guard["match_destination_to_role"](policy, push_urls[0])
    if cfg is None:
        raise PreviewError("resolved push destination is not pinned as an owner-approved remote destination")
    role = cfg.get("role")
    if role not in ("release", "same-remote"):
        raise PreviewError(
            f"destination '{remote}' is pinned as role '{role}'; "
            "a publication preview requires a release or same-remote destination"
        )
    release_branch = cfg.get("release_branch") or policy.get("release_branch") or guard["DEFAULT_RELEASE_BRANCH"]
    policy_hash = guard["hash_url"](push_urls[0])
    return role, release_branch, policy_hash, len(push_urls)


def resolve_commit(repo_dir, label, oid):
    """Resolve a full hex oid to one exact commit; refuse every ambiguous form."""
    cp = git_try(repo_dir, "rev-parse", "--verify", "--quiet", oid + "^{commit}")
    if cp.returncode != 0:
        raise PreviewError(f"{label} revision {oid} does not resolve to an exact commit in this repository; "
                           "ambiguous or unsupported object types are refused")
    resolved = cp.stdout.decode("ascii", "replace").strip()
    if resolved != oid:
        raise PreviewError(f"{label} revision {oid} resolves to a different object ({resolved}); "
                           "only exact commit object ids are accepted")
    return resolved


def read_tracking(repo_dir, tracking_ref):
    """Read one exact locally cached remote-tracking ref; never fetched here."""
    cp = git_try(repo_dir, "rev-parse", "--verify", "--quiet", tracking_ref)
    if cp.returncode != 0:
        return None
    return cp.stdout.decode("ascii", "replace").strip()


def require_ancestor(repo_dir, base, candidate):
    cp = git_try(repo_dir, "merge-base", "--is-ancestor", base, candidate)
    if cp.returncode != 0:
        raise PreviewError(f"base {base} is not an ancestor of candidate {candidate}; "
                           "refusing a preview across unrelated history")


def compute_delta(repo_dir, base, candidate):
    """Exact changed entries between the two commit trees; metadata only."""
    out = git(repo_dir, "diff-tree", "-r", "--raw", "--no-renames", "--no-commit-id",
              "--no-ext-diff", "-z", base, candidate)
    records = out.split(b"\0")
    entries = []
    i = 0
    while i + 1 < len(records):
        meta = records[i].decode("ascii", "replace")
        path_bytes = records[i + 1]
        i += 2
        match = DIFF_ENTRY.match(meta)
        if match is None:
            raise PreviewError("unexpected delta record between the requested trees")
        entries.append(match.groups() + (path_bytes,))
        if len(entries) > MAX_DELTA_ENTRIES:
            raise PreviewError(f"delta exceeds the bound of {MAX_DELTA_ENTRIES} changed paths")
    return entries


def selected_changes(entries, selected_bytes):
    """Filter to operator-selected paths; count the rest without naming them."""
    changes = []
    omitted = 0
    for old_mode, new_mode, old_oid, new_oid, status, path_bytes in entries:
        if path_bytes not in selected_bytes:
            omitted += 1
            continue
        if status not in SUPPORTED_STATUS:
            raise PreviewError(f"unsupported delta status '{status}' for a selected path; "
                               "refusing an ambiguous tree state")
        for mode, oid in ((old_mode, old_oid), (new_mode, new_oid)):
            if mode != "000000":
                if set(oid) == {"0"}:
                    raise PreviewError("missing object id for an existing tree entry; refusing an ambiguous delta")
                if mode not in REGULAR_MODES:
                    raise PreviewError(f"unsupported file mode {mode} for a selected path; "
                                       "only regular files (100644/100755) are publishable")
            elif set(oid) != {"0"}:
                raise PreviewError("unexpected object id for an absent tree entry; refusing an ambiguous delta")
        changes.append({
            "path": path_bytes.decode("utf-8"),
            "status": status,
            "old_mode": old_mode if old_mode != "000000" else None,
            "new_mode": new_mode if new_mode != "000000" else None,
            "old_oid": old_oid if old_mode != "000000" else None,
            "new_oid": new_oid if new_mode != "000000" else None,
        })
    return changes, omitted


def check_overlay_dependencies(entries, changes):
    """Refuse selected additions that would implicitly delete omitted paths.

    A selected added path cannot be overlaid on the base tree while an
    omitted (unselected) changed path sits at a parent or child location of
    it: applying only the selection would implicitly delete that base path.
    Both directions are detected from the already computed tree delta; the
    refusal never names the omitted paths.
    """
    selected_paths = {c["path"].encode("utf-8") for c in changes}
    added = sorted({c["path"].encode("utf-8") for c in changes if c["status"] == "A"})
    if not added:
        return
    omitted_direct = set()
    omitted_ancestors = set()
    for _om, _nm, _oo, _no, _status, path_bytes in entries:
        if path_bytes in selected_paths:
            continue
        omitted_direct.add(path_bytes)
        parts = path_bytes.split(b"/")
        for i in range(1, len(parts)):
            omitted_ancestors.add(b"/".join(parts[:i]))
    for path in added:
        shown = path.decode("utf-8", "replace")
        parts = path.split(b"/")
        for i in range(1, len(parts)):
            if b"/".join(parts[:i]) in omitted_direct:
                raise PreviewError(
                    f"selected addition '{shown}' cannot overlay the base tree without an omitted "
                    "(unselected) changed path at a parent location; explicitly select every prerequisite "
                    "deletion (omitted paths are never named)")
        if path in omitted_ancestors:
            raise PreviewError(
                f"selected addition '{shown}' cannot overlay the base tree without an omitted "
                "(unselected) changed path under it; explicitly select every prerequisite deletion "
                "(omitted paths are never named)")


def digest_value(base, changes):
    payload = {
        "schema_version": SCHEMA_VERSION,
        "base": base,
        "changes": [{k: c[k] for k in ("path", "status", "old_mode", "new_mode", "old_oid", "new_oid")}
                    for c in sorted(changes, key=lambda c: c["path"])],
    }
    canonical = json.dumps(payload, sort_keys=True, ensure_ascii=True,
                           separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(canonical).hexdigest()


def build_report(remote, role, release_branch, policy_hash, push_count, base, candidate,
                 tracking_ref, cached, selected, changes, omitted, digest_hex, checked):
    return {
        "schema_version": SCHEMA_VERSION,
        "kind": "publication-preview",
        "observation": True,
        "remote": remote,
        "destination": {
            "role": role,
            "display": "[destination]",
            "policy_hash": policy_hash[:12],
            "pinned": True,
            "resolved_push_urls": push_count,
        },
        "release_branch": release_branch,
        "revisions": {"base": base, "candidate": candidate},
        "base_binding": {
            "tracking_ref": tracking_ref,
            "cached_tip": cached,
            "cached": True,
            "matches_requested_base": True,
            "source": "locally cached remote-tracking ref; this preview performs no network "
                      "access and cannot tell how fresh this fact is",
        },
        "ancestor": True,
        "selected": {
            "requested": len(selected),
            "changed": len(changes),
            "omitted_changes": omitted,
            "empty_delta": not changes,
        },
        "changes": changes,
        "digest": {
            "algorithm": "sha256",
            "value": digest_hex,
            "canonical_encoding": "sha256 of UTF-8 canonical JSON (sorted keys, compact "
                                  "separators, escaped non-ASCII) over {schema_version, base, changes}",
        },
        "checked": checked,
        "pending": list(PENDING),
        "note": "a preview is an observation, not permission; it does not change push or release behavior",
    }


def render_text(report):
    sel = report["selected"]
    lines = [
        "publication preview (observation; not permission)",
        f"remote            : {report['remote']}",
        f"destination       : [destination] (pinned {report['destination']['role']} destination, "
        f"policy hash {report['destination']['policy_hash']})",
        f"release branch    : {report['release_branch']}",
        f"base              : {report['revisions']['base']}",
        f"  binding         : equals the locally cached {report['base_binding']['tracking_ref']} "
        "(cached fact; no network access)",
        f"candidate         : {report['revisions']['candidate']}",
        "ancestor          : the base is an ancestor of the candidate",
        f"selected paths    : {sel['requested']} requested, {sel['changed']} changed, "
        f"{sel['omitted_changes']} omitted changes (omitted paths are not listed)",
    ]
    if sel["empty_delta"]:
        lines.append("selected delta    : empty - no selected path changed between base and candidate")
    else:
        lines.append("changes           :")
        for c in report["changes"]:
            old = f"{c['old_mode']} {c['old_oid']}" if c["old_mode"] else "absent"
            new = f"{c['new_mode']} {c['new_oid']}" if c["new_mode"] else "absent"
            lines.append(f"  {c['status']} {c['path']}  ({old} -> {new})")
    lines.append(f"digest            : sha256:{report['digest']['value']}")
    lines.append("checked           :")
    for item in report["checked"]:
        lines.append(f"  - {item}")
    lines.append("still pending     :")
    for item in report["pending"]:
        lines.append(f"  - {item}")
    lines.append(f"note              : {report['note']}")
    return "\n".join(lines)


def preview(argv):
    # Entry-point guard, before any project or git inspection: an inherited
    # per-repository override must not be able to combine this project's
    # policy with a different repository's branch cache and commits, in this
    # module's reads or in the reused remote guard's own git subprocesses.
    refuse_inherited_repository_overrides()
    remote_name, base_oid, candidate_oid, paths, as_json = parse_args(argv)
    remote = validate_remote_name(remote_name)
    base_oid = validate_oid("base", base_oid)
    candidate_oid = validate_oid("candidate", candidate_oid)
    selected = validate_selected_paths(paths)
    selected_bytes = {p.encode("utf-8") for p in selected}

    guard = load_remote_guard()
    root = guard["find_project_root"]()
    if root is None:
        raise PreviewError("not inside a Unio project: the preview requires the project's remote policy")
    repo_dir = Path.cwd().resolve()
    if not (repo_dir / ".git").exists() and (root / "repo").is_dir():
        repo_dir = root / "repo"
    if git_try(repo_dir, "rev-parse", "--git-dir").returncode != 0:
        raise PreviewError("not inside a git repository: the preview reads commit trees")

    role, release_branch, policy_hash, push_count = resolve_destination(guard, root, repo_dir, remote)
    tracking_ref = f"refs/remotes/{remote}/{release_branch}"
    base = resolve_commit(repo_dir, "base", base_oid)
    candidate = resolve_commit(repo_dir, "candidate", candidate_oid)
    cached = read_tracking(repo_dir, tracking_ref)
    if cached is None:
        raise PreviewError(f"missing locally cached remote-tracking branch '{tracking_ref}': "
                           "this preview never fetches, so create or refresh the cached fact yourself")
    if cached.lower() != base_oid:
        raise PreviewError(f"changed base: requested base {base_oid} does not equal the locally "
                           f"cached {tracking_ref} tip {cached}")
    require_ancestor(repo_dir, base, candidate)

    entries = compute_delta(repo_dir, base, candidate)
    changes, omitted = selected_changes(entries, selected_bytes)
    check_overlay_dependencies(entries, changes)
    changes.sort(key=lambda c: c["path"])

    # Re-verification: refuse source changes or destination drift whenever detected.
    role2, branch2, hash2, pushes2 = resolve_destination(guard, root, repo_dir, remote)
    if (role2, branch2, hash2, pushes2) != (role, release_branch, policy_hash, push_count):
        raise PreviewError("destination drift detected: the pinned destination changed during the preview")
    if read_tracking(repo_dir, tracking_ref) != cached:
        raise PreviewError("destination drift detected: the cached remote-tracking ref changed during the preview")
    if resolve_commit(repo_dir, "base", base_oid) != base or \
            resolve_commit(repo_dir, "candidate", candidate_oid) != candidate:
        raise PreviewError("source change detected: a requested revision resolved differently during the preview")

    checked = [
        "remote policy loaded from coord/remote-policy.json and validated (enabled)",
        f"push destination resolved from local git config as exactly one URL and matched to one "
        f"pinned owner-approved policy entry (role {role})",
        f"requested base equals the locally cached remote-tracking ref {tracking_ref} "
        "(cached local fact; no network access)",
        "base and candidate resolve to exact commit objects and the base is an ancestor of the candidate",
        f"{len(selected)} selected path(s) validated as literal safe relative paths with no glob "
        "expansion; secret-looking and unsafe paths refused",
        "delta computed from the exact base and candidate commit trees (git diff-tree --raw; no "
        "checkout, no working-tree reads, no textconv, no filters, no blob contents read)",
        "base, destination and both revisions re-verified unchanged during this preview",
    ]
    digest_hex = digest_value(base, changes)
    report = build_report(remote, role, release_branch, policy_hash, push_count, base, candidate,
                          tracking_ref, cached, selected, changes, omitted, digest_hex, checked)
    if as_json:
        print(json.dumps(report, indent=2, ensure_ascii=True))
    else:
        print(render_text(report))
    return 0


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    try:
        return preview(argv)
    except UsageError as exc:
        print(f"unio publish preview: {exc}", file=sys.stderr)
        return 2
    except PreviewError as exc:
        print(f"unio publish preview: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
