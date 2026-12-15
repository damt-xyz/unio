#!/usr/bin/env python3
# Unio — Copyright (C) 2026 damt.xyz and contributors
# SPDX-License-Identifier: AGPL-3.0-only; see LICENSE and NOTICE.
"""Offline synthetic tests for the project-board module and its installer
wiring (tools/track-board.py, tools/embed-track-work.py).

The modules are loaded exactly like the installer does: the exact source of
tools/tracking-preview.py is exec'd first with __name__ not "__main__", then
tools/track-board.py, then a temporary stub standing in for the other
worker's tools/track-work.py, all into the same namespace. The gh layer is
replaced with in-memory stubs before any board call, so no test ever
issues a live call and no network is reached. The installer generator is
exercised only inside a temporary copy of the tree; nothing real is
installed and the repository's unio-install.sh is never touched here.
The installer tests run against two fixtures. The real fixture is the
repository's unio-install.sh exactly as shipped - bare before the
release, already populated with the embedded work block and the real
track mode entry after it - and every real-fixture assertion holds in
either state. The stripped baseline fixture is normalized inside the
temporary copy only: the embedded work block, the work help entry, any
track mode entry, every track completion arm and the track completion
command word are removed, reproducing the bare installer as it looked
before either track work landed. Synthetic mode help lines and stale
duplicated entries are injected only into that baseline, which holds no
mode entry of its own, never in front of a real one. A reproduction
test populates the fixture with a first generation and asserts that a
second generation against the populated installer is byte-identical,
keeps the block separate, leaves --check green and still dispatches
through to the engine.
"""
import contextlib
import copy
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

TOOLS_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "tools")
HELPER_PATH = os.path.join(TOOLS_DIR, "tracking-preview.py")
BOARD_PATH = os.path.join(TOOLS_DIR, "track-board.py")
GENERATOR_PATH = os.path.join(TOOLS_DIR, "embed-track-work.py")
REPO_ROOT = os.path.dirname(TOOLS_DIR)
INSTALLER_PATH = os.path.join(REPO_ROOT, "unio-install.sh")

REPO = "owner/repo"
OWNER = "owner"
ISSUE = 5
PROJECT = 3
ISSUE_ID = "I_issue_000005"
PROJECT_ID = "PVT_project_000003"
REPOSITORY_ID = "R_repository_000001"
ITEM_ID = "PVTI_item_000001"
OTHER_PROJECT_ID = "PVT_project_000099"

