#!/usr/bin/env python3
# Unio — Copyright (C) 2026 damt.xyz and contributors
# SPDX-License-Identifier: AGPL-3.0-only; see LICENSE and NOTICE.
"""Bounded project work engine for `unio track work` (issue #30).

This module is an engine, not a script. The installer executes its exact
source with exec() in a fresh namespace that already holds the exact
source of tools/tracking-preview.py, exec'd first with __name__ not
"__main__". Every bound call and every failure goes through that
module's helpers - gh_timeout, gh_json, gh_json_list, gh_api_input,
fetch_user, fetch_issue_comment, fetch_comment_list,
write_status_comment, receipt_open, receipt_append, validate_repo,
validate_confirm, validate_receipt_path, TrackingError, UsageError,
UnknownOutcome, API_BASE and SCHEMA_VERSION - and nothing from that
module is copied. There is no main guard and no live call here.

work_main(argv, root, board_plan) implements the installed syntax
`unio track work preview ACTION [OPTIONS] [--json]` and
`unio track work apply ACTION [OPTIONS] --confirm HEX --receipt NEWFILE
[--json]`: argv excludes `unio track work`, root is the project
directory as a string ("" when the caller has none) and board_plan is
the injectable project-board planner owned by the board worker.

The tracked repository is never accepted on the command line and is
never guessed: it comes only from the project's coord/tracking.json,
read strictly - a regular non-symlink file under a non-symlink coord
directory, bounded size, the exact schema
{"schema_version":1,"mode":...,"repo":OWNER/REPO or null}, with
duplicate JSON keys, unknown keys and any other shape refused. A
missing project, a missing configuration or mode "off" refuses every
work action: this engine has no other provider or remote. The mode
gates the actions: "lightweight" allows status; "standard" also issue,
draft, label and milestone; "full" also blocker, review, handoff,
decision and board. No other operations exist, nothing is closed,
merged, deleted or published, and no raw log, prompt, account login,
private path or authentication material is ever printed or written.

Every action is previewed before it can be applied. The preview makes
one read-only pass (one single page per list, full or incomplete pages
refused), shows the exact plan - repository, type, destination, the
public proposed fields and the confirmation digest - and writes
nothing. The sha256 plan digest binds the actor's numeric identity,
the exact tracking setting (mode, repository and the configuration
file bytes), the target's freshness (issue identity and updated_at,
the previous managed comment, the current label set, the milestone
state, the exact head and base commit ids of a draft, the board
binding) and the exact proposed bytes; the digest itself is never sent
anywhere. Apply refetches the same facts, refuses a stale digest with
zero writes, records the pending line in a new exclusive 0600 receipt
file, performs at most one confirmed write, verifies the reply
(canonical repository, identity and the expected fields; no arbitrary
response echo) and syncs applied, unchanged (action none) or
unknown. An uncertain outcome - transport failure, nonzero gh exit,
malformed or mismatched reply - is always unknown: it prints Unknown,
demands a manual recheck and is never retried or replayed.

Managed comments (status, blocker, review, handoff, decision) hold one
shape per operation: an exact owned marker line carrying a sha256 of
the generated summary, one heading line and the single-line operator
summary. Unrelated comments are ignored; duplicates, comments owned
by another author, noncanonical bodies and human edits (the embedded
digest no longer matches the summary) are refused, never overwritten.

Board is delegated: board_plan(repo, issue_number, project_number,
timeout) returns (facts, apply) with exactly the keys action
(add/none), proposed (public) and binding (private, digest-only); the
scope, owner-account and no-create/no-delete rules live there. The
engine calls apply() only on an authorized add after the confirmed
pending line and treats anything but verified True as unknown.

Known documented race, unavoidable: the label write sends the exact
current label set plus the new label, so a label added by someone else
between the read and the write is overwritten and the reply check
cannot distinguish it; the digest binds the current labels and the
issue's updated_at, but a concurrent label change does not always
bump updated_at. No cross-machine update is claimed atomic.
"""
import json
import os
import re
import stat
import sys

from urllib.parse import quote

WORK_USAGE = ("usage: unio track work preview ACTION [OPTIONS] [--json]; "
              "unio track work apply ACTION [OPTIONS] --confirm SHA256 "
              "--receipt PATH [--json]")
WORK_MAX_ARGV = 32
WORK_MAX_CONFIG_BYTES = 4096
WORK_MAX_SUMMARY_CHARS = 200
WORK_MAX_TITLE_CHARS = 128
WORK_MAX_LABEL_CHARS = 100
WORK_PAGE = 100
WORK_MODES = ("off", "lightweight", "standard", "full")
WORK_MODE_ORDER = {"off": 0, "lightweight": 1, "standard": 2, "full": 3}
WORK_MARKER_PREFIX = "<!-- unio:"
WORK_COMMENT_OPS = ("status", "blocker", "review", "handoff", "decision")
WORK_OPS = {
    "status": ("lightweight", "comment"),
    "blocker": ("full", "comment"),
    "review": ("full", "comment"),
    "handoff": ("full", "comment"),
    "decision": ("full", "comment"),
    "issue": ("standard", "issue"),
    "draft": ("standard", "draft"),
    "label": ("standard", "label"),
    "milestone": ("standard", "milestone"),
    "board": ("full", "board"),
}
WORK_OP_OPTIONS = {
    "status": ("--issue", "--text"),
    "blocker": ("--issue", "--text"),
    "review": ("--issue", "--text"),
    "handoff": ("--issue", "--text"),
    "decision": ("--issue", "--text"),
    "issue": ("--key", "--title"),
    "draft": ("--issue", "--head", "--base", "--title"),
    "label": ("--issue", "--label"),
    "milestone": ("--issue", "--milestone"),
    "board": ("--issue", "--project"),
}
WORK_TYPE_LABELS = {
    "status": "work status comment",
    "blocker": "work blocker comment",
    "review": "work review comment",
    "handoff": "work handoff comment",
    "decision": "work decision comment",
    "issue": "tracked work issue",
    "draft": "draft pull request",
    "label": "label assignment",
    "milestone": "milestone assignment",
    "board": "project board entry",
}
WORK_SLUG = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,62}[a-z0-9])?")
WORK_REF = re.compile(r"[A-Za-z0-9._/-]{1,200}")
WORK_CLOSE_DIRECTIVE = re.compile(
    r"\b(?:close[sd]?|fix(?:es|ed)?|resolve[sd]?)\b[^A-Za-z0-9]*"
    r"(?:[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)?[^A-Za-z0-9]*"
    r"(?:#[0-9]+|issues?)", re.IGNORECASE)
WORK_COMMENT_MARKER = re.compile(
    r"^<!-- unio:work-(status|blocker|review|handoff|decision) v1 "
    r"digest=([0-9a-f]{64}) -->$")
