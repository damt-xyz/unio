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
output. This is a first slice, not a full delivery of issue #30.

This module is embedded into the standalone installer by
tools/embed-tracking-preview.py.
"""
import json
import os
import re
import selectors
import subprocess
import sys
import time

SCHEMA_VERSION = 1
MAX_ARGV = 32
USAGE = ("usage: unio track preview --repo OWNER/REPO --release TAG --issue NUMBER "
         "[--gate-revision FULL_SHA --passed N --total N] [--json]")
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


def parse_args(argv):
    if len(argv) > MAX_ARGV:
        raise UsageError(f"too many arguments (bound: {MAX_ARGV})")
    if not argv or argv[0] != "preview":
        raise UsageError(USAGE)
    values = {"--repo": None, "--release": None, "--issue": None,
              "--gate-revision": None, "--passed": None, "--total": None}
    as_json = False
    seen_json = False
    i = 1
    while i < len(argv):
        arg = argv[i]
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
            if i + 1 >= len(argv):
                raise UsageError(f"missing value for '{arg}'")
            values[arg] = argv[i + 1]
            i += 2
            continue
        raise UsageError(f"unknown argument '{arg}'")
    if values["--repo"] is None or values["--release"] is None or values["--issue"] is None:
        raise UsageError(USAGE)
    gate_names = ("--gate-revision", "--passed", "--total")
    gate_values = [values[name] for name in gate_names]
    supplied = [name for name, value in zip(gate_names, gate_values) if value is not None]
    if supplied and len(supplied) != 3:
        listed = ", ".join(supplied)
        raise UsageError(
            f"the gate options --gate-revision, --passed and --total must be supplied "
            f"together (got only: {listed})")
    gate = tuple(gate_values) if supplied else (None, None, None)
    return values["--repo"], values["--release"], values["--issue"], gate, as_json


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


def _refuse_child(child, message):
    """Terminate and reap the one gh child, then refuse with message."""
    if child.poll() is None:
        child.terminate()
        try:
            child.wait(timeout=5)
        except subprocess.TimeoutExpired:
            child.kill()
            child.wait()
    raise TrackingError(message)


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
            chunk = child.stdout.read1(CHUNK_BYTES)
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


def fetch_release(repo, tag, timeout):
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
    return {"tag": tag, "draft": False, "published": True}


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


def fetch_issue(repo, number, timeout):
    doc = gh_json(f"repos/{repo}/issues/{number}", timeout)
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


def preview(argv):
    repo_raw, tag_raw, issue_raw, gate_raw, as_json = parse_args(argv)
    repo = validate_repo(repo_raw)
    tag = validate_tag(tag_raw)
    number = validate_issue_number(issue_raw)
    gate = validate_gate(gate_raw)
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
    if as_json:
        print(json.dumps(report, indent=2, ensure_ascii=True, sort_keys=True))
    else:
        print(render_text(report))
    return 0


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    try:
        return preview(argv)
    except UsageError as exc:
        print(f"unio track preview: {exc}", file=sys.stderr)
        return 2
    except TrackingError as exc:
        print(f"unio track preview: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