# The exact GraphQL selections the module must send, pinned byte for byte
# so a return to a schema-invalid selection (a project owner selected as
# owner{login}, or a mutation payload that asks for project/content
# outside the returned item) fails the tests.
EXPECTED_QUERY = (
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
EXPECTED_MUTATION = (
    "mutation($input:AddProjectV2ItemByIdInput!)"
    "{addProjectV2ItemById(input:$input)"
    "{item{id project{id} content{__typename ... on Issue{id}}}}}"
)

# A temporary stub for the other worker's tools/track-work.py: it proves
# the installed wiring and the shared-namespace contract and performs no
# write of its own.
STUB_WORK = (
    "# temporary stub standing in for the other worker's engine\n"
    "import json\n"
    "\n"
    "\n"
    "def work_main(argv, root, board_plan):\n"
    "    \"\"\"Wiring probe only: report how the runner calls the engine and\n"
    "    optionally delegate one board_plan call; this stub has no write.\"\"\"\n"
    "    report = {\"argv\": list(argv), \"root\": root,\n"
    "              \"board_plan\": callable(board_plan)}\n"
    "    if argv and argv[0] == \"plan\" and callable(board_plan):\n"
    "        facts, apply_callable = board_plan(argv[1], argv[2], argv[3], 30)\n"
    "        report[\"facts_keys\"] = sorted(facts)\n"
    "        report[\"action\"] = facts[\"action\"]\n"
    "        report[\"apply\"] = callable(apply_callable)\n"
    "    print(json.dumps(report, ensure_ascii=True, sort_keys=True))\n"
    "    return 0\n"
)

MISSING = object()

# Anchors inside the generated installer, pinned byte for byte.
APPLY_HELP = (
    "track apply --comment      explicit status-comment apply: requires the\n"
    "                                     preview confirmation digest and a new\n"
    "                                     receipt file; at most one confirmed\n"
    "                                     write, never replayed\n"
)
HELP_BOUND = ("work saving (private local snapshots under coord/saves, "
              "unverified)\n")
DASHBOARD_ARM = (
    "    dashboard) COMPREPLY=( $(compgen -W \"ensure status stop "
    "--project --open-browser --json --help\" -- \"$cur\") );;\n"
)
# Synthetic mode help lines that sit immediately after the apply lines the
# way the complementary mode work places them; the generator must keep
# them byte for byte and place the work help after them.
SYNTHETIC_MODE_HELP = (
    "track mode                 synthetic mode entry for the merge test\n"
    "                                     with continuation lines that must\n"
    "                                     survive byte for byte\n"
)
# A stale duplicated work help entry as a bad merge could leave behind.
STALE_WORK_HELP = (
    "track work                 stale duplicated work help from a bad merge\n"
    "                                     with its own continuation line\n"
)
# Competing track completion arms: the complementary mode work's removed
# completion edit and this checkpoint's own earlier arm.
STALE_TRACK_ARM = (
    "    track)\n"
    "      if [ \"$COMP_CWORD\" -eq 2 ]; then COMPREPLY=( $(compgen -W \"mode preview apply\" -- \"$cur\") ); fi;;\n"
)
OLD_TRACK_ARM = (
    "    track)\n"
    "      if [ \"$COMP_CWORD\" -eq 2 ]; then COMPREPLY=( $(compgen -W \"preview apply work\" -- \"$cur\") )\n"
    "      elif [ \"$COMP_CWORD\" -eq 3 ] && [ \"${COMP_WORDS[2]}\" = work ]; then COMPREPLY=( $(compgen -W \"preview apply\" -- \"$cur\") ); fi;;\n"
)


def read_source(path):
    with open(path, "r", encoding="utf-8") as handle:
        return handle.read()


def load_namespace(stubs=None):
    """tracking-preview first, then track-board, then the stub engine, in
    the same namespace, like the installed runner does."""
    namespace = {"__name__": "unio_tracking_preview_under_test"}
    exec(compile(read_source(HELPER_PATH), HELPER_PATH, "exec"), namespace)
    if stubs is not None:
        stubs.install(namespace)
    exec(compile(read_source(BOARD_PATH), BOARD_PATH, "exec"), namespace)
    exec(compile(STUB_WORK, "<stub track-work>", "exec"), namespace)
    return namespace


def node(item_id=ITEM_ID, project_id=PROJECT_ID, archived=False):
    return {"id": item_id, "isArchived": archived, "project": {"id": project_id}}


def board_read_reply(*, nodes=(), has_next=False, issue_state="OPEN",
                     issue_number=ISSUE, issue_id=ISSUE_ID,
                     repository_id=REPOSITORY_ID, owner_login=OWNER,
                     owner_typ="Organization", project=MISSING,
                     project_id=PROJECT_ID, project_number=PROJECT,
                     project_owner=OWNER, title="Release board",
                     errors=None):
    """One scripted GraphQL query reply; any deviation is built explicitly."""
    if errors is not None:
        return {"errors": errors}
    if project is MISSING:
        project = {"id": project_id, "number": project_number,
                   "title": title, "owner": {"login": project_owner}}
    return {"data": {"repository": {
        "id": repository_id,
        "issue": {
            "id": issue_id, "number": issue_number, "state": issue_state,
            "projectItems": {
                "nodes": [copy.deepcopy(n) for n in nodes],
                "pageInfo": {"hasNextPage": has_next},
            },
        },
        "owner": {"__typename": owner_typ, "login": owner_login,
                  "projectV2": copy.deepcopy(project)},
    }}}


def mutation_reply(*, item_id=ITEM_ID, project_id=PROJECT_ID,
                   issue_id=ISSUE_ID, content_typename="Issue", errors=None):
    """One scripted GraphQL mutation reply in the actual payload shape:
    AddProjectV2ItemByIdPayload exposes only clientMutationId and item,
    so the project and the content sit under the returned item."""
    if errors is not None:
        return {"errors": errors}
    return {"data": {"addProjectV2ItemById": {
        "item": {"id": item_id, "project": {"id": project_id},
                 "content": {"__typename": content_typename, "id": issue_id}},
    }}}


class BoardGh:
    """In-memory gh layer for the board module: only the bound graphql POST
    exists; gh_json and gh_json_list are refused to prove the board module
    never uses them. Read replies and mutation replies are scripted and a
    scripted value may also be an exception instance to raise."""

    def __init__(self, read_reply=None, mutation_reply=None):
        self.read_reply = read_reply
        self.mutation_reply = mutation_reply
        self.read_calls = []
        self.mutation_calls = []
        self.other_calls = []

    def install(self, namespace):
        stub = self

        def gh_api_input(endpoint, method, payload, timeout):
            if endpoint != "graphql" or method != "POST":
                stub.other_calls.append((endpoint, method))
                raise AssertionError(
                    f"stub: unexpected gh api call {endpoint} {method}")
            doc = json.loads(payload.decode("utf-8"))
            if not isinstance(doc, dict) or not isinstance(doc.get("query"), str) \
                    or not isinstance(doc.get("variables"), dict):
                raise AssertionError("stub: unexpected graphql body")
            if doc["query"].startswith("query"):
                stub.read_calls.append((doc, timeout))
                reply = stub.read_reply
                if isinstance(reply, Exception):
                    raise reply
                return copy.deepcopy(reply if reply is not None else {})
            if doc["query"].startswith("mutation"):
                stub.mutation_calls.append((doc, timeout))
                reply = stub.mutation_reply
                if isinstance(reply, Exception):
                    raise reply
                return copy.deepcopy(reply if reply is not None else {})
            raise AssertionError("stub: unexpected graphql body")

        def gh_json(endpoint, timeout):
            stub.other_calls.append(("json", endpoint))
            raise AssertionError(f"stub: unexpected gh json GET {endpoint}")

        def gh_json_list(endpoint, timeout):
            stub.other_calls.append(("list", endpoint))
            raise AssertionError(f"stub: unexpected gh list GET {endpoint}")

        namespace["gh_api_input"] = gh_api_input
        namespace["gh_json"] = gh_json
        namespace["gh_json_list"] = gh_json_list
        return namespace


class BoardCase(unittest.TestCase):
    def plan(self, stubs, repo=REPO, issue=ISSUE, project=PROJECT,
             timeout=30):
        namespace = load_namespace(stubs)
        return namespace, namespace["board_plan"](repo, issue, project,
                                                  timeout)

    def refuse(self, stubs, message_part, **kwargs):
        namespace = load_namespace(stubs)
        with self.assertRaises(namespace["TrackingError"]) as caught:
            namespace["board_plan"](kwargs.pop("repo", REPO),
                                    kwargs.pop("issue", ISSUE),
                                    kwargs.pop("project", PROJECT),
                                    kwargs.pop("timeout", 30))
        self.assertIn(message_part, str(caught.exception))


class BoardPlanTests(BoardCase):
    def test_add_plan_shape(self):
        stubs = BoardGh(read_reply=board_read_reply())
        ns, (facts, apply_callable) = self.plan(stubs)
        self.assertEqual(set(facts), {"action", "proposed", "binding"})
        self.assertEqual(facts["action"], "add")
        self.assertTrue(callable(apply_callable))
        self.assertEqual(len(stubs.read_calls), 1)
        self.assertEqual(stubs.mutation_calls, [])
        query, timeout = stubs.read_calls[0]
        self.assertEqual(timeout, 30)
        self.assertEqual(query["query"], EXPECTED_QUERY)
        self.assertNotIn("owner{login}", query["query"])
        self.assertEqual(query["variables"],
                         {"owner": OWNER, "name": "repo", "issueNumber": ISSUE,
                          "projectNumber": PROJECT})

    def test_add_proposed_fields(self):
        stubs = BoardGh(read_reply=board_read_reply())
        ns, (facts, _) = self.plan(stubs)
        self.assertEqual(facts["proposed"], {
            "issue": ISSUE, "issue_state": "open", "project": PROJECT,
            "project_owner": OWNER, "project_title": "Release board",
        })

    def test_add_binding_is_private_and_serializable(self):
        stubs = BoardGh(read_reply=board_read_reply(nodes=[node(project_id=OTHER_PROJECT_ID)]))
        ns, (facts, _) = self.plan(stubs)
        binding = facts["binding"]
        self.assertEqual(binding["repo"], REPO)
        self.assertEqual(binding["issue"], {"number": ISSUE, "id": ISSUE_ID})
        self.assertEqual(binding["project"]["id"], PROJECT_ID)
        self.assertEqual(binding["project"]["owner"], OWNER)
        self.assertEqual(len(binding["membership"]), 1)
        self.assertEqual(binding["action"], "add")
        self.assertRegex(binding["mutation_sha256"], r"[0-9a-f]{64}")
        encoded = json.dumps(binding, ensure_ascii=True, sort_keys=True)
        self.assertIsInstance(encoded, str)
        decoded = json.loads(encoded)
        self.assertEqual(decoded["schema_version"], 1)
        self.assertEqual(decoded["kind"], "board")

    def test_add_apply_mutates_once_and_verifies(self):
        stubs = BoardGh(read_reply=board_read_reply(),
                        mutation_reply=mutation_reply())
        ns, (facts, apply_callable) = self.plan(stubs)
        self.assertIs(apply_callable(), True)
        self.assertEqual(len(stubs.mutation_calls), 1)
        body, timeout = stubs.mutation_calls[0]
        self.assertEqual(body["query"], EXPECTED_MUTATION)
        self.assertIn("addProjectV2ItemById", body["query"])
        self.assertEqual(body["variables"],
                         {"input": {"projectId": PROJECT_ID,
                                    "contentId": ISSUE_ID}})

    def test_none_action_when_already_present(self):
        stubs = BoardGh(read_reply=board_read_reply(nodes=[node()]))
        ns, (facts, apply_callable) = self.plan(stubs)
        self.assertEqual(facts["action"], "none")
        self.assertEqual(stubs.mutation_calls, [])
        with self.assertRaises(ns["TrackingError"]):
            apply_callable()
        self.assertEqual(stubs.mutation_calls, [])

    def test_archived_match_refused(self):
        stubs = BoardGh(read_reply=board_read_reply(nodes=[node(archived=True)]))
        self.refuse(stubs, "archived item")

    def test_ambiguous_two_live_matches_refused(self):
        stubs = BoardGh(read_reply=board_read_reply(
            nodes=[node(item_id=ITEM_ID), node(item_id="PVTI_item_2")]))
        self.refuse(stubs, "ambiguous")

    def test_closed_issue_refused(self):
        stubs = BoardGh(read_reply=board_read_reply(issue_state="CLOSED"))
        self.refuse(stubs, "is not open")

    def test_issue_number_mismatch_refused(self):
        stubs = BoardGh(read_reply=board_read_reply(issue_number=6))
        self.refuse(stubs, "different issue number")

    def test_missing_issue_refused(self):
        stubs = BoardGh(read_reply={"data": {"repository": {
            "id": REPOSITORY_ID,
            "issue": None,
            "owner": {"__typename": "Organization", "login": OWNER,
                      "projectV2": None},
        }}})
        self.refuse(stubs, "was not found")

    def test_repo_owner_mismatch_refused(self):
        stubs = BoardGh(read_reply=board_read_reply(owner_login="other"))
        self.refuse(stubs, "does not match the tracked repository owner")

    def test_project_owner_mismatch_refused(self):
        stubs = BoardGh(read_reply=board_read_reply(project_owner="other"))
        self.refuse(stubs, "is not owned by the owner account")

    def test_project_number_mismatch_refused(self):
        stubs = BoardGh(read_reply=board_read_reply(project_number=4))
        self.refuse(stubs, "different project number")

    def test_missing_project_refused(self):
        stubs = BoardGh(read_reply=board_read_reply(project=None))
        self.refuse(stubs, "project scope")

    def test_user_project_supported(self):
        stubs = BoardGh(read_reply=board_read_reply(owner_typ="User"))
        ns, (facts, apply_callable) = self.plan(stubs)
        self.assertEqual(facts["action"], "add")

    def test_graphql_errors_refused(self):
        stubs = BoardGh(read_reply={"errors": [{"message": "FORBIDDEN"}]})
        self.refuse(stubs, "refused with errors")

    def test_insufficient_scopes_error_is_an_owner_facing_refusal(self):
        stubs = BoardGh(read_reply={"errors": [
            {"type": "INSUFFICIENT_SCOPES",
             "message": "raw upstream token detail"}]})
        ns = load_namespace(stubs)
        with self.assertRaises(ns["TrackingError"]) as caught:
            ns["board_plan"](REPO, ISSUE, PROJECT, 30)
        self.assertNotIsInstance(caught.exception, ns["UnknownOutcome"])
        message = str(caught.exception)
        self.assertIn("INSUFFICIENT_SCOPES", message)
        self.assertIn("gh auth refresh -h github.com -s project", message)
        self.assertNotIn("raw upstream token detail", message)
        self.assertEqual(stubs.mutation_calls, [])

    def test_insufficient_scopes_in_error_message_is_refused(self):
        stubs = BoardGh(read_reply={"errors": [
            {"message": "INSUFFICIENT_SCOPES: raw upstream detail"}]})
        ns = load_namespace(stubs)
        with self.assertRaises(ns["TrackingError"]) as caught:
            ns["board_plan"](REPO, ISSUE, PROJECT, 30)
        self.assertNotIsInstance(caught.exception, ns["UnknownOutcome"])
        message = str(caught.exception)
        self.assertIn("gh auth refresh -h github.com -s project", message)
        self.assertNotIn("raw upstream detail", message)

    def test_incomplete_page_refused(self):
        stubs = BoardGh(read_reply=board_read_reply(nodes=[node()], has_next=True))
        self.refuse(stubs, "incomplete pages are refused")

    def test_malformed_node_refused(self):
        raw = node()
        del raw["isArchived"]
        stubs = BoardGh(read_reply=board_read_reply(nodes=[raw]))
        self.refuse(stubs, "malformed")

    def test_malformed_membership_refused(self):
        reply = board_read_reply()
        reply["data"]["repository"]["issue"]["projectItems"] = {"nodes": []}
        stubs = BoardGh(read_reply=reply)
        self.refuse(stubs, "malformed")

    def test_read_transport_failure_is_a_refusal(self):
        stubs = BoardGh()
        ns = load_namespace(stubs)
        stubs.read_reply = ns["UnknownOutcome"]("transport")
        with self.assertRaises(ns["TrackingError"]) as caught:
            ns["board_plan"](REPO, ISSUE, PROJECT, 30)
        self.assertNotIsInstance(caught.exception, ns["UnknownOutcome"])
        message = str(caught.exception)
        self.assertIn("refused and nothing was attempted", message)
        self.assertIn("one possible reason", message)
        self.assertIn("read the repository", message)
        self.assertIn("project", message)
        self.assertNotIn("gh auth refresh", message)
        self.assertNotIn("INSUFFICIENT_SCOPES", message)
        self.assertEqual(len(stubs.read_calls), 1)
        self.assertEqual(stubs.mutation_calls, [])

    def test_gh_nonzero_scope_failure_hides_the_reply_as_transport(self):
        # Real gh exits nonzero whenever the GraphQL reply carries errors,
        # an INSUFFICIENT_SCOPES reply included, so gh_api_input raises
        # UnknownOutcome and the reply never reaches this module. The
        # refusal is the static transport message: permissions are named
        # as one possible reason, never assumed to be the cause, and no
        # permission is requested just to preview.
        stubs = BoardGh()
        ns = load_namespace(stubs)
        stubs.read_reply = ns["UnknownOutcome"](
            "gh: GraphQL: INSUFFICIENT_SCOPES raw upstream token detail")
        with self.assertRaises(ns["TrackingError"]) as caught:
            ns["board_plan"](REPO, ISSUE, PROJECT, 30)
        self.assertNotIsInstance(caught.exception, ns["UnknownOutcome"])
        message = str(caught.exception)
        self.assertIn("refused and nothing was attempted", message)
        self.assertIn("one possible reason", message)
        self.assertNotIn("INSUFFICIENT_SCOPES", message)
        self.assertNotIn("raw upstream token detail", message)
        self.assertNotIn("gh auth refresh", message)
        self.assertEqual(len(stubs.read_calls), 1)
        self.assertEqual(stubs.mutation_calls, [])

    def test_invalid_inputs_refused_without_any_call(self):
        ns = load_namespace()
        stubs = BoardGh()
        stubs.install(ns)
        for repo, issue, project, timeout in (
                ("no-slash", ISSUE, PROJECT, 30),
                ("owner/../repo", ISSUE, PROJECT, 30),
                (REPO, 0, PROJECT, 30),
                (REPO, -1, PROJECT, 30),
                (REPO, True, PROJECT, 30),
                (REPO, "5", PROJECT, 30),
                (REPO, ISSUE, 0, 30),
                (REPO, ISSUE, PROJECT, 0),
                (REPO, ISSUE, PROJECT, 601),
                (REPO, ISSUE, PROJECT, False),
        ):
            with self.assertRaises(ns["TrackingError"], msg=f"{repo} {issue}"):
                ns["board_plan"](repo, issue, project, timeout)
        self.assertEqual(stubs.read_calls, [])
        self.assertEqual(stubs.mutation_calls, [])
        self.assertEqual(stubs.other_calls, [])


class BoardApplyTests(BoardCase):
    def apply(self, stubs):
        namespace = load_namespace(stubs)
        facts, apply_callable = namespace["board_plan"](REPO, ISSUE, PROJECT, 30)
        return namespace, apply_callable

    def test_bad_content_id_is_unknown(self):
        stubs = BoardGh(read_reply=board_read_reply(),
                        mutation_reply=mutation_reply(issue_id="I_other"))
        ns, apply_callable = self.apply(stubs)
        with self.assertRaises(ns["UnknownOutcome"]):
            apply_callable()

    def test_wrong_project_id_is_unknown(self):
        stubs = BoardGh(read_reply=board_read_reply(),
                        mutation_reply=mutation_reply(project_id=OTHER_PROJECT_ID))
        ns, apply_callable = self.apply(stubs)
        with self.assertRaises(ns["UnknownOutcome"]):
            apply_callable()

    def test_mutation_errors_are_unknown(self):
        stubs = BoardGh(read_reply=board_read_reply(),
                        mutation_reply={"errors": [{"message": "x"}]})
        ns, apply_callable = self.apply(stubs)
        with self.assertRaises(ns["UnknownOutcome"]):
            apply_callable()

    def test_mutation_transport_failure_is_unknown(self):
        stubs = BoardGh(read_reply=board_read_reply())
        ns = load_namespace(stubs)
        stubs.mutation_reply = ns["UnknownOutcome"]("transport")
        facts, apply_callable = ns["board_plan"](REPO, ISSUE, PROJECT, 30)
        with self.assertRaises(ns["UnknownOutcome"]):
            apply_callable()

    def test_non_issue_content_is_unknown(self):
        stubs = BoardGh(read_reply=board_read_reply(),
                        mutation_reply=mutation_reply(content_typename="PullRequest"))
        ns, apply_callable = self.apply(stubs)
        with self.assertRaises(ns["UnknownOutcome"]):
            apply_callable()

    def test_prior_payload_level_shape_is_unknown(self):
        stubs = BoardGh(read_reply=board_read_reply(),
                        mutation_reply={"data": {"addProjectV2ItemById": {
                            "item": {"id": ITEM_ID},
                            "project": {"id": PROJECT_ID},
                            "content": {"__typename": "Issue",
                                        "id": ISSUE_ID}}}})
        ns, apply_callable = self.apply(stubs)
        with self.assertRaises(ns["UnknownOutcome"]):
            apply_callable()

    def test_item_without_project_or_content_is_unknown(self):
        stubs = BoardGh(read_reply=board_read_reply(),
                        mutation_reply={"data": {"addProjectV2ItemById":
                                                 {"item": {"id": ITEM_ID}}}})
        ns, apply_callable = self.apply(stubs)
        with self.assertRaises(ns["UnknownOutcome"]):
            apply_callable()

    def test_unknown_message_demands_manual_recheck_and_no_replay(self):
        stubs = BoardGh(read_reply=board_read_reply(),
                        mutation_reply={"errors": [{"message": "raw"}]})
        ns, apply_callable = self.apply(stubs)
        with self.assertRaises(ns["UnknownOutcome"]) as caught:
            apply_callable()
        message = str(caught.exception)
        self.assertIn("recheck", message)
        self.assertIn("never replay", message)
        self.assertNotIn("raw", message)


class SharedNamespaceTests(unittest.TestCase):
    def test_load_makes_no_gh_call(self):
        stubs = BoardGh()
        load_namespace(stubs)
        self.assertEqual(stubs.read_calls, [])
        self.assertEqual(stubs.mutation_calls, [])
        self.assertEqual(stubs.other_calls, [])

    def test_stub_engine_delegates_to_board_plan(self):
        stubs = BoardGh(read_reply=board_read_reply())
        ns = load_namespace(stubs)
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = ns["work_main"](["plan", REPO, ISSUE, PROJECT], "", ns["board_plan"])
        self.assertEqual(code, 0)
        report = json.loads(out.getvalue())
        self.assertTrue(report["board_plan"])
        self.assertEqual(report["action"], "add")
        self.assertEqual(report["facts_keys"], ["action", "binding", "proposed"])
        self.assertTrue(report["apply"])
        self.assertEqual(len(stubs.read_calls), 1)


class InstallerWiringTests(unittest.TestCase):
    """The generator is exercised only inside a temporary copy of the tree
    with a stub work engine; the repository's own unio-install.sh, the real
    tools and nothing installed are never touched."""

    BEGIN = '# BEGIN EMBEDDED TRACK WORK\n'
    END = '# END EMBEDDED TRACK WORK\n'
    TP_BEGIN = '# BEGIN EMBEDDED TRACKING PREVIEW\n'
    TP_END = '# END EMBEDDED TRACKING PREVIEW\n'

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="unio-track-board-test-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        os.makedirs(os.path.join(self.tmp, "tools"))
        for rel in ("unio-install.sh", "tools/tracking-preview.py",
                    "tools/track-board.py", "tools/embed-track-work.py",
                    "tools/embed-tracking-preview.py"):
            shutil.copy2(os.path.join(REPO_ROOT, rel),
                         os.path.join(self.tmp, rel))
        with open(os.path.join(self.tmp, "tools", "track-work.py"), "w",
                  encoding="utf-8") as handle:
            handle.write(STUB_WORK)

    def installer_text(self):
        return read_source(os.path.join(self.tmp, "unio-install.sh"))

    def run_generator(self, *args):
        return subprocess.run(
            [sys.executable, "-B",
             os.path.join(self.tmp, "tools", "embed-track-work.py"), *args],
            capture_output=True, text=True)

    def generate(self):
        proc = self.run_generator()
        self.assertEqual(proc.returncode, 0, proc.stderr)
        return self.installer_text()

    def test_refresh_then_check_is_byte_identical(self):
        first = self.generate()
        second = self.generate()
        self.assertEqual(first, second)
        proc = self.run_generator("--check")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("byte-identical", proc.stdout)

    def test_second_generation_with_populated_installer(self):
        """Reproduction of the release replay: the first generation
        populates the fixture exactly like the release does - and is a
        refresh in a base whose installer already shipped populated -
        and a second generation against that populated installer must be
        byte-identical, keep the block separate, leave --check green and
        still run the real dispatch through to the engine."""
        first = self.generate()
        self.assert_block_structure(first)
        second = self.generate()
        self.assertEqual(second, first)
        proc = self.run_generator("--check")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        script = self.block_harness("echo /tmp/unio-fake-root")
        proc = self.run_bash(script, "track", "work", "preview", "board",
                            "--json")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertNotIn("dispatch-reached", proc.stdout)
        report = json.loads(proc.stdout)
        self.assertEqual(report["argv"], ["preview", "board", "--json"])
        self.assertEqual(report["root"], "/tmp/unio-fake-root")
        self.assertTrue(report["board_plan"])

    def test_check_detects_drift(self):
        self.generate()
        path = os.path.join(self.tmp, "unio-install.sh")
        with open(path, "r", encoding="utf-8") as handle:
            text = handle.read()
        with open(path, "w", encoding="utf-8") as handle:
            handle.write(text.replace("track_board_source() {",
                                      "track_board_source()  {", 1))
        proc = self.run_generator("--check")
        self.assertNotEqual(proc.returncode, 0)

    def test_generator_refuses_a_missing_engine(self):
        os.remove(os.path.join(self.tmp, "tools", "track-work.py"))
        proc = self.run_generator()
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("track-work.py", proc.stderr)

    def assert_block_structure(self, generated):
        """The work block is separate from the tracking preview block,
        stays outside onboarding and never touches the existing track
        dispatch."""
        self.assertEqual(generated.count(self.BEGIN), 1)
        self.assertEqual(generated.count(self.END), 1)
        self.assertLess(generated.index(self.TP_END), generated.index(self.BEGIN))
        self.assertLess(generated.index(self.END),
                        generated.index('# BEGIN EMBEDDED ONBOARDING\n'))
        self.assertEqual(generated.count('  track)    shift; cmd_track "$@";;\n'), 1)
        self.assertEqual(generated.count('cmd_track() {\n'), 1)

    def test_block_is_separate_and_dispatch_untouched(self):
        original = read_source(INSTALLER_PATH)
        generated = self.generate()
        self.assert_block_structure(generated)
        tp = slice(original.index(self.TP_BEGIN),
                   original.index(self.TP_END) + len(self.TP_END))
        placed = slice(generated.index(self.TP_BEGIN),
                       generated.index(self.TP_END) + len(self.TP_END))
        self.assertEqual(original[tp], generated[placed])
        # The text between the work block and the apply help entry is
        # untouched original text. Whatever the repository shipped - the
        # bare installer, or one already carrying the populated work
        # block - the original's own block is never mistaken for such
        # text: the untouched span starts past it.
        if self.BEGIN in original:
            original_tail = original.index(self.END) + len(self.END)
        else:
            original_tail = original.index(self.TP_END) + len(self.TP_END)
        tail_start = generated.index(self.END) + len(self.END)
        help_anchor = ('track apply --comment      explicit status-comment '
                       'apply: requires the\n')
        span = original.index(help_anchor) - original_tail
        self.assertGreater(span, 0)
        self.assertEqual(original[original_tail:original_tail + span],
                         generated[tail_start:tail_start + span])

    def test_help_and_completion_added(self):
        generated = self.generate()
        self.assertIn("track work                 bounded GitHub project work",
                      generated)
        self.assertIn("'unio track work preview status --issue N --text ...'",
                      generated)
        self.assertIn("--confirm HEX --receipt FILE", generated)
        self.assertIn('license help supervisor track"', generated)
        self.assertEqual(generated.count("    track)\n"), 1)
        self.assertIn('"mode preview apply work"', generated)
        self.assertIn('"off lightweight standard full"', generated)
        self.assertIn('"status board"', generated)
        self.assertIn('"--repo --release --issue', generated)

    def inject_after(self, anchor, addition):
        """Place addition right after the anchor inside the temporary
        installer, the way the complementary mode work lands its lines."""
        self.assertIn(anchor, self.installer_text())
        path = os.path.join(self.tmp, "unio-install.sh")
        with open(path, "r", encoding="utf-8") as handle:
            text = handle.read()
        with open(path, "w", encoding="utf-8") as handle:
            handle.write(text.replace(anchor, anchor + addition, 1))

    def help_entries(self, generated):
        """The column-zero entries between the apply entry and the next
        help section, in order."""
        begin = generated.index(APPLY_HELP) + len(APPLY_HELP)
        stop = generated.index(HELP_BOUND)
        return [line.split()[:2] for line in generated[begin:stop].split("\n")
                if line.startswith("track ")]

    def reset_to_real(self):
        """Put the repository's unio-install.sh back into the temporary
        copy, exactly as shipped."""
        shutil.copy2(INSTALLER_PATH, os.path.join(self.tmp, "unio-install.sh"))

    def strip_to_baseline(self):
        """Normalize the temporary installer into the stripped baseline
        fixture: the embedded work block, the work help entry, any track
        mode entry, every track completion arm and the track word in the
        completion command list are removed, reproducing the bare
        installer as it looked before either track work landed. Only
        this temporary copy is ever normalized; real-installer tests use
        the repository's unio-install.sh exactly as shipped."""
        path = os.path.join(self.tmp, "unio-install.sh")
        text = read_source(path)
        if self.BEGIN in text:
            left, rest = text.split(self.BEGIN, 1)
            _, right = rest.split(self.END, 1)
            text = left + right
        lines = text.split("\n")
        anchor = APPLY_HELP.splitlines()
        starts = [i for i in range(len(lines) - len(anchor) + 1)
                  if lines[i:i + len(anchor)] == anchor]
        self.assertEqual(len(starts), 1)
        bound = HELP_BOUND.rstrip("\n")
        self.assertIn(bound, lines)
        begin = starts[0] + len(anchor)
        stop = lines.index(bound)
        self.assertGreater(stop, begin)
        kept = []
        i = begin
        while i < stop:
            if lines[i].startswith(("track work", "track mode")):
                i += 1
                while i < stop and lines[i].startswith(" "):
                    i += 1
                continue
            kept.append(lines[i])
            i += 1
        lines[begin:stop] = kept
        kept = []
        i = 0
        while i < len(lines):
            if lines[i].startswith("    track)"):
                end = i
                while end < len(lines) and end - i < 32 \
                        and not lines[end].rstrip().endswith(";;"):
                    end += 1
                self.assertLess(end, len(lines))
                self.assertLess(end - i, 32)
                i = end + 1
                continue
            kept.append(lines[i])
            i += 1
        text = "\n".join(kept).replace(
            'close-run version license help supervisor track"',
            'close-run version license help supervisor"', 1)
        with open(path, "w", encoding="utf-8") as handle:
            handle.write(text)
        return text

    def mode_entry_text(self, text):
        """The real `track mode` help entry inside the help window - the
        entry line plus its continuation lines - or None when the
        fixture carries no mode entry; the synthetic lines are injected
        only into such a fixture, never in front of a real one."""
        begin = text.index(APPLY_HELP) + len(APPLY_HELP)
        stop = text.index(HELP_BOUND)
        lines = text[begin:stop].split("\n")
        for i, line in enumerate(lines):
            if line.startswith("track mode"):
                end = i + 1
                while end < len(lines) and lines[end].startswith(" "):
                    end += 1
                return "\n".join(lines[i:end]) + "\n"
        return None

    def assert_work_help_window(self, generated, start):
        """The work help entry carries the public example and the apply
        requirements between start and the next help section."""
        window = generated[start:generated.index(HELP_BOUND)]
        self.assertIn("'unio track work preview status --issue N --text ...'",
                      window)
        self.assertIn("--confirm HEX --receipt FILE", window)

    def assert_refresh_is_stable(self, generated):
        """A repeated generation is byte-identical and --check is
        green."""
        self.assertEqual(self.generate(), generated)
        proc = self.run_generator("--check")
        self.assertEqual(proc.returncode, 0, proc.stderr)

    def test_mode_help_present_places_work_help_after_mode(self):
        # The synthetic regression runs on the stripped baseline, which
        # holds no mode entry of its own; the real fixture is asserted
        # as shipped - with its real mode entry once the release
        # carries one, and with the work help directly after the apply
        # entry before that.
        with self.subTest(fixture="stripped baseline with synthetic mode"):
            self.strip_to_baseline()
            self.inject_after(APPLY_HELP, SYNTHETIC_MODE_HELP)
            generated = self.generate()
            at = generated.index(APPLY_HELP) + len(APPLY_HELP)
            self.assertTrue(generated.startswith(SYNTHETIC_MODE_HELP, at),
                            "the mode lines must sit right after the apply entry")
            self.assertEqual(generated.count(SYNTHETIC_MODE_HELP), 1)
            self.assertEqual(self.help_entries(generated),
                             [["track", "mode"], ["track", "work"]])
            self.assert_work_help_window(
                generated, at + len(SYNTHETIC_MODE_HELP))
            self.assert_refresh_is_stable(generated)
        with self.subTest(fixture="real installer"):
            self.reset_to_real()
            original = read_source(INSTALLER_PATH)
            mode = self.mode_entry_text(original)
            generated = self.generate()
            at = generated.index(APPLY_HELP) + len(APPLY_HELP)
            if mode is not None:
                self.assertTrue(generated.startswith(mode, at),
                                "the real mode entry must stay right after "
                                "the apply entry")
                self.assertEqual(generated.count(mode), 1)
                self.assertEqual(self.help_entries(generated),
                                 [["track", "mode"], ["track", "work"]])
                self.assert_work_help_window(generated, at + len(mode))
            else:
                self.assertTrue(generated.startswith("track work", at))
                self.assertEqual(self.help_entries(generated),
                                 [["track", "work"]])
                self.assert_work_help_window(generated, at)
            self.assert_refresh_is_stable(generated)

    def test_stale_work_help_is_removed_and_repositioned(self):
        with self.subTest(fixture="stripped baseline with synthetic mode"):
            self.strip_to_baseline()
            self.inject_after(APPLY_HELP, STALE_WORK_HELP + SYNTHETIC_MODE_HELP)
            generated = self.generate()
            self.assertNotIn(STALE_WORK_HELP, generated)
            self.assertEqual(self.help_entries(generated),
                             [["track", "mode"], ["track", "work"]])
            self.assertEqual(generated.count(SYNTHETIC_MODE_HELP), 1)
            self.assert_refresh_is_stable(generated)
        with self.subTest(fixture="real installer"):
            self.reset_to_real()
            original = read_source(INSTALLER_PATH)
            mode = self.mode_entry_text(original)
            self.inject_after(APPLY_HELP, STALE_WORK_HELP)
            generated = self.generate()
            self.assertNotIn(STALE_WORK_HELP, generated)
            if mode is not None:
                self.assertEqual(self.help_entries(generated),
                                 [["track", "mode"], ["track", "work"]])
                self.assertEqual(generated.count(mode), 1)
            else:
                self.assertEqual(self.help_entries(generated),
                                 [["track", "work"]])
            self.assert_refresh_is_stable(generated)

    def test_competing_track_completion_arms_are_replaced(self):
        self.inject_after(DASHBOARD_ARM, STALE_TRACK_ARM + OLD_TRACK_ARM)
        generated = self.generate()
        self.assertNotIn(STALE_TRACK_ARM, generated)
        self.assertNotIn(OLD_TRACK_ARM, generated)
        self.assertEqual(generated.count("    track)\n"), 1)
        self.assertIn('"mode preview apply work"', generated)
        self.assertEqual(self.generate(), generated)
        proc = self.run_generator("--check")
        self.assertEqual(proc.returncode, 0, proc.stderr)

    def run_tracking_generator(self, *args):
        return subprocess.run(
            [sys.executable, "-B",
             os.path.join(self.tmp, "tools", "embed-tracking-preview.py"),
             *args],
            capture_output=True, text=True)

    def test_tracking_generator_check_is_untouched(self):
        self.generate()
        proc = self.run_tracking_generator("--check")
        self.assertEqual(proc.returncode, 0,
                         proc.stderr + proc.stdout)

    def assert_two_stable_regeneration_cycles(self):
        """After a tracking-generator run, two successive regeneration
        cycles - work generator, then tracking generator - must leave a
        byte-identical installer and both --check runs green."""
        cycles = []
        for _ in range(2):
            self.generate()
            proc = self.run_tracking_generator()
            self.assertEqual(proc.returncode, 0, proc.stderr)
            cycles.append(self.installer_text())
        self.assertEqual(cycles[0], cycles[1])
        for check in (self.run_tracking_generator("--check"),
                      self.run_generator("--check")):
            self.assertEqual(check.returncode, 0, check.stderr)

    def test_mode_merge_keeps_both_generators_stable(self):
        # On the real fixture the real mode entry - the complementary
        # mode work's, preserved byte for byte - survives a refresh of
        # both generators; the stripped baseline carries the synthetic
        # bad-merge regression instead: embed-track-work.py keeps the
        # injected placeholder on its own, and the mode-aware tracking
        # generator then rewrites that placeholder back to the canonical
        # real mode, while the original pre-mode generator leaves the
        # dummy exactly as it found it.
        with self.subTest(fixture="stripped baseline with synthetic mode"):
            self.strip_to_baseline()
            self.inject_after(APPLY_HELP, SYNTHETIC_MODE_HELP)
            first = self.generate()
            # The work generator alone must preserve the synthetic
            # version byte for byte.
            self.assertEqual(first.count(SYNTHETIC_MODE_HELP), 1)
            self.assertEqual(self.mode_entry_text(first),
                             SYNTHETIC_MODE_HELP)
            real_mode = self.mode_entry_text(read_source(INSTALLER_PATH))
            proc = self.run_tracking_generator()
            self.assertEqual(proc.returncode, 0, proc.stderr)
            after = self.installer_text()
            if real_mode is not None:
                # The mode-aware generator owns the canonical entry and
                # rewrites only the synthetic placeholder back to it.
                self.assertEqual(self.mode_entry_text(after), real_mode)
                self.assertEqual(first.replace(SYNTHETIC_MODE_HELP,
                                               real_mode, 1), after)
            else:
                # The original pre-mode generator preserves the dummy.
                self.assertEqual(self.mode_entry_text(after),
                                 SYNTHETIC_MODE_HELP)
                self.assertEqual(after.count(SYNTHETIC_MODE_HELP), 1)
                self.assertEqual(after, first)
            self.assert_two_stable_regeneration_cycles()
        with self.subTest(fixture="real installer"):
            self.reset_to_real()
            first = self.generate()
            proc = self.run_tracking_generator()
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertEqual(self.installer_text(), first)
            for check in (self.run_tracking_generator("--check"),
                          self.run_generator("--check")):
                self.assertEqual(check.returncode, 0, check.stderr)

    def completion_probe(self):
        """The generated bash completion function plus a probe that
        records what _unio offers for one command line."""
        generated = self.generate()
        start = generated.index("# bash completion for unio")
        stop = generated.index("\nCOMPLETION_EOF\n")
        return (
            generated[start:stop]
            + "\nprobe() {\n"
            + "  COMP_WORDS=(\"$@\")\n"
            + "  COMP_CWORD=$(( $# - 1 ))\n"
            + "  COMPREPLY=()\n"
            + "  _unio\n"
            + "  printf '%s\\n' \"${COMPREPLY[@]}\"\n"
            + "}\n"
        )

    def run_probe(self, script, *words):
        proc = subprocess.run(
            ["bash", "-c", script + '\nprobe "$@"', "unio-probe", *words],
            capture_output=True, text=True)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        return proc.stdout

    def test_generated_completion_offers_mode_preview_apply_work(self):
        script = self.completion_probe()
        for words, expected in (
                (("unio", "track", ""),
                 {"mode", "preview", "apply", "work"}),
                (("unio", "track", "mode", ""),
                 {"off", "lightweight", "standard", "full"}),
                (("unio", "track", "work", ""), {"preview", "apply"}),
                (("unio", "track", "work", "preview", ""),
                 {"status", "board"}),
                (("unio", "track", "work", "apply", ""),
                 {"status", "board"})):
            out = self.run_probe(script, *words)
            self.assertEqual(set(out.split()), expected, f"{words}: {out}")

    def test_generated_completion_preserves_release_options(self):
        script = self.completion_probe()
        out = self.run_probe(script, "unio", "track", "preview", "")
        self.assertIn("--repo", out.split())
        self.assertIn("--release", out.split())
        self.assertIn("--issue", out.split())
        out = self.run_probe(script, "unio", "track", "apply", "")
        self.assertIn("--confirm", out.split())
        self.assertIn("--receipt", out.split())
        self.assertIn("--release", out.split())

    def test_installed_runtime_passes_bash_syntax(self):
        generated = self.generate()
        start = '  cat > "$BIN_DIR/unio" <<\'UNIO_BIN_EOF\'\n'
        head, _, rest = generated.partition(start)
        self.assertTrue(_, "runtime heredoc start missing")
        runtime, _, _ = rest.partition("\nUNIO_BIN_EOF\n")
        path = os.path.join(self.tmp, "unio-runtime-under-test.sh")
        with open(path, "w", encoding="utf-8") as handle:
            handle.write(runtime)
        proc = subprocess.run(["bash", "-n", path], capture_output=True,
                              text=True)
        self.assertEqual(proc.returncode, 0, proc.stderr)

    def block_harness(self, root_shell):
        generated = self.generate()
        tp_start = generated.index(self.TP_BEGIN)
        tp_end = generated.index(self.TP_END) + len(self.TP_END)
        start = generated.index(self.BEGIN) + len(self.BEGIN)
        end = generated.index(self.END)
        return (
            "set -euo pipefail\n"
            "find_root() { %s; }\n" % root_shell
            + generated[tp_start:tp_end]
            + "\n" + generated[start:end]
            + "\necho dispatch-reached\n"
        )

    def run_bash(self, script, *args):
        return subprocess.run(["bash", "-c", script, "unio", *args],
                              capture_output=True, text=True)

    def test_installed_intercept_runs_the_stub_engine(self):
        script = self.block_harness("echo /tmp/unio-fake-root")
        proc = self.run_bash(script, "track", "work", "preview", "board",
                             "--json")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertNotIn("dispatch-reached", proc.stdout)
        report = json.loads(proc.stdout)
        self.assertEqual(report["argv"], ["preview", "board", "--json"])
        self.assertEqual(report["root"], "/tmp/unio-fake-root")
        self.assertTrue(report["board_plan"])

    def test_installed_intercept_passes_empty_root_without_project(self):
        script = self.block_harness("return 1")
        proc = self.run_bash(script, "track", "work", "apply", "board",
                             "--confirm", "0" * 64)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        report = json.loads(proc.stdout)
        self.assertEqual(report["root"], "")
        self.assertEqual(report["argv"][0], "apply")

    def test_installed_intercept_matches_only_exact_words(self):
        script = self.block_harness("echo /tmp/unio-fake-root")
        for args in (("track", "preview"), ("work",), ("track", "worker"),
                     ("tracking", "work")):
            proc = self.run_bash(script, *args)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertEqual(proc.stdout, "dispatch-reached\n")


if __name__ == "__main__":
    unittest.main()