WORK_COMMENT_HEAD = re.compile(
    r"^Unio work (status|blocker|review|handoff|decision) update for "
    r"issue #([1-9][0-9]{0,9}) in (\S+)\.$")
WORK_ISSUE_MARKER = re.compile(
    r"^<!-- unio:work-issue v1 key=([a-z0-9](?:[a-z0-9-]{0,62}[a-z0-9])?) -->$")
WORK_PULL_MARKER = re.compile(r"^<!-- unio:work-draft v1 issue=([1-9][0-9]{0,9}) -->$")
WORK_ACTION_SENTENCES = {
    "create": "create the tracked record shown below",
    "add": "add the tracked record shown below",
    "update": "update the tracked record shown below",
    "none": "none (the tracked record is already present)",
}
WORK_UNKNOWN = ("Unknown: the work write outcome could not be verified; "
                "recheck the target manually and never replay this apply")
WORK_NO_CONFIG = ("the project's work tracking configuration "
                  "(coord/tracking.json) is missing or unreadable; "
                  "the work actions are refused")


def work_parse_args(argv):
    """Strict command parsing; no abbreviations, no unknown options."""
    if len(argv) > WORK_MAX_ARGV:
        raise UsageError(f"too many arguments (bound: {WORK_MAX_ARGV})")
    if len(argv) < 2 or argv[0] not in ("preview", "apply"):
        raise UsageError(WORK_USAGE)
    sub = argv[0]
    op = argv[1]
    if op not in WORK_OPS:
        known = ", ".join(WORK_OPS)
        raise UsageError(f"unknown work action '{op}'; known actions: {known}")
    allowed = WORK_OP_OPTIONS[op]
    values = {name: None for name in allowed}
    as_json = False
    seen_json = False
    confirm = None
    seen_confirm = False
    receipt = None
    seen_receipt = False
    i = 2
    while i < len(argv):
        arg = argv[i]
        if arg == "--json":
            if seen_json:
                raise UsageError("duplicate option '--json'")
            seen_json = as_json = True
            i += 1
            continue
        if arg == "--repo":
            raise UsageError("the tracked repository is never accepted as an "
                             "argument; it comes from the project's "
                             "coord/tracking.json")
        if arg == "--confirm":
            if sub != "apply":
                raise UsageError("'--confirm' is only valid with "
                                 "'unio track work apply'")
            if seen_confirm:
                raise UsageError("duplicate option '--confirm'")
            if i + 1 >= len(argv):
                raise UsageError("missing value for '--confirm'")
            seen_confirm = True
            confirm = argv[i + 1]
            i += 2
            continue
        if arg == "--receipt":
            if sub != "apply":
                raise UsageError("'--receipt' is only valid with "
                                 "'unio track work apply'")
            if seen_receipt:
                raise UsageError("duplicate option '--receipt'")
            if i + 1 >= len(argv):
                raise UsageError("missing value for '--receipt'")
            seen_receipt = True
            receipt = argv[i + 1]
            i += 2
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
    missing = [name for name in allowed if values[name] is None]
    if missing:
        listed = ", ".join(missing)
        raise UsageError(f"missing required option(s) for '{op}': {listed}")
    if sub == "preview" and (confirm is not None or receipt is not None):
        bad = "--confirm" if confirm is not None else "--receipt"
        raise UsageError(f"'{bad}' is only valid with 'unio track work apply'")
    if sub == "apply" and (confirm is None or receipt is None):
        raise UsageError("unio track work apply requires --confirm SHA256 "
                         "and --receipt PATH")
    return {"sub": sub, "op": op, "values": values, "json": as_json,
            "confirm": confirm, "receipt": receipt}


def work_positive(name, value):
    if not isinstance(value, str) or not ISSUE_NUMBER.fullmatch(value):
        raise TrackingError(f"--{name} must be one positive number "
                            "(no '#', no sign, no leading zero)")
    return int(value)


def work_summary(name, value, limit):
    """One explicit single-line operator summary; nothing else is accepted."""
    if not isinstance(value, str) or not value:
        raise TrackingError(f"--{name} must be a non-empty single-line "
                            "operator summary")
    if len(value) > limit:
        raise TrackingError(f"--{name} must be at most {limit} characters")
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in value):
        raise TrackingError(f"--{name} must not contain control characters "
                            "or line breaks")
    if value != value.strip():
        raise TrackingError(f"--{name} must not start or end with whitespace")
    if "@" in value:
        raise TrackingError(f"--{name} must not contain @ mentions")
    if "://" in value:
        raise TrackingError(f"--{name} must not contain links (a link can "
                            "point at secrets)")
    if WORK_CLOSE_DIRECTIVE.search(value):
        raise TrackingError(f"--{name} must not contain GitHub close, fix or "
                            "resolve directives")
    if WORK_MARKER_PREFIX in value:
        raise TrackingError(f"--{name} must not contain Unio marker text")
    return value


def work_slug(value):
    if not isinstance(value, str) or not WORK_SLUG.fullmatch(value):
        raise TrackingError("--key must be a slug of 1-64 lowercase letters, "
                            "digits or hyphens, starting and ending with a "
                            "letter or digit")
    return value


def work_ref(name, value):
    if not isinstance(value, str) or not WORK_REF.fullmatch(value):
        raise TrackingError(f"--{name} must be one git branch name (letters, "
                            "digits, '.', '_', '-' and '/')")
    if (value.startswith(("-", ".", "/")) or value.endswith(("/", ".", ".lock"))
            or ".." in value or "@{" in value or "//" in value):
        raise TrackingError(f"--{name} is not a safe git branch name")
    for part in value.split("/"):
        if not part or part.startswith(".") or part.endswith(".lock"):
            raise TrackingError(f"--{name} is not a safe git branch name")
    return value


def work_label_name(value):
    if not isinstance(value, str) or not value:
        raise TrackingError("--label must be a non-empty label name")
    if len(value) > WORK_MAX_LABEL_CHARS:
        raise TrackingError(f"--label must be at most {WORK_MAX_LABEL_CHARS} "
                            "characters")
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in value):
        raise TrackingError("--label must not contain control characters")
    if value != value.strip():
        raise TrackingError("--label must not start or end with whitespace")
    if value in (".", "..") or "/" in value or "\\" in value:
        raise TrackingError("--label must not be '.', '..' or a path-like "
                            "name")
    return value


def work_receipt_path(value):
    value = validate_receipt_path(value)
    if value.startswith("-"):
        raise TrackingError("--receipt must not be an option-like path")
    if any(ord(ch) < 32 for ch in value):
        raise TrackingError("--receipt must not contain control characters")
    return value


def _work_no_duplicates(pairs):
    seen = {}
    for key, value in pairs:
        if key in seen:
            raise ValueError("duplicate key")
        seen[key] = value
    return seen


