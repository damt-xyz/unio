#!/usr/bin/env python3
# Unio — Copyright (C) 2026 damt.xyz and contributors
# SPDX-License-Identifier: AGPL-3.0-only; see LICENSE and NOTICE.
"""The delegated project-board module for `unio track work board` (issue #30).

This module is an engine, not a script. It is executed with exec() into a
fresh namespace that already holds the exact source of
tools/tracking-preview.py (exec'd first with __name__ not "__main__"), and
every bound call goes through that module's helpers - gh_api_input,
validate_repo, _utf8, TrackingError, UnknownOutcome, SCHEMA_VERSION,
MIN_TIMEOUT and MAX_TIMEOUT - with nothing copied from it. There is no
main guard, no live call and no network access here: the caller (the work
engine) hands the repository, the issue number, the project number and the
gh time limit in, and the tests replace the gh layer with in-memory stubs.

board_plan(repo, issue_number, project_number, timeout) returns exactly
(facts, apply) with the facts keys action ("add" when the issue is not on
the project yet, "none" when a live item already exists), proposed (the
public fields shown in the plan) and binding (a private JSON-ready dict
for the caller's plan digest; it is never printed and never sent
anywhere). It resolves the repository owner and the target issue in one
read-only GraphQL query POSTed through gh api graphql with a bound JSON
body: the repository's owner is resolved as ... on Organization / ... on
User with projectV2(number:) in the same request, and because GitHub's
ProjectV2Owner type exposes only id, projectV2 and projectsV2, the
project's own owner login is selected inside projectV2 as
owner{... on Organization{login} ... on User{login}}. The issue carries
projectItems(includeArchived:true, first:100){nodes{id isArchived
project{id}} pageInfo{hasNextPage}}. The owner of the repository must
equal the owner of the returned project, the returned project number must
equal the requested one, and the issue must be open with the same number.
Anything malformed, ambiguous or partial is refused: GraphQL errors (an
INSUFFICIENT_SCOPES error reply is refused with a clear owner-facing
manual-refresh message; no scope is ever refreshed here and no raw error
text is echoed - though real gh exits nonzero whenever the reply carries
errors, an INSUFFICIENT_SCOPES reply included, so a live read usually
arrives as the uncertain outcome below and the reply itself stays
hidden), a
missing or unreadable project (refusing rather than guessing), a page
that cannot prove completeness (hasNextPage), malformed nodes, an
archived match (archived items are never re-added) and multiple live
matches. The issue's status is never edited and no comment, board or
item is ever created or deleted here.

apply is the only mutation and is called by the engine only on an
authorized add after its confirmed pending line. It issues exactly one
addProjectV2ItemById mutation with the same bound-JSON gh api graphql
POST, selecting item{id project{id} content{__typename ... on Issue{id}}}
because GitHub's AddProjectV2ItemByIdPayload exposes only clientMutationId
and item, with the project and the content under the returned
ProjectV2Item. It verifies the item's project id and the item's content's
Issue id, returns True on verified success and raises UnknownOutcome for
any transport anomaly, error reply, mismatched identifier or reply in
the previously wrong payload-level shape, never a success claim; a
failed read before it is a plain refusal because a GraphQL query changes
nothing. A read whose transport fails is refused with the static
transport message and without echo of any upstream error text: it
advises checking that the account can read the repository, the issue and
the project as one possible reason, assumes no particular cause,
requests no permission just to preview and never retries.

This module is embedded into the standalone installer by
tools/embed-track-work.py together with the work engine.
"""
import hashlib
import json
import re

BOARD_MAX_TITLE_CHARS = 256
BOARD_MAX_PROJECT_ITEMS = 100
BOARD_NODE_ID = re.compile(r"[A-Za-z0-9+/=_-]{4,512}")
BOARD_UNKNOWN = ("Unknown: the project board write outcome could not be "
                 "verified; recheck the project's items manually and never "
                 "replay this apply")
BOARD_MALFORMED = ("the GitHub GraphQL response is malformed; the board "
                   "action is refused")
BOARD_ERRORS = ("the GitHub GraphQL query was refused with errors; check that "
                "the account can read the repository, the issue and the "
                "project; the board action is refused")
BOARD_MISSING_PROJECT = ("the GitHub project cannot be read with this "
                         "account; check that the project number exists "
                         "under the repository owner's account and that the "
                         "account holds the project scope (the operator "
                         "refreshes it manually with 'gh auth refresh -s "
                         "project'; it is never refreshed here); the board "
                         "action is refused")
BOARD_TRANSPORT = ("the GitHub GraphQL query could not be completed; the "
                   "board action is refused and nothing was attempted; "
                   "checking that this account can read the repository, "
                   "the issue and the project is one possible reason (no "
                   "particular cause is assumed, no permission is "
                   "requested just to preview, and the query is never "
                   "retried here)")
BOARD_INSUFFICIENT_SCOPES = (
    "the GitHub account's token does not hold the scopes GitHub requires "
    "to read the project (GitHub reports INSUFFICIENT_SCOPES); the "
    "operator refreshes the token manually with "
    "'gh auth refresh -h github.com -s project' and reruns (the scope is "
    "never refreshed or widened here and nothing was attempted); the "
    "board action is refused")