def work_setting(root):
    """The strict project tracking setting: (mode, repo, file digest).

    The repository is never guessed and never accepted as an argument;
    it exists only here. Symlinks, non-regular files, oversized files,
    duplicate JSON keys and any schema deviation are refused.
    """
    if not isinstance(root, str) or not root:
        raise TrackingError("no project directory is available; the work "
                            "actions require a project with "
                            "coord/tracking.json")
    try:
        root_st = os.stat(root)
    except OSError:
        raise TrackingError("the project directory is unavailable; the work "
                            "actions are refused") from None
    if not stat.S_ISDIR(root_st.st_mode):
        raise TrackingError("the project path is not a directory; the work "
                            "actions are refused")
    coord_dir = os.path.join(root, "coord")
    try:
        coord_st = os.lstat(coord_dir)
    except OSError:
        raise TrackingError(WORK_NO_CONFIG) from None
    if stat.S_ISLNK(coord_st.st_mode) or not stat.S_ISDIR(coord_st.st_mode):
        raise TrackingError("the project's coord directory is not a regular "
                            "directory; the work actions are refused")
    path = os.path.join(coord_dir, "tracking.json")
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(path, flags)
    except OSError:
        raise TrackingError(WORK_NO_CONFIG) from None
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise TrackingError("the project's work tracking configuration is "
                                "not a regular file; the work actions are "
                                "refused")
        try:
            raw = os.read(fd, WORK_MAX_CONFIG_BYTES + 1)
        except OSError:
            raise TrackingError("the project's work tracking configuration "
                                "could not be read; the work actions are "
                                "refused") from None
    finally:
        os.close(fd)
    if len(raw) > WORK_MAX_CONFIG_BYTES:
        raise TrackingError("the project's work tracking configuration "
                            "exceeds the size bound; the work actions are "
                            "refused")
    try:
        doc = json.loads(raw.decode("utf-8"),
                         object_pairs_hook=_work_no_duplicates)
    except (UnicodeDecodeError, ValueError, RecursionError):
        raise TrackingError("the project's work tracking configuration is "
                            "malformed; the work actions are refused") from None
    if not isinstance(doc, dict) \
            or set(doc) != {"schema_version", "mode", "repo"}:
        raise TrackingError("the project's work tracking configuration must "
                            "carry exactly the keys schema_version, mode and "
                            "repo")
    version = doc["schema_version"]
    if isinstance(version, bool) or not isinstance(version, int) or version != 1:
        raise TrackingError("the project's work tracking configuration must "
                            "carry schema_version 1")
    mode = doc["mode"]
    if mode not in WORK_MODES:
        raise TrackingError("the project's work tracking mode is invalid; "
                            "the work actions are refused")
    if mode == "off":
        if doc["repo"] is not None:
            raise TrackingError("mode off requires a null repo in the work "
                                "tracking configuration")
        raise TrackingError("the project's work tracking is off; the work "
                            "actions are refused without a provider or "
                            "remote")
    if not isinstance(doc["repo"], str):
        raise TrackingError("the project's work tracking configuration does "
                            "not name a repository; the work actions are "
                            "refused")
    repo = validate_repo(doc["repo"])
    return {"mode": mode, "repo": repo,
            "sha256": hashlib.sha256(raw).hexdigest()}


def work_plan_digest(op, setting, actor_id, freshness, proposed):
    """The plan sha256 binding actor, exact setting, freshness and bytes.

    The digest is computed locally and never sent anywhere.
    """
    h = hashlib.sha256()

    def feed(line):
        h.update(_utf8(line))
        h.update(b"\n")

    feed(f"unio track work plan v{SCHEMA_VERSION}")
    feed(f"operation={op}")
    feed(f"repo={setting['repo']}")
    feed(f"setting_mode={setting['mode']}")
    feed(f"setting_sha256={setting['sha256']}")
    feed(f"actor={actor_id}")
    for line in freshness:
        feed(line)
    proposed_bytes = _utf8(json.dumps(proposed, ensure_ascii=True,
                                      sort_keys=True))
    feed(f"proposed_bytes={len(proposed_bytes)}")
    h.update(proposed_bytes)
    h.update(b"\n")
    return h.hexdigest()


def work_comment_digest(op, repo, number, text):
    return hashlib.sha256(
        _utf8(f"{op}\n{repo}\n{number}\n{text}")).hexdigest()


def work_comment_body(op, repo, number, text):
    """The one canonical body shape per comment operation."""
    return "\n".join([
        f"<!-- unio:work-{op} v1 "
        f"digest={work_comment_digest(op, repo, number, text)} -->",
        f"Unio work {op} update for issue #{number} in {repo}.",
        text,
    ])


def work_resolve_comment(op, comments, actor_id, repo, number, text):
    """(previous managed comment or None, action); unrelated comments are
    ignored, duplicates, foreign authors, noncanonical bodies and human
    edits are refused and never overwritten."""
    signature = f"{WORK_MARKER_PREFIX}work-{op}"
    candidates = [c for c in comments if signature in c["body"]]
    if len(candidates) > 1:
        raise TrackingError(f"the issue carries {len(candidates)} Unio work "
                            f"{op} comment markers; duplicate markers are "
                            "refused")
    if not candidates:
        return None, "add"
    prev = candidates[0]
    if prev["author_id"] != actor_id:
        raise TrackingError(f"the Unio work {op} comment on this issue "
                            "belongs to a different author; it is never "
                            "touched")
    edited = (f"the Unio work {op} comment on this issue is malformed or was "
              "edited by a human; it is never touched")
    lines = prev["body"].split("\n")
    if len(lines) != 3:
        raise TrackingError(edited)
    marker = WORK_COMMENT_MARKER.fullmatch(lines[0])
    head = WORK_COMMENT_HEAD.fullmatch(lines[1])
    if marker is None or head is None or marker.group(1) != op \
            or head.group(1) != op:
        raise TrackingError(edited)
    prev_repo = head.group(3)
    prev_number = int(head.group(2))
    prev_text = lines[2]
    if marker.group(2) != work_comment_digest(op, prev_repo, prev_number,
                                              prev_text):
        raise TrackingError(edited)
    if prev["body"] != work_comment_body(op, prev_repo, prev_number,
                                         prev_text):
        raise TrackingError(edited)
    if prev_repo != repo or prev_number != number:
        raise TrackingError(f"the Unio work {op} comment on this issue names "
                            "a different issue or repository; it is never "
                            "touched")
    action = "none" if prev_text == text else "update"
    return prev, action


def work_comment_facts(op, setting, number, text, timeout):
    repo = setting["repo"]
    issue = fetch_issue_comment(repo, number, timeout)
    actor_id = fetch_user(timeout)
    comments = fetch_comment_list(repo, number, timeout)
    if issue["comments"] != len(comments):
        raise TrackingError("the issue's comment count does not match the "
                            "fetched comment page; the tracked state changed "
                            "while reading and the action is refused")
    prev, action = work_resolve_comment(op, comments, actor_id, repo,
                                        number, text)
    body = work_comment_body(op, repo, number, text)
    freshness = [
        f"issue={number}:{issue['id']}",
        f"issue_updated_at={issue['updated_at']}",
        f"comments_count={len(comments)}",
    ]
    if prev is None:
        freshness.append("previous=absent")
    else:
        prev_digest = hashlib.sha256(_utf8(prev["body"])).hexdigest()
        freshness.append(f"previous=id:{prev['id']}:"
                         f"updated_at={prev['updated_at']}:"
                         f"body_sha256={prev_digest}")
    proposed = {"summary": text, "body": body}
    plan = work_plan_digest(op, setting, actor_id, freshness, proposed)
    return {"operation": op, "repo": repo, "type": WORK_TYPE_LABELS[op],
            "issue_number": number, "action": action, "proposed": proposed,
            "destination": (f"one maintained work {op} comment on issue "
                            f"#{number} in {repo}"),
            "plan": plan,
            "write": {"kind": "comment", "number": number,
                      "prev_id": prev["id"] if prev else None,
                      "actor_id": actor_id, "body": body}}


def work_fetch_repo(repo, timeout):
    """The canonical full_name check before any creation."""
    doc = gh_json(f"repos/{repo}", timeout)
    if doc.get("full_name") != repo:
        raise TrackingError("the repository response does not carry the "
                            "canonical full name of the tracked repository; "
                            "mismatched responses are refused")
    return repo


def work_issue_body(key):
    return "\n".join([
        f"<!-- unio:work-issue v1 key={key} -->",
        f"Tracked work issue for key {key} (Unio track work).",
    ])


def work_scan_issues(repo, key, title, actor_id, timeout):
    """One single page; full pages and ambiguous, closed or changed records
    are refused. An existing keyed issue only matches when its canonical
    body, repository, author and exact title all equal the request;
    anything else is an explicit refusal, never an overwrite or a silent
    unchanged. Returns (match or None, all entry ids)."""
    endpoint = f"repos/{repo}/issues?state=all&per_page=100"
    doc = gh_json_list(endpoint, timeout)
    if len(doc) >= WORK_PAGE:
        raise TrackingError(f"the repository issue page holds {len(doc)} "
                            "entries; one page cannot prove completeness and "
                            "the action is refused")
    signature = f"{WORK_MARKER_PREFIX}work-issue"
    matches = []
    ids = []
    for entry in doc:
        if not isinstance(entry, dict):
            raise TrackingError("the issue page response is malformed: not a "
                                "list of objects")
        num = _positive_int(entry.get("number"))
        iid = _positive_int(entry.get("id"))
        state = entry.get("state")
        if num is None or iid is None or state not in ("open", "closed"):
            raise TrackingError("the issue page response is malformed: an "
                                "entry is missing its identity")
        ids.append(iid)
        body = entry.get("body")
        if body is None:
            body = ""
        if not isinstance(body, str):
            raise TrackingError("the issue page response is malformed: a "
                                "body is not text")
        marker_lines = [line for line in body.splitlines()
                        if signature in line]
        if len(marker_lines) > 1:
            raise TrackingError("an issue carries more than one Unio "
                                "work-issue marker line; ambiguous markers "
                                "are refused")
        if not marker_lines:
            continue
        fields = WORK_ISSUE_MARKER.fullmatch(marker_lines[0])
        if fields is None:
            raise TrackingError("an issue carries a noncanonical Unio "
                                "work-issue marker; ambiguous markers are "
                                "refused")
        if "pull_request" in entry:
            raise TrackingError("a pull request carries the Unio work-issue "
                                "marker; ambiguous records are refused")
        if fields.group(1) != key:
            continue
        if state == "closed":
            raise TrackingError("the tracked work issue for this key is "
                                "closed; closed records are refused")
        if body != work_issue_body(key):
            raise TrackingError("the tracked work issue for this key no "
                                "longer carries the exact canonical Unio "
                                "body; edited records are never touched")
        author = entry.get("user")
        entry_author = _positive_int(author.get("id")) \
            if isinstance(author, dict) else None
        if entry_author != actor_id:
            raise TrackingError("the tracked work issue for this key "
                                "belongs to a different author; it is never "
                                "touched")
        if entry.get("repository_url") != API_BASE + repo:
            raise TrackingError("the tracked work issue for this key does "
                                "not carry the canonical repository url of "
                                "the tracked repository; mismatched "
                                "responses are refused")
        existing_title = entry.get("title")
        if not isinstance(existing_title, str):
            raise TrackingError("the issue page response is malformed: no "
                                "issue title")
        if existing_title != title:
            raise TrackingError("the tracked work issue for this key "
                                "carries a different title; it is never "
                                "touched or overwritten")
        updated = entry.get("updated_at")
        if not isinstance(updated, str) or not updated:
            raise TrackingError("the issue page response is malformed: no "
                                "updated_at timestamp")
        matches.append({"number": num, "id": iid, "updated_at": updated,
                        "title": existing_title})
    if len(matches) > 1:
        raise TrackingError(f"the repository carries {len(matches)} tracked "
                            "work issues for this key; ambiguous records are "
                            "refused")
    return (matches[0] if matches else None), ids


def work_issue_facts(op, setting, key, title, timeout):
    repo = setting["repo"]
    full_name = work_fetch_repo(repo, timeout)
    actor_id = fetch_user(timeout)
    found, ids = work_scan_issues(repo, key, title, actor_id, timeout)
    body = work_issue_body(key)
    freshness = [
        f"repo_full_name={full_name}",
        f"issue_key={key}",
        f"issue_page_count={len(ids)}",
        f"issue_page_ids_sha256="
        f"{hashlib.sha256(_utf8(','.join(str(i) for i in ids))).hexdigest()}",
    ]
    if found is None:
        action = "create"
        freshness.append("tracked_issue=absent")
    else:
        action = "none"
        freshness.append(f"tracked_issue=issue:{found['number']}:"
                         f"{found['id']}:updated_at={found['updated_at']}")
    proposed = {"key": key, "title": title, "body": body}
    plan = work_plan_digest(op, setting, actor_id, freshness, proposed)
    return {"operation": op, "repo": repo, "type": WORK_TYPE_LABELS[op],
            "issue_number": None, "action": action, "proposed": proposed,
            "destination": f"one tracked work issue with key {key} in {repo}",
            "plan": plan,
            "write": {"kind": "issue", "actor_id": actor_id}}


def work_resolve_commit(repo, ref, timeout):
    endpoint = f"repos/{repo}/commits/{quote(ref, safe='')}"
    doc = gh_json(endpoint, timeout)
    sha = doc.get("sha")
    if not isinstance(sha, str) or not FULL_SHA.fullmatch(sha):
        raise TrackingError(f"the branch '{ref}' could not be resolved to an "
                            f"exact commit id in {repo}")
    return sha