BOARD_QUERY = (
    "query($owner:String!,$name:String!,$issueNumber:Int!,"
    "$projectNumber:Int!){repository(owner:$owner,name:$name){id "
    "issue(number:$issueNumber){id number state "
    "projectItems(includeArchived:true,first:100)"
    "{nodes{id isArchived project{id}} pageInfo{hasNextPage}}} "
    "owner{__typename login ... on Organization{"
    "projectV2(number:$projectNumber)"
    "{id number title owner{... on Organization{login} "
    "... on User{login}}}} ... on User{"
    "projectV2(number:$projectNumber)"
    "{id number title owner{... on Organization{login} "
    "... on User{login}}}}}}}"
)
BOARD_MUTATION = (
    "mutation($input:AddProjectV2ItemByIdInput!)"
    "{addProjectV2ItemById(input:$input)"
    "{item{id project{id} content{__typename ... on Issue{id}}}}}"
)


def _board_positive(name, value):
    """One positive plain whole number; booleans and text are refused."""
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise TrackingError(f"the {name} must be one positive whole number")
    return value


def _board_timeout(value):
    """The gh time limit, bounded like the helper module's own limit."""
    if isinstance(value, bool) or not isinstance(value, int) \
            or not MIN_TIMEOUT <= value <= MAX_TIMEOUT:
        raise TrackingError(
            f"the gh time limit must be a whole number of seconds "
            f"({MIN_TIMEOUT}-{MAX_TIMEOUT})")
    return value


def _board_node_id(value):
    """One plausible GitHub GraphQL node id; anything else is malformed
    and refused without being echoed."""
    if not isinstance(value, str) or not BOARD_NODE_ID.fullmatch(value):
        raise TrackingError(BOARD_MALFORMED)
    return value


def _board_query_data(doc):
    """The validated data object of one read-only GraphQL reply; errors,
    partial and malformed responses are refused without echo. A reply
    whose errors carry GitHub's INSUFFICIENT_SCOPES type is refused with
    the operator-facing scope message; the raw error text, which may
    quote auth material, is never echoed."""
    if not isinstance(doc, dict):
        raise TrackingError(BOARD_ERRORS)
    errors = doc.get("errors")
    if errors:
        for error in errors:
            if isinstance(error, dict) and (
                    error.get("type") == "INSUFFICIENT_SCOPES"
                    or "INSUFFICIENT_SCOPES" in str(error.get("message"))):
                raise TrackingError(BOARD_INSUFFICIENT_SCOPES)
        raise TrackingError(BOARD_ERRORS)
    data = doc.get("data")
    if not isinstance(data, dict):
        raise TrackingError(BOARD_MALFORMED)
    return data


def _board_mutation_data(doc):
    """The validated data object of the one mutation reply; any anomaly is
    an uncertain outcome, never a success claim."""
    if not isinstance(doc, dict) or doc.get("errors") \
            or not isinstance(doc.get("data"), dict):
        raise UnknownOutcome(BOARD_UNKNOWN)
    return doc["data"]