def work_draft_body(number):
    """'Refs' never closes an issue; the marker carries the tracked issue."""
    return "\n".join([
        f"<!-- unio:work-draft v1 issue={number} -->",
        f"Refs #{number}",
    ])


def work_scan_pulls(repo, head, base, number, title, actor_id, timeout):
    """One single page of open pull requests; collisions with other authors,
    forks, other bases or unrelated issues are refused, and an existing
    tracked draft only matches when its canonical body, title, head, base
    and same-repository base all equal the request - never a silent
    unchanged on a different title or body."""
    endpoint = f"repos/{repo}/pulls?state=open&per_page=100"
    doc = gh_json_list(endpoint, timeout)
    if len(doc) >= WORK_PAGE:
        raise TrackingError(f"the open pull request page holds {len(doc)} "
                            "entries; one page cannot prove completeness and "
                            "the action is refused")
    ids = []
    matches = []
    for entry in doc:
        if not isinstance(entry, dict):
            raise TrackingError("the pull request page response is malformed: "
                                "not a list of objects")
        num = _positive_int(entry.get("number"))
        iid = _positive_int(entry.get("id"))
        state = entry.get("state")
        draft = entry.get("draft")
        author = entry.get("user")
        author_id = _positive_int(author.get("id")) if isinstance(author, dict) \
            else None
        head_doc = entry.get("head")
        base_doc = entry.get("base")
        if (num is None or iid is None or state != "open"
                or not isinstance(draft, bool) or author_id is None
                or not isinstance(head_doc, dict) or not isinstance(base_doc, dict)
                or not isinstance(head_doc.get("ref"), str)
                or not isinstance(base_doc.get("ref"), str)):
            raise TrackingError("the pull request page response is malformed: "
                                "an entry is missing its identity")
        for side in (head_doc, base_doc):
            side_repo = side.get("repo")
            if not isinstance(side_repo, dict) \
                    or not isinstance(side_repo.get("full_name"), str):
                raise TrackingError("the pull request page response is "
                                    "malformed: a side repository is missing")
        body = entry.get("body")
        if body is None:
            body = ""
        if not isinstance(body, str):
            raise TrackingError("the pull request page response is malformed: "
                                "a body is not text")
        if not isinstance(entry.get("updated_at"), str):
            raise TrackingError("the pull request page response is malformed: "
                                "no updated_at timestamp")
        ids.append(iid)
        if head_doc["ref"] != head:
            continue
        if head_doc["repo"]["full_name"] != repo:
            raise TrackingError("an open pull request from another repository "
                                "already uses the head branch; forks are "
                                "refused")
        if author_id != actor_id:
            raise TrackingError("an open pull request by a different author "
                                "already uses the head branch; collisions "
                                "are refused")
        marker_lines = [line for line in body.splitlines()
                        if f"{WORK_MARKER_PREFIX}work-draft" in line]
        if len(marker_lines) != 1:
            raise TrackingError("an open pull request already uses the head "
                                "branch without exactly one Unio work-draft "
                                "marker; collisions are refused")
        fields = WORK_PULL_MARKER.fullmatch(marker_lines[0])
        if fields is None or int(fields.group(1)) != number:
            raise TrackingError("an open pull request already uses the head "
                                "branch for a different tracked issue; "
                                "collisions are refused")
        if body != work_draft_body(number):
            raise TrackingError("the tracked draft pull request for this "
                                "head branch no longer carries the exact "
                                "canonical Unio body; edited records are "
                                "never touched")
        existing_title = entry.get("title")
        if not isinstance(existing_title, str) or existing_title != title:
            raise TrackingError("the tracked draft pull request for this "
                                "head branch carries a different title; it "
                                "is never touched or overwritten")
        if base_doc["repo"]["full_name"] != repo:
            raise TrackingError("the tracked draft pull request for this "
                                "head branch carries a different base "
                                "repository; cross-repository bases are "
                                "refused")
        if base_doc["ref"] != base:
            raise TrackingError("an open pull request already uses the head "
                                "branch with a different base; collisions "
                                "are refused")
        if not draft:
            raise TrackingError("the tracked pull request for this head "
                                "branch is not a draft anymore; changed "
                                "records are refused")
        matches.append({"number": num, "id": iid,
                        "updated_at": entry["updated_at"]})
    if len(matches) > 1:
        raise TrackingError("the repository carries more than one tracked "
                            "draft pull request for this head; ambiguous "
                            "records are refused")
    return (matches[0] if matches else None), ids


def work_draft_facts(op, setting, number, head, base, title, timeout):
    repo = setting["repo"]
    issue = fetch_issue_comment(repo, number, timeout)
    actor_id = fetch_user(timeout)
    head_sha = work_resolve_commit(repo, head, timeout)
    base_sha = work_resolve_commit(repo, base, timeout)
    existing, ids = work_scan_pulls(repo, head, base, number, title,
                                    actor_id, timeout)
    body = work_draft_body(number)
    freshness = [
        f"issue={number}:{issue['id']}",
        f"issue_updated_at={issue['updated_at']}",
        f"head_commit={head_sha}",
        f"base_commit={base_sha}",
        f"open_pulls_page_count={len(ids)}",
        f"open_pulls_ids_sha256="
        f"{hashlib.sha256(_utf8(','.join(str(i) for i in ids))).hexdigest()}",
    ]
    if existing is None:
        action = "create"
        freshness.append("tracked_pull=absent")
    else:
        action = "none"
        freshness.append(f"tracked_pull=pull:{existing['number']}:"
                         f"{existing['id']}:"
                         f"updated_at={existing['updated_at']}")
    proposed = {"title": title, "head": head, "base": base, "body": body,
                "draft": True}
    plan = work_plan_digest(op, setting, actor_id, freshness, proposed)
    return {"operation": op, "repo": repo, "type": WORK_TYPE_LABELS[op],
            "issue_number": number, "action": action, "proposed": proposed,
            "destination": (f"one draft pull request from {head} into "
                            f"{base} in {repo} (refs issue #{number})"),
            "plan": plan,
            "write": {"kind": "draft", "actor_id": actor_id}}


def work_issue_doc(doc, repo, number):
    """Validate one issue response; identity, freshness, labels, milestone."""
    if doc.get("number") != number:
        raise TrackingError("the issue response is malformed: it reports a "
                            "different issue")
    state = doc.get("state")
    if state == "closed":
        raise TrackingError(f"issue #{number} is closed; the work actions "
                            "only manage open issues")
    if state != "open":
        raise TrackingError("the issue response is malformed: the issue state "
                            "is unknown")
    if "pull_request" in doc:
        raise TrackingError(f"issue #{number} is a pull request; the work "
                            "actions only manage issues")
    if doc.get("repository_url") != API_BASE + repo:
        raise TrackingError("the issue response does not carry the canonical "
                            "repository url of the tracked repository; "
                            "redirected or mismatched responses are refused")
    issue_id = _positive_int(doc.get("id"))
    updated = doc.get("updated_at")
    if issue_id is None or not isinstance(updated, str) or not updated:
        raise TrackingError("the issue response is malformed: the issue "
                            "identity is missing")
    raw_labels = doc.get("labels")
    if not isinstance(raw_labels, list) or len(raw_labels) >= WORK_PAGE:
        raise TrackingError("the issue response is malformed: the labels are "
                            "missing or out of bound")
    labels = []
    for item in raw_labels:
        if not isinstance(item, dict) or not isinstance(item.get("name"), str) \
                or not item["name"]:
            raise TrackingError("the issue response is malformed: a label is "
                                "malformed")
        labels.append(item["name"])
    if len({name.lower() for name in labels}) != len(labels):
        raise TrackingError("the issue carries duplicate labels; ambiguous "
                            "label state is refused")
    milestone = doc.get("milestone")
    if milestone is not None:
        if (not isinstance(milestone, dict)
                or _positive_int(milestone.get("number")) is None
                or not isinstance(milestone.get("title"), str)
                or milestone.get("state") not in ("open", "closed")):
            raise TrackingError("the issue response is malformed: the "
                                "milestone is malformed")
        milestone = {"number": milestone["number"],
                     "title": milestone["title"],
                     "state": milestone["state"]}
    return {"id": issue_id, "updated_at": updated, "labels": labels,
            "milestone": milestone}


def work_fetch_issue_doc(repo, number, timeout):
    return work_issue_doc(gh_json(f"repos/{repo}/issues/{number}", timeout),
                          repo, number)


def work_fetch_label(repo, name, timeout):
    endpoint = f"repos/{repo}/labels/{quote(name, safe='')}"
    try:
        doc = gh_json(endpoint, timeout)
    except TrackingError:
        raise TrackingError(f"the label could not be verified as an existing "
                            f"label in {repo}; only existing labels are "
                            "added and it is unknown whether this label "
                            "exists") from None
    if not isinstance(doc.get("name"), str) or doc["name"] != name:
        raise TrackingError("the label response does not carry the exact "
                            "requested label name; mismatched responses are "
                            "refused")
    return doc["name"]


def work_label_facts(op, setting, number, name, timeout):
    repo = setting["repo"]
    issue = work_fetch_issue_doc(repo, number, timeout)
    actor_id = fetch_user(timeout)
    canonical = work_fetch_label(repo, name, timeout)
    present = any(label.lower() == canonical.lower()
                  for label in issue["labels"])
    action = "none" if present else "add"
    labels = list(issue["labels"]) + ([] if present else [canonical])
    freshness = [
        f"issue={number}:{issue['id']}",
        f"issue_updated_at={issue['updated_at']}",
        f"issue_labels={','.join(issue['labels'])}",
        f"label={canonical}",
    ]
    proposed = {"label": canonical, "labels": labels}
    plan = work_plan_digest(op, setting, actor_id, freshness, proposed)
    return {"operation": op, "repo": repo, "type": WORK_TYPE_LABELS[op],
            "issue_number": number, "action": action, "proposed": proposed,
            "destination": f"the label set of issue #{number} in {repo}",
            "plan": plan,
            "write": {"kind": "label", "number": number, "labels": labels,
                      "previous": list(issue["labels"])}}


def work_fetch_milestone(repo, number, timeout):
    doc = gh_json(f"repos/{repo}/milestones/{number}", timeout)
    if doc.get("number") != number:
        raise TrackingError("the milestone response is malformed: it reports "
                            "a different milestone")
    state = doc.get("state")
    if state == "closed":
        raise TrackingError(f"milestone #{number} is closed; only open "
                            "milestones are assigned")
    if state != "open":
        raise TrackingError("the milestone response is malformed: the "
                            "milestone state is unknown")
    title = doc.get("title")
    if not isinstance(title, str) or not title:
        raise TrackingError("the milestone response is malformed: the title "
                            "is missing")
    return {"number": number, "title": title, "state": state}


def work_milestone_facts(op, setting, number, milestone_number, timeout):
    repo = setting["repo"]
    issue = work_fetch_issue_doc(repo, number, timeout)
    actor_id = fetch_user(timeout)
    milestone = work_fetch_milestone(repo, milestone_number, timeout)
    current = issue["milestone"]
    if current is not None and current["number"] == milestone_number:
        action = "none"
    elif current is None:
        action = "add"
    else:
        action = "update"
    freshness = [
        f"issue={number}:{issue['id']}",
        f"issue_updated_at={issue['updated_at']}",
        f"issue_milestone={'none' if current is None else current['number']}",
        f"milestone={milestone['number']}:{milestone['title']}:"
        f"{milestone['state']}",
    ]
    proposed = {"milestone": milestone_number,
               "milestone_title": milestone["title"]}
    plan = work_plan_digest(op, setting, actor_id, freshness, proposed)
    return {"operation": op, "repo": repo, "type": WORK_TYPE_LABELS[op],
            "issue_number": number, "action": action, "proposed": proposed,
            "destination": f"the milestone of issue #{number} in {repo}",
            "plan": plan,
            "write": {"kind": "milestone", "number": number,
                      "milestone": milestone_number}}


def work_board_facts(op, setting, number, project, timeout, board_plan):
    repo = setting["repo"]
    issue = fetch_issue_comment(repo, number, timeout)
    actor_id = fetch_user(timeout)
    if not callable(board_plan):
        raise TrackingError("the project board workflow is unavailable in "
                            "this build; the board action is refused")
    facts, apply_callable = board_plan(repo, number, project, timeout)
    if not isinstance(facts, dict) \
            or set(facts) != {"action", "proposed", "binding"}:
        raise TrackingError("the project board plan is malformed; the board "
                            "action is refused")
    if facts["action"] not in ("add", "none"):
        raise TrackingError("the project board plan is malformed: the action "
                            "is invalid")
    if not isinstance(facts["proposed"], dict) \
            or not isinstance(facts["binding"], dict):
        raise TrackingError("the project board plan is malformed: the fields "
                            "are invalid")
    try:
        binding_json = json.dumps(facts["binding"], ensure_ascii=True,
                                  sort_keys=True)
    except (TypeError, ValueError):
        raise TrackingError("the project board plan carries a malformed "
                            "binding; the board action is refused") from None
    freshness = [
        f"issue={number}:{issue['id']}",
        f"issue_updated_at={issue['updated_at']}",
        f"project={project}",
        f"board_binding={binding_json}",
    ]
    proposed = dict(facts["proposed"])
    plan = work_plan_digest(op, setting, actor_id, freshness, proposed)
    owner = repo.partition("/")[0]
    return {"operation": op, "repo": repo, "type": WORK_TYPE_LABELS[op],
            "issue_number": number, "action": facts["action"],
            "proposed": proposed,
            "destination": (f"issue #{number} in GitHub project #{project} "
                            f"under the {owner} account (same owner as "
                            f"{repo})"),
            "plan": plan, "project": project,
            "write": {"kind": "board", "apply": apply_callable}}