def board_plan(repo, issue_number, project_number, timeout):
    """One read-only board plan; returns exactly (facts, apply).

    facts carries only the keys action (add/none), proposed (public) and
    binding (private, digest-only). apply performs the one authorized
    mutation when the engine calls it on an add.
    """
    repo = validate_repo(repo)
    issue_number = _board_positive("issue number", issue_number)
    project_number = _board_positive("project number", project_number)
    timeout = _board_timeout(timeout)
    owner, _, name = repo.partition("/")
    query_payload = _utf8(json.dumps(
        {"query": BOARD_QUERY,
         "variables": {"owner": owner, "name": name,
                       "issueNumber": issue_number,
                       "projectNumber": project_number}},
        ensure_ascii=True))
    try:
        doc = gh_api_input("graphql", "POST", query_payload, timeout)
    except UnknownOutcome:
        # A GraphQL query changes nothing, so a failed read is a plain
        # refusal, never an unknown outcome.
        raise TrackingError(BOARD_TRANSPORT) from None
    data = _board_query_data(doc)

    repository = data.get("repository")
    if not isinstance(repository, dict):
        raise TrackingError(f"the repository {repo} could not be resolved; "
                            "the board action is refused")
    repository_id = _board_node_id(repository.get("id"))

    issue = repository.get("issue")
    if not isinstance(issue, dict):
        raise TrackingError(f"issue #{issue_number} was not found in {repo}; "
                            "the board action is refused")
    if issue.get("number") != issue_number:
        raise TrackingError(BOARD_MALFORMED + ": it reports a different "
                            "issue number")
    if issue.get("state") != "OPEN":
        raise TrackingError(f"issue #{issue_number} is not open; only open "
                            "issues are added to a project and the board "
                            "action is refused")
    issue_id = _board_node_id(issue.get("id"))

    items = issue.get("projectItems")
    nodes = items.get("nodes") if isinstance(items, dict) else None
    page = items.get("pageInfo") if isinstance(items, dict) else None
    if not isinstance(nodes, list) or not isinstance(page, dict) \
            or len(nodes) > BOARD_MAX_PROJECT_ITEMS:
        raise TrackingError(BOARD_MALFORMED)
    if page.get("hasNextPage") is not False:
        raise TrackingError(f"issue #{issue_number} carries more project "
                            "items than one page can prove; incomplete "
                            "pages are refused")
    membership = []
    for node in nodes:
        if not isinstance(node, dict):
            raise TrackingError(BOARD_MALFORMED)
        archived = node.get("isArchived")
        project_ref = node.get("project")
        if not isinstance(archived, bool) or not isinstance(project_ref, dict):
            raise TrackingError(BOARD_MALFORMED)
        membership.append({"id": _board_node_id(node.get("id")),
                           "is_archived": archived,
                           "project_id": _board_node_id(project_ref.get("id"))})

    owner_doc = repository.get("owner")
    if not isinstance(owner_doc, dict) \
            or owner_doc.get("__typename") not in ("Organization", "User"):
        raise TrackingError(BOARD_MALFORMED)
    if owner_doc.get("login") != owner:
        raise TrackingError("the repository owner resolved by GitHub does "
                            "not match the tracked repository owner; the "
                            "board action is refused")

    project = owner_doc.get("projectV2")
    if project is None:
        raise TrackingError(BOARD_MISSING_PROJECT)
    if not isinstance(project, dict):
        raise TrackingError(BOARD_MALFORMED)
    if project.get("number") != project_number:
        raise TrackingError(BOARD_MALFORMED + ": it reports a different "
                            "project number")
    project_id = _board_node_id(project.get("id"))
    project_owner = project.get("owner")
    project_owner_login = project_owner.get("login") \
        if isinstance(project_owner, dict) else None
    if project_owner_login != owner:
        raise TrackingError(f"the GitHub project is not owned by the {owner} "
                            "account that owns {repo}; the board action is "
                            "refused")
    title = project.get("title")
    if not isinstance(title, str) \
            or not 1 <= len(title) <= BOARD_MAX_TITLE_CHARS:
        raise TrackingError(BOARD_MALFORMED)

    matches = [m for m in membership if m["project_id"] == project_id]
    archived_matches = [m for m in matches if m["is_archived"]]
    live_matches = [m for m in matches if not m["is_archived"]]
    if archived_matches:
        raise TrackingError(f"issue #{issue_number} carries an archived item "
                            f"on project #{project_number}; archived items "
                            "are never re-added and the board action is "
                            "refused")
    if len(live_matches) > 1:
        raise TrackingError(f"issue #{issue_number} carries multiple items "
                            f"on project #{project_number}; ambiguous state "
                            "is refused")
    action = "none" if live_matches else "add"

    mutation_payload = _utf8(json.dumps(
        {"query": BOARD_MUTATION,
         "variables": {"input": {"projectId": project_id,
                                  "contentId": issue_id}}},
        ensure_ascii=True))
    proposed = {
        "issue": issue_number,
        "issue_state": "open",
        "project": project_number,
        "project_owner": owner,
        "project_title": title,
    }
    binding = {
        "schema_version": SCHEMA_VERSION,
        "kind": "board",
        "repo": repo,
        "repository_id": repository_id,
        "issue": {"number": issue_number, "id": issue_id},
        "project": {"number": project_number, "id": project_id,
                     "owner": owner},
        "membership": membership,
        "action": action,
        "mutation_bytes": len(mutation_payload),
        "mutation_sha256": hashlib.sha256(mutation_payload).hexdigest(),
    }
    facts = {"action": action, "proposed": proposed, "binding": binding}

    def board_apply():
        """The one authorized mutation; True on verified success, else an
        uncertain outcome. No retry ever happens."""
        if action != "add":
            raise TrackingError("the issue already sits on the project; no "
                                "board write is authorized and nothing was "
                                "attempted")
        try:
            reply = gh_api_input("graphql", "POST", mutation_payload, timeout)
        except UnknownOutcome:
            raise
        added = _board_mutation_data(reply).get("addProjectV2ItemById")
        item = added.get("item") if isinstance(added, dict) else None
        if not isinstance(item, dict):
            # AddProjectV2ItemByIdPayload carries only clientMutationId
            # and item; the project and the content sit under item and a
            # reply in any other shape (the previously wrong payload-level
            # selection included) cannot be verified, so it is Unknown.
            raise UnknownOutcome(BOARD_UNKNOWN)
        returned_project = item.get("project")
        content = item.get("content")
        if not isinstance(returned_project, dict) \
                or not isinstance(content, dict):
            raise UnknownOutcome(BOARD_UNKNOWN)
        try:
            _board_node_id(item.get("id"))
            if returned_project.get("id") != project_id:
                raise TrackingError("project mismatch")
            if content.get("__typename") != "Issue" \
                    or content.get("id") != issue_id:
                raise TrackingError("content mismatch")
        except TrackingError:
            raise UnknownOutcome(BOARD_UNKNOWN) from None
        return True

    return facts, board_apply