def work_facts(args, setting, timeout, board_plan):
    """The freshly computed plan for one action; values first, then the mode
    gate, then the read-only pass."""
    op = args["op"]
    values = args["values"]
    if op in WORK_COMMENT_OPS:
        number = work_positive("issue", values["--issue"])
        text = work_summary("text", values["--text"], WORK_MAX_SUMMARY_CHARS)
    elif op == "issue":
        key = work_slug(values["--key"])
        title = work_summary("title", values["--title"], WORK_MAX_TITLE_CHARS)
    elif op == "draft":
        number = work_positive("issue", values["--issue"])
        head = work_ref("head", values["--head"])
        base = work_ref("base", values["--base"])
        title = work_summary("title", values["--title"], WORK_MAX_TITLE_CHARS)
    elif op == "label":
        number = work_positive("issue", values["--issue"])
        name = work_label_name(values["--label"])
    elif op == "milestone":
        number = work_positive("issue", values["--issue"])
        milestone_number = work_positive("milestone", values["--milestone"])
    else:
        number = work_positive("issue", values["--issue"])
        project = work_positive("project", values["--project"])
    required = WORK_OPS[op][0]
    if WORK_MODE_ORDER[setting["mode"]] < WORK_MODE_ORDER[required]:
        raise TrackingError(f"the '{op}' work action requires tracking mode "
                            f"'{required}' or higher; the project is set to "
                            f"'{setting['mode']}'")
    if op in WORK_COMMENT_OPS:
        return work_comment_facts(op, setting, number, text, timeout)
    if op == "issue":
        return work_issue_facts(op, setting, key, title, timeout)
    if op == "draft":
        return work_draft_facts(op, setting, number, head, base, title,
                                timeout)
    if op == "label":
        return work_label_facts(op, setting, number, name, timeout)
    if op == "milestone":
        return work_milestone_facts(op, setting, number, milestone_number,
                                    timeout)
    return work_board_facts(op, setting, number, project, timeout, board_plan)


def work_write(facts, timeout):
    """At most one confirmed write; the reply is verified and nothing is
    echoed. Returns receipt-only identifiers. Any uncertain outcome raises
    UnknownOutcome."""
    w = facts["write"]
    repo = facts["repo"]
    kind = w["kind"]
    if kind == "comment":
        remote = "add" if facts["action"] == "add" else "replace"
        comment_id = write_status_comment(remote, repo, w["number"],
                                          w["prev_id"], w["actor_id"],
                                          w["body"], timeout)
        return {"comment_id": comment_id}
    if kind == "issue":
        payload = {"title": facts["proposed"]["title"],
                   "body": facts["proposed"]["body"]}
        doc = gh_api_input(f"repos/{repo}/issues", "POST",
                           _utf8(json.dumps(payload, ensure_ascii=True)),
                           timeout)
        number = _positive_int(doc.get("number"))
        issue_id = _positive_int(doc.get("id"))
        author = doc.get("user")
        author_id = _positive_int(author.get("id")) \
            if isinstance(author, dict) else None
        if (number is None or issue_id is None or doc.get("state") != "open"
                or "pull_request" in doc
                or doc.get("repository_url") != API_BASE + repo
                or doc.get("title") != payload["title"]
                or doc.get("body") != payload["body"]
                or author_id != w["actor_id"]):
            raise UnknownOutcome(WORK_UNKNOWN)
        return {"issue_id": issue_id, "issue_number": number}
    if kind == "draft":
        proposed = facts["proposed"]
        payload = {"title": proposed["title"], "head": proposed["head"],
                   "base": proposed["base"], "body": proposed["body"],
                   "draft": True}
        doc = gh_api_input(f"repos/{repo}/pulls", "POST",
                           _utf8(json.dumps(payload, ensure_ascii=True)),
                           timeout)
        number = _positive_int(doc.get("number"))
        pull_id = _positive_int(doc.get("id"))
        author = doc.get("user")
        author_id = _positive_int(author.get("id")) \
            if isinstance(author, dict) else None
        head_doc = doc.get("head")
        base_doc = doc.get("base")
        if (number is None or pull_id is None or doc.get("state") != "open"
                or doc.get("draft") is not True
                or doc.get("title") != payload["title"]
                or doc.get("body") != payload["body"]
                or not isinstance(head_doc, dict) or not isinstance(base_doc, dict)
                or head_doc.get("ref") != payload["head"]
                or base_doc.get("ref") != payload["base"]
                or author_id != w["actor_id"]):
            raise UnknownOutcome(WORK_UNKNOWN)
        for side, expected in ((head_doc, repo), (base_doc, repo)):
            side_repo = side.get("repo")
            if not isinstance(side_repo, dict) \
                    or side_repo.get("full_name") != expected:
                raise UnknownOutcome(WORK_UNKNOWN)
        return {"pull_number": number, "pull_id": pull_id}
    if kind == "label":
        payload = {"labels": w["labels"]}
        doc = gh_api_input(f"repos/{repo}/issues/{w['number']}", "PATCH",
                           _utf8(json.dumps(payload, ensure_ascii=True)),
                           timeout)
        try:
            validated = work_issue_doc(doc, repo, w["number"])
        except TrackingError:
            raise UnknownOutcome(WORK_UNKNOWN) from None
        if sorted(validated["labels"]) != sorted(w["labels"]):
            raise UnknownOutcome(WORK_UNKNOWN)
        return {}
    if kind == "milestone":
        payload = {"milestone": w["milestone"]}
        doc = gh_api_input(f"repos/{repo}/issues/{w['number']}", "PATCH",
                           _utf8(json.dumps(payload, ensure_ascii=True)),
                           timeout)
        try:
            validated = work_issue_doc(doc, repo, w["number"])
        except TrackingError:
            raise UnknownOutcome(WORK_UNKNOWN) from None
        milestone = validated["milestone"]
        if (milestone is None or milestone["number"] != w["milestone"]
                or milestone["state"] != "open"):
            raise UnknownOutcome(WORK_UNKNOWN)
        return {}
    if kind == "board":
        try:
            ok = w["apply"]()
        except Exception:
            raise UnknownOutcome(WORK_UNKNOWN) from None
        if ok is not True:
            raise UnknownOutcome(WORK_UNKNOWN)
        return {}
    raise TrackingError("the work engine does not implement this write")


def work_receipt_record(facts):
    record = {"repo": facts["repo"], "operation": facts["operation"],
              "action": facts["action"], "plan_sha256": facts["plan"]}
    if facts.get("issue_number") is not None:
        record["issue"] = facts["issue_number"]
    if facts.get("project") is not None:
        record["project"] = facts["project"]
    if facts["operation"] == "issue":
        record["key"] = facts["proposed"]["key"]
    return record


def work_report(state, facts, result=None):
    report = {
        "schema_version": SCHEMA_VERSION,
        "kind": "track-work",
        "state": state,
        "repo": facts["repo"],
        "operation": facts["operation"],
        "type": facts["type"],
        "action": facts["action"],
        "destination": facts["destination"],
        "proposed": facts["proposed"],
        "plan_sha256": facts["plan"],
    }
    if facts.get("issue_number") is not None:
        report["issue"] = facts["issue_number"]
    if state == "preview":
        report["observation"] = True
        report["note"] = ("this preview writes nothing; apply is a separate "
                           "explicit step that requires this confirmation "
                           "digest and a new receipt file")
    if result:
        if "issue_number" in result:
            report["created_issue"] = result["issue_number"]
        if "pull_number" in result:
            report["created_pull"] = result["pull_number"]
    return report


def work_render_fields(proposed):
    lines = []
    for key in sorted(proposed):
        value = proposed[key]
        if isinstance(value, str):
            text = value
        else:
            text = json.dumps(value, ensure_ascii=True, sort_keys=True)
        for offset, part in enumerate(text.split("\n")):
            if offset == 0:
                lines.append(f"  {key}: {part}")
            else:
                lines.append(f"{' ' * (len(key) + 4)}{part}")
    return lines


def work_render_preview(report):
    lines = [
        "work preview (no writes; apply is a separate explicit step)",
        f"repository         : {report['repo']}",
        f"type               : {report['type']}",
        f"destination        : {report['destination']}",
        f"action             : {WORK_ACTION_SENTENCES[report['action']]}",
        "proposed           :",
    ]
    lines.extend(work_render_fields(report["proposed"]))
    lines.append(f"confirmation digest: {report['plan_sha256']}")
    lines.append("next step          : rerun as 'unio track work apply' with "
                 "the same")
    lines.append("                     options plus --confirm <digest> and a "
                 "new")
    lines.append("                     --receipt PATH; nothing is written by "
                 "this preview")
    return "\n".join(lines)


def work_render_apply(report):
    lines = [
        "work apply",
        f"repository         : {report['repo']}",
        f"type               : {report['type']}",
        f"destination        : {report['destination']}",
        f"action             : {report['action']}",
        f"state              : {report['state']}",
        f"plan digest        : {report['plan_sha256']}",
    ]
    if "created_issue" in report:
        lines.append(f"created issue      : #{report['created_issue']}")
    if "created_pull" in report:
        lines.append(f"created draft pr   : #{report['created_pull']}")
    return "\n".join(lines)


def work_print(report, as_json, renderer):
    if as_json:
        print(json.dumps(report, indent=2, ensure_ascii=True, sort_keys=True))
    else:
        print(renderer(report))


def work_preview(args, setting, board_plan):
    timeout = gh_timeout()
    facts = work_facts(args, setting, timeout, board_plan)
    work_print(work_report("preview", facts), args["json"],
               work_render_preview)
    return 0


def work_receipt_unknown(fd, record):
    """Best-effort terminal unknown line; the sync itself may fail and is
    never allowed to mask the unknown report."""
    try:
        receipt_append(fd, dict(record, state="unknown", reason=WORK_UNKNOWN))
    except Exception:
        pass


def work_apply(args, setting, board_plan):
    confirm = validate_confirm(args["confirm"])
    receipt_path = work_receipt_path(args["receipt"])
    timeout = gh_timeout()
    facts = work_facts(args, setting, timeout, board_plan)
    if facts["plan"] != confirm:
        raise TrackingError("the confirmation digest does not match the "
                            "freshly computed plan; the tracked state changed "
                            "since the preview - rerun the preview; nothing "
                            "was written")
    plan = facts["plan"]
    fd = receipt_open(receipt_path)
    try:
        base_record = work_receipt_record(facts)
        try:
            receipt_append(fd, dict(base_record, state="pending"))
        except OSError:
            raise TrackingError("the receipt could not be written; nothing "
                                "was attempted") from None
        if facts["action"] == "none":
            try:
                receipt_append(fd, dict(base_record, state="unchanged"))
            except OSError:
                raise TrackingError("the receipt could not be written; "
                                    "nothing was attempted remotely") from None
            work_print(work_report("unchanged", facts), args["json"],
                       work_render_apply)
            return 0
        # Past this point a write is attempted: any exception at all - a
        # transport failure, an OSError, a malformed or mismatched reply,
        # even a bug - is an unknown outcome with a manual recheck, never
        # a refusal and never a "nothing was written" claim.
        try:
            result = work_write(facts, timeout)
        except Exception:
            work_receipt_unknown(fd, base_record)
            print(f"unio track work: {WORK_UNKNOWN}", file=sys.stderr)
            return 1
        try:
            receipt_append(fd, dict(base_record, state="applied", **result))
        except Exception:
            work_receipt_unknown(fd, base_record)
            print("unio track work: Unknown: the write happened but the "
                  "receipt could not be synced; recheck the target manually "
                  "and never replay this apply", file=sys.stderr)
            return 1
        try:
            work_print(work_report("applied", facts, result), args["json"],
                       work_render_apply)
        except Exception:
            print("unio track work: Unknown: the write happened but the "
                  "outcome report could not be printed; recheck the target "
                  "manually and never replay this apply", file=sys.stderr)
            return 1
        return 0
    finally:
        # Cleanup never masks a primary failure, whatever it raised.
        try:
            os.close(fd)
        except Exception:
            pass


def work_main(argv, root, board_plan):
    """The engine entry point; every error is caught and reported short and
    safe with a nonzero exit."""
    argv = list(argv)
    label = argv[1] if len(argv) > 1 and argv[1] in WORK_OPS else "work"
    sub = None
    try:
        args = work_parse_args(argv)
        sub = args["sub"]
        setting = work_setting(root)
        if args["sub"] == "preview":
            return work_preview(args, setting, board_plan)
        return work_apply(args, setting, board_plan)
    except UsageError as exc:
        print(f"unio track work {label}: {exc}", file=sys.stderr)
        return 2
    except TrackingError as exc:
        print(f"unio track work {label}: {exc}", file=sys.stderr)
        return 1
    except Exception:
        # On apply this handler cannot prove whether the failure struck
        # before or after the write, so it reports an unknown outcome
        # with a manual recheck instead of a "nothing was written"
        # claim; a parse failure (sub is None) or a preview never wrote.
        if sub == "apply":
            print("unio track work: an unexpected internal error "
                  "occurred; the write outcome is unknown; recheck the "
                  "target manually and never replay this apply",
                  file=sys.stderr)
        else:
            print("unio track work: refused: an unexpected internal error "
                  "occurred; nothing was written", file=sys.stderr)
        return 1
