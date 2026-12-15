#!/usr/bin/env python3
# Unio — Copyright (C) 2026 damt.xyz and contributors
# SPDX-License-Identifier: AGPL-3.0-only; see LICENSE and NOTICE.
"""Offline synthetic tests for the track-work engine (tools/track-work.py).

The engine is loaded exactly like the installer does: the exact source of
tools/tracking-preview.py is exec'd first with __name__ not "__main__",
then tools/track-work.py into the same namespace. The gh layer (gh_json,
gh_json_list, gh_api_input) is replaced with in-memory stubs before any
engine call, so no test ever issues a live call.
"""

import contextlib
import copy
import io
import json
import os
import stat
import sys
import tempfile
import unittest

TOOLS_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "tools")
HELPER_PATH = os.path.join(TOOLS_DIR, "tracking-preview.py")
ENGINE_PATH = os.path.join(TOOLS_DIR, "track-work.py")

REPO = "owner/repo"
API_REPO = "https://api.github.com/repos/owner/repo"
HEX64 = "0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef"
SHA_HEAD = "a" * 40
SHA_BASE = "b" * 40


def read_source(path):
    with open(path, "r", encoding="utf-8") as handle:
        return handle.read()


class GhStubs:
    """In-memory gh layer: scripted responses, strict about surprises.

    A scripted value may be a static document, a list consumed one call
    at a time, or an exception instance to raise. Write replies may be a
    static document or a callable receiving the parsed payload.
    """

    def __init__(self):
        self.json_gets = {}
        self.list_gets = {}
        self.writes = []
        self.get_calls = []
        self.write_calls = []

    def json_get(self, endpoint, doc):
        self.json_gets[endpoint] = doc

    def list_get(self, endpoint, doc):
        self.list_gets[endpoint] = doc

    def expect_write(self, endpoint, method, reply):
        self.writes.append((endpoint, method, reply))

    def install(self, namespace):
        stub = self

        def gh_json(endpoint, timeout):
            stub.get_calls.append(("json", endpoint))
            if endpoint not in stub.json_gets:
                raise namespace["TrackingError"](f"stub: unexpected GET {endpoint}")
            value = stub.json_gets[endpoint]
            if isinstance(value, list):
                if not value:
                    raise namespace["TrackingError"](f"stub: exhausted GET {endpoint}")
                value = value.pop(0)
            if isinstance(value, Exception):
                raise value
            return copy.deepcopy(value)

        def gh_json_list(endpoint, timeout):
            stub.get_calls.append(("list", endpoint))
            if endpoint not in stub.list_gets:
                raise namespace["TrackingError"](f"stub: unexpected GET list {endpoint}")
            value = stub.list_gets[endpoint]
            if isinstance(value, list) and value and isinstance(value[0], list):
                if len(value) == 1:
                    raise namespace["TrackingError"](f"stub: exhausted list GET {endpoint}")
                value = value.pop(0)
            if isinstance(value, Exception):
                raise value
            return copy.deepcopy(value)

        def gh_api_input(endpoint, method, payload, timeout):
            parsed = json.loads(payload.decode("utf-8"))
            stub.write_calls.append((endpoint, method, parsed))
            if not stub.writes:
                raise namespace["TrackingError"]("stub: unexpected write call")
            want_endpoint, want_method, reply = stub.writes.pop(0)
            if (endpoint, method) != (want_endpoint, want_method):
                raise namespace["TrackingError"](
                    f"stub: write mismatch {endpoint} {method}")
            if callable(reply):
                reply = reply(parsed)
            return copy.deepcopy(reply)

        namespace["gh_json"] = gh_json
        namespace["gh_json_list"] = gh_json_list
        namespace["gh_api_input"] = gh_api_input
        return namespace


def load_namespace(stubs=None):
    namespace = {"__name__": "unio_tracking_preview_under_test"}
    exec(compile(read_source(HELPER_PATH), HELPER_PATH, "exec"), namespace)
    if stubs is not None:
        stubs.install(namespace)
    exec(compile(read_source(ENGINE_PATH), ENGINE_PATH, "exec"), namespace)
    return namespace


def run_work(namespace, argv, root, board_plan=None):
    out = io.StringIO()
    err = io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = namespace["work_main"](list(argv), root, board_plan)
    return code, out.getvalue(), err.getvalue()


def issue_doc(number=5, issue_id=501, comments=0, labels=None, milestone=None,
              updated="2026-01-01T00:00:00Z", state="open"):
    doc = {
        "number": number, "id": issue_id, "state": state,
        "repository_url": API_REPO, "user": {"id": 999},
        "updated_at": updated, "comments": comments, "body": "contributor text",
    }
    if labels is not None:
        doc["labels"] = [{"name": name} for name in labels]
    else:
        doc["labels"] = []
    if milestone is not None:
        doc["milestone"] = milestone
    return doc


def comment_doc(comment_id, author_id, body, updated="2026-01-02T00:00:00Z"):
    return {"id": comment_id, "issue_url": f"{API_REPO}/issues/5",
            "user": {"id": author_id}, "body": body, "updated_at": updated}


def pull_doc(number=33, pull_id=3300, ref="feature", author=7, body=None,
             draft=True, repo_full=None, base_ref="main", title="Draft fix"):
    repo_full = REPO if repo_full is None else repo_full
    return {
        "number": number, "id": pull_id, "state": "open", "draft": draft,
        "title": title,
        "user": {"id": author}, "updated_at": "2026-01-03T00:00:00Z",
        "body": body,
        "head": {"ref": ref, "repo": {"full_name": repo_full}},
        "base": {"ref": base_ref, "repo": {"full_name": repo_full}},
    }


def read_receipt(path):
    with open(path, "r", encoding="utf-8") as handle:
        return [json.loads(line) for line in handle if line.strip()]


class TrackWorkCase(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="unio-track-work-")
        self.addCleanup(self.temp.cleanup)
        self.root = self.temp.name

    def make_project(self, mode="standard", repo=REPO, raw=None):
        coord = os.path.join(self.root, "coord")
        os.makedirs(coord, mode=0o700, exist_ok=True)
        path = os.path.join(coord, "tracking.json")
        if raw is None:
            raw = json.dumps({"schema_version": 1, "mode": mode,
                              "repo": None if mode == "off" else repo})
        with open(path, "w", encoding="utf-8") as handle:
            handle.write(raw)
        os.chmod(path, 0o600)
        return path

    def fresh_project(self, mode="standard", stubs=None, raw=None):
        self.make_project(mode=mode, raw=raw)
        return load_namespace(stubs)

    def receipt_path(self, name="receipt.jsonl"):
        return os.path.join(self.temp.name, name)


class UsageTests(TrackWorkCase):
    def test_bad_usage(self):
        ns = self.fresh_project()
        cases = [
            [],
            ["run", "status"],
            ["preview"],
            ["preview", "bogus", "--issue", "5", "--text", "hi"],
            ["preview", "status", "--issue", "5"],
            ["preview", "status", "--text", "hi"],
            ["preview", "status", "--issue", "5", "--text"],
            ["preview", "status", "--issue", "5", "--issue", "6", "--text", "hi"],
            ["preview", "status", "--issue", "5", "--text", "hi", "--json", "--json"],
            ["preview", "status", "--issue", "5", "--text", "hi", "--extra", "x"],
            ["preview", "status", "--issue", "5", "--text", "hi",
             "--confirm", HEX64, "--receipt", self.receipt_path()],
            ["apply", "status", "--issue", "5", "--text", "hi"],
            ["apply", "status", "--issue", "5", "--text", "hi",
             "--confirm", HEX64],
            ["apply", "status", "--issue", "5", "--text", "hi",
             "--receipt", self.receipt_path()],
        ]
        for argv in cases:
            with self.subTest(argv=argv):
                code, _, err = run_work(ns, argv, self.root)
                self.assertEqual(code, 2, (argv, err))
                self.assertIn("usage" if not argv[1:2] else "unio", err)

    def test_repo_argument_refused(self):
        ns = self.fresh_project()
        code, _, err = run_work(
            ns, ["preview", "status", "--repo", "evil/other", "--issue", "5",
                 "--text", "hi"], self.root)
        self.assertEqual(code, 2)
        self.assertIn("never accepted", err)

    def test_option_like_receipt_refused(self):
        ns = self.fresh_project()
        code, _, err = run_work(
            ns, ["apply", "status", "--issue", "5", "--text", "hi",
                 "--confirm", HEX64, "--receipt", "--json"], self.root)
        self.assertEqual(code, 1)
        self.assertIn("option-like", err)


class ConfigTests(TrackWorkCase):
    def run_status(self, ns, root=None):
        return run_work(ns, ["preview", "status", "--issue", "5",
                             "--text", "hi"], root if root is not None else self.root)

    def test_missing_root(self):
        ns = self.fresh_project()
        code, _, err = self.run_status(ns, root="")
        self.assertEqual(code, 1)
        self.assertIn("no project", err)

    def test_missing_config(self):
        ns = self.fresh_project()
        elsewhere = os.path.join(self.temp.name, "elsewhere")
        os.mkdir(elsewhere)
        code, _, err = self.run_status(ns, root=elsewhere)
        self.assertEqual(code, 1)
        self.assertIn("missing or unreadable", err)

    def test_mode_off(self):
        ns = self.fresh_project(mode="off")
        code, _, err = self.run_status(ns)
        self.assertEqual(code, 1)
        self.assertIn("off", err)

    def test_mode_off_with_repo_refused(self):
        ns = self.fresh_project(raw=json.dumps(
            {"schema_version": 1, "mode": "off", "repo": REPO}))
        code, _, err = self.run_status(ns)
        self.assertEqual(code, 1)

    def test_symlink_config_refused(self):
        self.make_project()
        target = os.path.join(self.temp.name, "real.json")
        os.rename(os.path.join(self.root, "coord", "tracking.json"), target)
        link = os.path.join(self.root, "coord", "tracking.json")
        os.symlink(target, link)
        ns = load_namespace()
        code, _, err = self.run_status(ns)
        self.assertEqual(code, 1)

    def test_duplicate_json_key_refused(self):
        ns = self.fresh_project(
            raw='{"schema_version": 1, "mode": "standard", '
                '"repo": "owner/repo", "repo": "owner/repo"}')
        code, _, err = self.run_status(ns)
        self.assertEqual(code, 1)
        self.assertIn("malformed", err)

    def test_unknown_key_refused(self):
        ns = self.fresh_project(raw=json.dumps(
            {"schema_version": 1, "mode": "standard", "repo": REPO,
             "extra": 1}))
        code, _, err = self.run_status(ns)
        self.assertEqual(code, 1)

    def test_wrong_schema_version_refused(self):
        ns = self.fresh_project(raw=json.dumps(
            {"schema_version": 2, "mode": "standard", "repo": REPO}))
        code, _, err = self.run_status(ns)
        self.assertEqual(code, 1)
        self.assertIn("schema_version", err)

    def test_invalid_repo_refused(self):
        ns = self.fresh_project(raw=json.dumps(
            {"schema_version": 1, "mode": "standard", "repo": "no-slash"}))
        code, _, err = self.run_status(ns)
        self.assertEqual(code, 1)

    def test_null_repo_with_standard_refused(self):
        ns = self.fresh_project(raw=json.dumps(
            {"schema_version": 1, "mode": "standard", "repo": None}))
        code, _, err = self.run_status(ns)
        self.assertEqual(code, 1)

    def test_oversized_config_refused(self):
        ns = self.fresh_project(raw=json.dumps(
            {"schema_version": 1, "mode": "standard", "repo": REPO,
             "pad": "x" * 5000}))
        code, _, err = self.run_status(ns)
        self.assertEqual(code, 1)


class ModeGateTests(TrackWorkCase):
    def test_lightweight_allows_status_only(self):
        stubs = GhStubs()
        stubs.json_get("user", {"id": 7})
        stubs.json_get(f"repos/{REPO}/issues/5", issue_doc())
        stubs.list_get(f"repos/{REPO}/issues/5/comments?per_page=100", [])
        ns = self.fresh_project(mode="lightweight", stubs=stubs)
        code, out, err = run_work(ns, ["preview", "status", "--issue", "5",
                                       "--text", "hi", "--json"], self.root)
        self.assertEqual(code, 0, err)
        for argv in (["preview", "draft", "--issue", "5", "--head", "f",
                      "--base", "main", "--title", "t"],
                     ["preview", "milestone", "--issue", "5", "--milestone", "3"],
                     ["preview", "blocker", "--issue", "5", "--text", "hi"],
                     ["preview", "board", "--issue", "5", "--project", "3"]):
            with self.subTest(argv=argv):
                code, _, err = run_work(ns, argv, self.root)
                self.assertEqual(code, 1)
                self.assertIn("requires tracking mode", err)

    def test_standard_blocks_full_ops(self):
        stubs = GhStubs()
        stubs.json_get("user", {"id": 7})
        ns = self.fresh_project(mode="standard", stubs=stubs)
        for argv in (["preview", "blocker", "--issue", "5", "--text", "hi"],
                     ["preview", "board", "--issue", "5", "--project", "3"]):
            with self.subTest(argv=argv):
                code, _, err = run_work(ns, argv, self.root)
                self.assertEqual(code, 1)
                self.assertIn("requires tracking mode 'full'", err)


class StatusFlowTests(TrackWorkCase):
    def script_status(self, stubs, comments=None, comment_count=None):
        stubs.json_get("user", {"id": 7})
        stubs.json_get(f"repos/{REPO}/issues/5", issue_doc(
            comments=comment_count if comment_count is not None
            else (len(comments) if comments else 0)))
        stubs.list_get(f"repos/{REPO}/issues/5/comments?per_page=100",
                      comments or [])

    def test_preview_apply_add(self):
        stubs = GhStubs()
        self.script_status(stubs)
        ns = self.fresh_project(stubs=stubs)
        code, out, err = run_work(
            ns, ["preview", "status", "--issue", "5", "--text",
                 "work started", "--json"], self.root)
        self.assertEqual(code, 0, err)
        report = json.loads(out)
        self.assertEqual(report["state"], "preview")
        self.assertEqual(report["repo"], REPO)
        self.assertEqual(report["operation"], "status")
        self.assertEqual(report["action"], "add")
        self.assertEqual(report["schema_version"], 1)
        self.assertEqual(report["issue"], 5)
        self.assertEqual(len(report["plan_sha256"]), 64)
        self.assertEqual(report["proposed"]["summary"], "work started")
        self.assertIn("work status comment", report["destination"])
        body = ns["work_comment_body"]("status", REPO, 5, "work started")
        self.assertEqual(report["proposed"]["body"], body)

        receipt = self.receipt_path()
        stubs.expect_write(f"repos/{REPO}/issues/5/comments", "POST",
                           lambda payload: {
                               "id": 9001, "user": {"id": 7},
                               "issue_url": f"{API_REPO}/issues/5",
                               "body": payload["body"]})
        code, out, err = run_work(
            ns, ["apply", "status", "--issue", "5", "--text", "work started",
                 "--confirm", report["plan_sha256"], "--receipt", receipt,
                 "--json"], self.root)
        self.assertEqual(code, 0, err)
        applied = json.loads(out)
        self.assertEqual(applied["state"], "applied")
        self.assertEqual(applied["action"], "add")
        self.assertEqual(len(stubs.write_calls), 1)
        endpoint, method, payload = stubs.write_calls[0]
        self.assertEqual((endpoint, method),
                         (f"repos/{REPO}/issues/5/comments", "POST"))
        self.assertNotIn("plan_sha256", payload)
        self.assertEqual(payload["body"], body)
        records = read_receipt(receipt)
        self.assertEqual([r["state"] for r in records],
                         ["pending", "applied"])
        self.assertEqual(records[-1]["comment_id"], 9001)
        self.assertEqual(records[-1]["plan_sha256"], report["plan_sha256"])
        self.assertEqual(stat.S_IMODE(os.stat(receipt).st_mode), 0o600)

    def test_plain_preview_shows_plan(self):
        stubs = GhStubs()
        self.script_status(stubs)
        ns = self.fresh_project(stubs=stubs)
        code, out, err = run_work(
            ns, ["preview", "status", "--issue", "5", "--text",
                 "work started"], self.root)
        self.assertEqual(code, 0, err)
        for needle in ("work preview", f"repository         : {REPO}",
                       "type               : work status comment",
                       "destination        : one maintained work status "
                       "comment on issue #5",
                       "confirmation digest:", "proposed           :",
                       "summary: work started", "action             : add"):
            self.assertIn(needle, out, out)

    def test_stale_confirm_zero_writes(self):
        stubs = GhStubs()
        self.script_status(stubs)
        ns = self.fresh_project(stubs=stubs)
        receipt = self.receipt_path()
        code, out, err = run_work(
            ns, ["apply", "status", "--issue", "5", "--text", "work started",
                 "--confirm", "f" * 64, "--receipt", receipt, "--json"],
            self.root)
        self.assertEqual(code, 1)
        self.assertIn("confirmation digest does not match", err)
        self.assertEqual(stubs.write_calls, [])
        self.assertFalse(os.path.exists(receipt))

    def test_existing_receipt_refused(self):
        stubs = GhStubs()
        self.script_status(stubs)
        ns = self.fresh_project(stubs=stubs)
        code, out, _ = run_work(
            ns, ["preview", "status", "--issue", "5", "--text", "hi",
                 "--json"], self.root)
        confirm = json.loads(out)["plan_sha256"]
        receipt = self.receipt_path()
        with open(receipt, "w", encoding="utf-8") as handle:
            handle.write("x\n")
        code, _, err = run_work(
            ns, ["apply", "status", "--issue", "5", "--text", "hi",
                 "--confirm", confirm, "--receipt", receipt], self.root)
        self.assertEqual(code, 1)
        self.assertIn("new file", err)
        self.assertEqual(stubs.write_calls, [])

    def test_match_none_and_unchanged(self):
        stubs = GhStubs()
        ns = self.fresh_project(stubs=stubs)
        body = ns["work_comment_body"]("status", REPO, 5, "work started")
        self.script_status(stubs, comments=[comment_doc(9000, 7, body)],
                           comment_count=1)
        code, out, err = run_work(
            ns, ["preview", "status", "--issue", "5", "--text",
                 "work started", "--json"], self.root)
        self.assertEqual(code, 0, err)
        report = json.loads(out)
        self.assertEqual(report["action"], "none")

        receipt = self.receipt_path()
        code, out, err = run_work(
            ns, ["apply", "status", "--issue", "5", "--text", "work started",
                 "--confirm", report["plan_sha256"], "--receipt", receipt,
                 "--json"], self.root)
        self.assertEqual(code, 0, err)
        self.assertEqual(json.loads(out)["state"], "unchanged")
        self.assertEqual(stubs.write_calls, [])
        records = read_receipt(receipt)
        self.assertEqual([r["state"] for r in records],
                         ["pending", "unchanged"])

    def test_replace_updates_comment(self):
        stubs = GhStubs()
        ns = self.fresh_project(stubs=stubs)
        old = ns["work_comment_body"]("status", REPO, 5, "old summary")
        self.script_status(stubs, comments=[comment_doc(9000, 7, old)],
                           comment_count=1)
        code, out, err = run_work(
            ns, ["preview", "status", "--issue", "5", "--text",
                 "new summary", "--json"], self.root)
        self.assertEqual(code, 0, err)
        report = json.loads(out)
        self.assertEqual(report["action"], "update")
        new = ns["work_comment_body"]("status", REPO, 5, "new summary")
        stubs.expect_write(f"repos/{REPO}/issues/comments/9000", "PATCH",
                           lambda payload: {
                               "id": 9000, "user": {"id": 7},
                               "issue_url": f"{API_REPO}/issues/5",
                               "body": payload["body"]})
        receipt = self.receipt_path()
        code, out, err = run_work(
            ns, ["apply", "status", "--issue", "5", "--text", "new summary",
                 "--confirm", report["plan_sha256"], "--receipt", receipt,
                 "--json"], self.root)
        self.assertEqual(code, 0, err)
        self.assertEqual(json.loads(out)["state"], "applied")
        endpoint, method, payload = stubs.write_calls[0]
        self.assertEqual((endpoint, method),
                         (f"repos/{REPO}/issues/comments/9000", "PATCH"))
        self.assertEqual(payload["body"], new)

    def test_mismatched_write_reply_is_unknown(self):
        stubs = GhStubs()
        self.script_status(stubs)
        ns = self.fresh_project(stubs=stubs)
        code, out, _ = run_work(
            ns, ["preview", "status", "--issue", "5", "--text", "hi",
                 "--json"], self.root)
        confirm = json.loads(out)["plan_sha256"]
        stubs.expect_write(f"repos/{REPO}/issues/5/comments", "POST",
                           {"id": 9001, "user": {"id": 7},
                            "issue_url": f"{API_REPO}/issues/5",
                            "body": "not the proposed body"})
        receipt = self.receipt_path()
        code, out, err = run_work(
            ns, ["apply", "status", "--issue", "5", "--text", "hi",
                 "--confirm", confirm, "--receipt", receipt], self.root)
        self.assertEqual(code, 1)
        self.assertIn("Unknown", err)
        self.assertIn("recheck", err)
        records = read_receipt(receipt)
        self.assertEqual([r["state"] for r in records], ["pending", "unknown"])

    def test_write_transport_error_is_unknown(self):
        stubs = GhStubs()
        self.script_status(stubs)
        ns = self.fresh_project(stubs=stubs)
        code, out, _ = run_work(
            ns, ["preview", "status", "--issue", "5", "--text", "hi",
                 "--json"], self.root)
        confirm = json.loads(out)["plan_sha256"]
        # No write is scripted: the stub raises a transport-like
        # TrackingError once the write is attempted.
        receipt = self.receipt_path()
        code, out, err = run_work(
            ns, ["apply", "status", "--issue", "5", "--text", "hi",
                 "--confirm", confirm, "--receipt", receipt], self.root)
        self.assertEqual(code, 1)
        self.assertIn("Unknown", err)
        self.assertIn("recheck", err)
        self.assertIn("never replay", err)
        self.assertNotIn("nothing was written", err)
        self.assertNotIn("stub", err)
        records = read_receipt(receipt)
        self.assertEqual([r["state"] for r in records], ["pending", "unknown"])

    def test_write_oserror_is_unknown(self):
        stubs = GhStubs()
        self.script_status(stubs)
        ns = self.fresh_project(stubs=stubs)
        code, out, _ = run_work(
            ns, ["preview", "status", "--issue", "5", "--text", "hi",
                 "--json"], self.root)
        confirm = json.loads(out)["plan_sha256"]

        def boom(endpoint, method, payload, timeout):
            raise OSError("transport broke")
        ns["gh_api_input"] = boom
        receipt = self.receipt_path()
        code, out, err = run_work(
            ns, ["apply", "status", "--issue", "5", "--text", "hi",
                 "--confirm", confirm, "--receipt", receipt], self.root)
        self.assertEqual(code, 1)
        self.assertIn("Unknown", err)
        self.assertIn("recheck", err)
        self.assertNotIn("nothing was written", err)
        records = read_receipt(receipt)
        self.assertEqual([r["state"] for r in records], ["pending", "unknown"])

    def test_failed_terminal_persistence_is_unknown(self):
        stubs = GhStubs()
        self.script_status(stubs)
        ns = self.fresh_project(stubs=stubs)
        code, out, _ = run_work(
            ns, ["preview", "status", "--issue", "5", "--text", "hi",
                 "--json"], self.root)
        confirm = json.loads(out)["plan_sha256"]
        stubs.expect_write(f"repos/{REPO}/issues/5/comments", "POST",
                           lambda payload: {
                               "id": 9001, "user": {"id": 7},
                               "issue_url": f"{API_REPO}/issues/5",
                               "body": payload["body"]})
        real_append = ns["receipt_append"]

        def flaky_append(fd, record):
            if record.get("state") == "applied":
                raise OSError("sync failed")
            return real_append(fd, record)
        ns["receipt_append"] = flaky_append
        receipt = self.receipt_path()
        code, out, err = run_work(
            ns, ["apply", "status", "--issue", "5", "--text", "hi",
                 "--confirm", confirm, "--receipt", receipt], self.root)
        self.assertEqual(code, 1)
        self.assertIn("Unknown", err)
        self.assertIn("receipt could not be synced", err)
        self.assertIn("recheck", err)
        self.assertIn("never replay", err)
        self.assertNotIn("nothing was written", err)
        records = read_receipt(receipt)
        self.assertEqual([r["state"] for r in records], ["pending", "unknown"])

    def test_runtime_error_terminal_sync_is_unknown(self):
        # A non-OSError bug in the terminal applied sync must not fall
        # through to the outer handler claiming nothing was written.
        stubs = GhStubs()
        self.script_status(stubs)
        ns = self.fresh_project(stubs=stubs)
        code, out, _ = run_work(
            ns, ["preview", "status", "--issue", "5", "--text", "hi",
                 "--json"], self.root)
        confirm = json.loads(out)["plan_sha256"]
        stubs.expect_write(f"repos/{REPO}/issues/5/comments", "POST",
                           lambda payload: {
                               "id": 9001, "user": {"id": 7},
                               "issue_url": f"{API_REPO}/issues/5",
                               "body": payload["body"]})
        real_append = ns["receipt_append"]

        def buggy_append(fd, record):
            if record.get("state") == "applied":
                raise RuntimeError("terminal sync bug")
            return real_append(fd, record)
        ns["receipt_append"] = buggy_append
        receipt = self.receipt_path()
        code, out, err = run_work(
            ns, ["apply", "status", "--issue", "5", "--text", "hi",
                 "--confirm", confirm, "--receipt", receipt], self.root)
        self.assertEqual(code, 1)
        self.assertIn("Unknown", err)
        self.assertIn("receipt could not be synced", err)
        self.assertIn("recheck", err)
        self.assertIn("never replay", err)
        self.assertNotIn("nothing was written", err)
        self.assertNotIn("unexpected internal error", err)
        self.assertEqual(len(stubs.write_calls), 1)
        endpoint, method, _payload = stubs.write_calls[0]
        self.assertEqual((endpoint, method),
                         (f"repos/{REPO}/issues/5/comments", "POST"))
        records = read_receipt(receipt)
        self.assertEqual([r["state"] for r in records], ["pending", "unknown"])

    def test_edited_comment_refused(self):
        stubs = GhStubs()
        ns = self.fresh_project(stubs=stubs)
        body = ns["work_comment_body"]("status", REPO, 5, "old summary")
        edited = body.replace("old summary", "tampered text")
        self.script_status(stubs, comments=[comment_doc(9000, 7, edited)],
                           comment_count=1)
        code, _, err = run_work(
            ns, ["preview", "status", "--issue", "5", "--text", "hi"],
            self.root)
        self.assertEqual(code, 1)
        self.assertIn("never touched", err)

    def test_noncanonical_comment_refused(self):
        stubs = GhStubs()
        ns = self.fresh_project(stubs=stubs)
        body = ns["work_comment_body"]("status", REPO, 5, "old summary")
        noncanonical = body + "\nextra line"
        self.script_status(stubs, comments=[comment_doc(9000, 7, noncanonical)],
                           comment_count=1)
        code, _, err = run_work(
            ns, ["preview", "status", "--issue", "5", "--text", "hi"],
            self.root)
        self.assertEqual(code, 1)
        self.assertIn("never touched", err)

    def test_foreign_author_refused(self):
        stubs = GhStubs()
        ns = self.fresh_project(stubs=stubs)
        body = ns["work_comment_body"]("status", REPO, 5, "old summary")
        self.script_status(stubs, comments=[comment_doc(9000, 8, body)],
                           comment_count=1)
        code, _, err = run_work(
            ns, ["preview", "status", "--issue", "5", "--text", "hi"],
            self.root)
        self.assertEqual(code, 1)
        self.assertIn("different author", err)

    def test_duplicate_markers_refused(self):
        stubs = GhStubs()
        ns = self.fresh_project(stubs=stubs)
        body = ns["work_comment_body"]("status", REPO, 5, "summary")
        other = ns["work_comment_body"]("status", REPO, 5, "other")
        self.script_status(stubs, comments=[
            comment_doc(9000, 7, body), comment_doc(9001, 7, other)],
            comment_count=2)
        code, _, err = run_work(
            ns, ["preview", "status", "--issue", "5", "--text", "hi"],
            self.root)
        self.assertEqual(code, 1)
        self.assertIn("duplicate markers", err)

    def test_unrelated_comments_ignored(self):
        stubs = GhStubs()
        self.script_status(stubs, comments=[comment_doc(
            8000, 42, "contributor prose\n<!-- unio:status-comment v1 -->")],
            comment_count=1)
        ns = self.fresh_project(stubs=stubs)
        code, out, err = run_work(
            ns, ["preview", "status", "--issue", "5", "--text", "hi",
                 "--json"], self.root)
        self.assertEqual(code, 0, err)
        self.assertEqual(json.loads(out)["action"], "add")

    def test_comment_count_mismatch_refused(self):
        stubs = GhStubs()
        self.script_status(stubs, comments=[], comment_count=1)
        ns = self.fresh_project(stubs=stubs)
        code, _, err = run_work(
            ns, ["preview", "status", "--issue", "5", "--text", "hi"],
            self.root)
        self.assertEqual(code, 1)
        self.assertIn("comment count", err)

    def test_full_mode_comment_ops(self):
        for op in ("blocker", "review", "handoff", "decision"):
            with self.subTest(op=op):
                stubs = GhStubs()
                stubs.json_get("user", {"id": 7})
                stubs.json_get(f"repos/{REPO}/issues/5", issue_doc())
                stubs.list_get(f"repos/{REPO}/issues/5/comments?per_page=100", [])
                ns = self.fresh_project(mode="full", stubs=stubs)
                code, out, err = run_work(
                    ns, ["preview", op, "--issue", "5", "--text",
                         f"{op} noted", "--json"], self.root)
                self.assertEqual(code, 0, err)
                report = json.loads(out)
                self.assertEqual(report["operation"], op)
                self.assertEqual(report["action"], "add")
                self.assertEqual(report["type"], f"work {op} comment")

    def test_distinct_marker_per_op(self):
        ns = load_namespace()
        body = ns["work_comment_body"]("blocker", REPO, 5, "x")
        self.assertIn("<!-- unio:work-blocker v1 digest=", body)
        self.assertNotIn("work-status", body)
        digest = ns["work_comment_digest"]("blocker", REPO, 5, "x")
        self.assertIn(digest, body)


class TextValidationTests(TrackWorkCase):
    def test_bad_text_refused(self):
        ns = self.fresh_project()
        bad = ["", " ", "line\nbreak", "has\ttab", "call @owner now",
               "fixes #12", "Resolved: #3", "see https://secrets.example/x",
               "Fixes owner/repo#12", "Resolves: user/repo#1",
               "closes other/thing #30",
               "<!-- unio:work-status v1 digest=x -->", "x" * 201]
        for text in bad:
            with self.subTest(text=text):
                code, _, err = run_work(
                    ns, ["preview", "status", "--issue", "5", "--text", text],
                    self.root)
                self.assertEqual(code, 1, err)

    def test_bad_issue_number_refused(self):
        ns = self.fresh_project()
        for number in ("0", "-1", "01", "5x", "abc"):
            with self.subTest(number=number):
                code, _, _ = run_work(
                    ns, ["preview", "status", "--issue", number,
                         "--text", "hi"], self.root)
                self.assertEqual(code, 1)

    def test_safe_text_accepted(self):
        stubs = GhStubs()
        stubs.json_get("user", {"id": 7})
        stubs.json_get(f"repos/{REPO}/issues/5", issue_doc())
        stubs.list_get(f"repos/{REPO}/issues/5/comments?per_page=100", [])
        ns = self.fresh_project(stubs=stubs)
        code, out, err = run_work(
            ns, ["preview", "status", "--issue", "5", "--text",
                 "Fixed the close logic without resolving issue references",
                 "--json"], self.root)
        self.assertEqual(code, 0, err)


class IssueOpTests(TrackWorkCase):
    def script_issue(self, stubs, entries):
        stubs.json_get(f"repos/{REPO}", {"full_name": REPO})
        stubs.json_get("user", {"id": 7})
        stubs.list_get(f"repos/{REPO}/issues?state=all&per_page=100", entries)

    def test_create_and_find(self):
        stubs = GhStubs()
        self.script_issue(stubs, [])
        ns = self.fresh_project(stubs=stubs)
        code, out, err = run_work(
            ns, ["preview", "issue", "--key", "my-key", "--title",
                 "Fix the thing", "--json"], self.root)
        self.assertEqual(code, 0, err)
        report = json.loads(out)
        self.assertEqual(report["action"], "create")
        self.assertEqual(report["operation"], "issue")
        body = ns["work_issue_body"]("my-key")
        self.assertTrue(body.startswith("<!-- unio:work-issue v1 key=my-key -->"))

        stubs.expect_write(f"repos/{REPO}/issues", "POST",
                           lambda payload: {
                               "number": 12, "id": 1200, "state": "open",
                               "repository_url": API_REPO, "user": {"id": 7},
                               "title": payload["title"],
                               "body": payload["body"]})
        receipt = self.receipt_path()
        code, out, err = run_work(
            ns, ["apply", "issue", "--key", "my-key", "--title",
                 "Fix the thing", "--confirm", report["plan_sha256"],
                 "--receipt", receipt, "--json"], self.root)
        self.assertEqual(code, 0, err)
        applied = json.loads(out)
        self.assertEqual(applied["state"], "applied")
        self.assertEqual(applied["created_issue"], 12)
        endpoint, method, payload = stubs.write_calls[0]
        self.assertEqual((endpoint, method), (f"repos/{REPO}/issues", "POST"))
        self.assertEqual(payload["body"], body)
        records = read_receipt(receipt)
        self.assertEqual([r["state"] for r in records], ["pending", "applied"])
        self.assertEqual(records[-1]["issue_number"], 12)
        self.assertEqual(records[-1]["key"], "my-key")

    def test_find_existing_matches_none(self):
        stubs = GhStubs()
        self.script_issue(stubs, [{
            "number": 12, "id": 1200, "state": "open",
            "updated_at": "2026-02-01T00:00:00Z",
            "user": {"id": 7}, "title": "Whatever",
            "repository_url": API_REPO,
            "body": "<!-- unio:work-issue v1 key=my-key -->\n"
                    "Tracked work issue for key my-key (Unio track work)."}])
        ns = self.fresh_project(stubs=stubs)
        code, out, err = run_work(
            ns, ["preview", "issue", "--key", "my-key", "--title",
                 "Whatever", "--json"], self.root)
        self.assertEqual(code, 0, err)
        report = json.loads(out)
        self.assertEqual(report["action"], "none")
        receipt = self.receipt_path()
        code, out, err = run_work(
            ns, ["apply", "issue", "--key", "my-key", "--title", "Whatever",
                 "--confirm", report["plan_sha256"], "--receipt", receipt,
                 "--json"], self.root)
        self.assertEqual(code, 0, err)
        self.assertEqual(json.loads(out)["state"], "unchanged")
        self.assertEqual(stubs.write_calls, [])

    def test_closed_record_refused(self):
        stubs = GhStubs()
        self.script_issue(stubs, [{
            "number": 12, "id": 1200, "state": "closed",
            "updated_at": "2026-02-01T00:00:00Z",
            "body": "<!-- unio:work-issue v1 key=my-key -->"}])
        ns = self.fresh_project(stubs=stubs)
        code, _, err = run_work(
            ns, ["preview", "issue", "--key", "my-key", "--title", "T"],
            self.root)
        self.assertEqual(code, 1)
        self.assertIn("closed", err)

    def test_ambiguous_records_refused(self):
        entry = {"number": 12, "id": 1200, "state": "open",
                 "updated_at": "2026-02-01T00:00:00Z",
                 "user": {"id": 7}, "title": "T", "repository_url": API_REPO,
                 "body": "<!-- unio:work-issue v1 key=my-key -->\n"
                         "Tracked work issue for key my-key (Unio track "
                         "work)."}
        stubs = GhStubs()
        self.script_issue(stubs, [entry, dict(entry, number=13, id=1300)])
        ns = self.fresh_project(stubs=stubs)
        code, _, err = run_work(
            ns, ["preview", "issue", "--key", "my-key", "--title", "T"],
            self.root)
        self.assertEqual(code, 1)
        self.assertIn("ambiguous", err)

    def test_full_page_refused(self):
        stubs = GhStubs()
        self.script_issue(stubs, [{"number": i, "id": i, "state": "open",
                                   "body": None} for i in range(1, 101)])
        ns = self.fresh_project(stubs=stubs)
        code, _, err = run_work(
            ns, ["preview", "issue", "--key", "my-key", "--title", "T"],
            self.root)
        self.assertEqual(code, 1)
        self.assertIn("one page", err)

    def test_pull_request_with_marker_refused(self):
        stubs = GhStubs()
        self.script_issue(stubs, [{
            "number": 12, "id": 1200, "state": "open",
            "updated_at": "2026-02-01T00:00:00Z", "pull_request": {},
            "body": "<!-- unio:work-issue v1 key=my-key -->"}])
        ns = self.fresh_project(stubs=stubs)
        code, _, err = run_work(
            ns, ["preview", "issue", "--key", "my-key", "--title", "T"],
            self.root)
        self.assertEqual(code, 1)

    def test_bad_key_and_title_refused(self):
        ns = self.fresh_project()
        code, _, _ = run_work(
            ns, ["preview", "issue", "--key", "Bad_Key", "--title", "T"],
            self.root)
        self.assertEqual(code, 1)
        code, _, _ = run_work(
            ns, ["preview", "issue", "--key", "ok-key", "--title", "fixes #9"],
            self.root)
        self.assertEqual(code, 1)

    def test_repo_metadata_mismatch_refused(self):
        stubs = GhStubs()
        stubs.json_get(f"repos/{REPO}", {"full_name": "other/thing"})
        stubs.json_get("user", {"id": 7})
        stubs.list_get(f"repos/{REPO}/issues?state=all&per_page=100", [])
        ns = self.fresh_project(stubs=stubs)
        code, _, err = run_work(
            ns, ["preview", "issue", "--key", "my-key", "--title", "T"],
            self.root)
        self.assertEqual(code, 1)
        self.assertIn("canonical full name", err)

    def keyed_entry(self, ns, **overrides):
        entry = {"number": 12, "id": 1200, "state": "open",
                 "updated_at": "2026-02-01T00:00:00Z",
                 "user": {"id": 7}, "title": "T", "repository_url": API_REPO,
                 "body": ns["work_issue_body"]("my-key")}
        entry.update(overrides)
        return entry

    def test_copied_marker_other_author_refused(self):
        stubs = GhStubs()
        ns = self.fresh_project(stubs=stubs)
        self.script_issue(stubs, [self.keyed_entry(
            ns, user={"id": 8})])
        code, _, err = run_work(
            ns, ["preview", "issue", "--key", "my-key", "--title", "T"],
            self.root)
        self.assertEqual(code, 1)
        self.assertIn("different author", err)

    def test_edited_issue_body_refused(self):
        stubs = GhStubs()
        ns = self.fresh_project(stubs=stubs)
        self.script_issue(stubs, [self.keyed_entry(
            ns, body=ns["work_issue_body"]("my-key") + "\nextra prose")])
        code, _, err = run_work(
            ns, ["preview", "issue", "--key", "my-key", "--title", "T"],
            self.root)
        self.assertEqual(code, 1)
        self.assertIn("canonical Unio body", err)
        self.assertIn("never touched", err)

    def test_issue_title_mismatch_refused(self):
        stubs = GhStubs()
        ns = self.fresh_project(stubs=stubs)
        self.script_issue(stubs, [self.keyed_entry(ns, title="Different")])
        code, _, err = run_work(
            ns, ["preview", "issue", "--key", "my-key", "--title", "T"],
            self.root)
        self.assertEqual(code, 1)
        self.assertIn("different title", err)
        self.assertIn("never touched", err)

    def test_issue_wrong_repository_url_refused(self):
        stubs = GhStubs()
        ns = self.fresh_project(stubs=stubs)
        self.script_issue(stubs, [self.keyed_entry(
            ns, repository_url="https://api.github.com/repos/other/thing")])
        code, _, err = run_work(
            ns, ["preview", "issue", "--key", "my-key", "--title", "T"],
            self.root)
        self.assertEqual(code, 1)
        self.assertIn("canonical repository url", err)


class DraftOpTests(TrackWorkCase):
    def script_draft(self, stubs, pulls, head_shas=None, base_shas=None):
        stubs.json_get(f"repos/{REPO}/commits/feature",
                       head_shas or {"sha": SHA_HEAD})
        stubs.json_get(f"repos/{REPO}/commits/main",
                       base_shas or {"sha": SHA_BASE})
        stubs.json_get(f"repos/{REPO}/issues/5", issue_doc())
        stubs.json_get("user", {"id": 7})
        stubs.list_get(f"repos/{REPO}/pulls?state=open&per_page=100", pulls)

    def test_create_draft(self):
        stubs = GhStubs()
        self.script_draft(stubs, [])
        ns = self.fresh_project(stubs=stubs)
        code, out, err = run_work(
            ns, ["preview", "draft", "--issue", "5", "--head", "feature",
                 "--base", "main", "--title", "Draft fix", "--json"],
            self.root)
        self.assertEqual(code, 0, err)
        report = json.loads(out)
        self.assertEqual(report["action"], "create")
        self.assertEqual(report["proposed"]["draft"], True)
        body = ns["work_draft_body"](5)
        self.assertEqual(body.split("\n")[1], "Refs #5")

        stubs.expect_write(f"repos/{REPO}/pulls", "POST",
                           lambda payload: pull_doc(
                               number=33, pull_id=3300, ref="feature",
                               author=7, body=payload["body"]))
        receipt = self.receipt_path()
        code, out, err = run_work(
            ns, ["apply", "draft", "--issue", "5", "--head", "feature",
                 "--base", "main", "--title", "Draft fix",
                 "--confirm", report["plan_sha256"], "--receipt", receipt,
                 "--json"], self.root)
        self.assertEqual(code, 0, err)
        applied = json.loads(out)
        self.assertEqual(applied["state"], "applied")
        self.assertEqual(applied["created_pull"], 33)
        endpoint, method, payload = stubs.write_calls[0]
        self.assertEqual((endpoint, method), (f"repos/{REPO}/pulls", "POST"))
        self.assertEqual(payload["draft"], True)
        self.assertNotIn("plan_sha256", payload)
        records = read_receipt(receipt)
        self.assertEqual([r["state"] for r in records], ["pending", "applied"])

    def test_existing_draft_matches_none(self):
        stubs = GhStubs()
        ns = self.fresh_project(stubs=stubs)
        body = ns["work_draft_body"](5)
        self.script_draft(stubs, [pull_doc(body=body)])
        code, out, err = run_work(
            ns, ["preview", "draft", "--issue", "5", "--head", "feature",
                 "--base", "main", "--title", "Draft fix", "--json"],
            self.root)
        self.assertEqual(code, 0, err)
        self.assertEqual(json.loads(out)["action"], "none")

    def test_existing_draft_title_mismatch_refused(self):
        stubs = GhStubs()
        ns = self.fresh_project(stubs=stubs)
        body = ns["work_draft_body"](5)
        self.script_draft(stubs, [pull_doc(body=body, title="Another title")])
        code, _, err = run_work(
            ns, ["preview", "draft", "--issue", "5", "--head", "feature",
                 "--base", "main", "--title", "Draft fix"], self.root)
        self.assertEqual(code, 1)
        self.assertIn("different title", err)
        self.assertIn("never touched", err)

    def test_existing_draft_edited_body_refused(self):
        stubs = GhStubs()
        ns = self.fresh_project(stubs=stubs)
        body = ns["work_draft_body"](5) + "\nextra prose"
        self.script_draft(stubs, [pull_doc(body=body)])
        code, _, err = run_work(
            ns, ["preview", "draft", "--issue", "5", "--head", "feature",
                 "--base", "main", "--title", "Draft fix"], self.root)
        self.assertEqual(code, 1)
        self.assertIn("canonical Unio body", err)
        self.assertIn("never touched", err)

    def test_existing_draft_base_repo_mismatch_refused(self):
        stubs = GhStubs()
        ns = self.fresh_project(stubs=stubs)
        pull = pull_doc(body=ns["work_draft_body"](5))
        pull["base"]["repo"]["full_name"] = "other/base"
        self.script_draft(stubs, [pull])
        code, _, err = run_work(
            ns, ["preview", "draft", "--issue", "5", "--head", "feature",
                 "--base", "main", "--title", "Draft fix"], self.root)
        self.assertEqual(code, 1)
        self.assertIn("different base repository", err)

    def test_collision_other_author(self):
        stubs = GhStubs()
        ns = self.fresh_project(stubs=stubs)
        body = ns["work_draft_body"](5)
        self.script_draft(stubs, [pull_doc(author=8, body=body)])
        code, _, err = run_work(
            ns, ["preview", "draft", "--issue", "5", "--head", "feature",
                 "--base", "main", "--title", "Draft fix"], self.root)
        self.assertEqual(code, 1)
        self.assertIn("different author", err)

    def test_collision_unrelated_issue(self):
        stubs = GhStubs()
        ns = self.fresh_project(stubs=stubs)
        body = "<!-- unio:work-draft v1 issue=9 -->\nRefs #9"
        self.script_draft(stubs, [pull_doc(body=body)])
        code, _, err = run_work(
            ns, ["preview", "draft", "--issue", "5", "--head", "feature",
                 "--base", "main", "--title", "Draft fix"], self.root)
        self.assertEqual(code, 1)
        self.assertIn("different tracked issue", err)

    def test_collision_fork_head(self):
        stubs = GhStubs()
        self.script_draft(stubs, [pull_doc(body=None, repo_full="fork/owner")])
        ns = self.fresh_project(stubs=stubs)
        code, _, err = run_work(
            ns, ["preview", "draft", "--issue", "5", "--head", "feature",
                 "--base", "main", "--title", "Draft fix"], self.root)
        self.assertEqual(code, 1)
        self.assertIn("forks are refused", err)

    def test_collision_other_base(self):
        stubs = GhStubs()
        ns = self.fresh_project(stubs=stubs)
        body = ns["work_draft_body"](5)
        self.script_draft(stubs, [pull_doc(body=body, base_ref="develop")])
        code, _, err = run_work(
            ns, ["preview", "draft", "--issue", "5", "--head", "feature",
                 "--base", "main", "--title", "Draft fix"], self.root)
        self.assertEqual(code, 1)
        self.assertIn("different base", err)

    def test_not_a_draft_anymore(self):
        stubs = GhStubs()
        ns = self.fresh_project(stubs=stubs)
        body = ns["work_draft_body"](5)
        self.script_draft(stubs, [pull_doc(body=body, draft=False)])
        code, _, err = run_work(
            ns, ["preview", "draft", "--issue", "5", "--head", "feature",
                 "--base", "main", "--title", "Draft fix"], self.root)
        self.assertEqual(code, 1)
        self.assertIn("not a draft anymore", err)

    def test_head_move_invalidates_confirm(self):
        stubs = GhStubs()
        self.script_draft(
            stubs, [],
            head_shas=[{"sha": SHA_HEAD}, {"sha": "c" * 40}])
        ns = self.fresh_project(stubs=stubs)
        code, out, err = run_work(
            ns, ["preview", "draft", "--issue", "5", "--head", "feature",
                 "--base", "main", "--title", "Draft fix", "--json"],
            self.root)
        self.assertEqual(code, 0, err)
        confirm = json.loads(out)["plan_sha256"]
        receipt = self.receipt_path()
        code, _, err = run_work(
            ns, ["apply", "draft", "--issue", "5", "--head", "feature",
                 "--base", "main", "--title", "Draft fix", "--confirm",
                 confirm, "--receipt", receipt], self.root)
        self.assertEqual(code, 1)
        self.assertIn("confirmation digest does not match", err)
        self.assertEqual(stubs.write_calls, [])
        self.assertFalse(os.path.exists(receipt))

    def test_bad_ref_names_refused(self):
        ns = self.fresh_project()
        for head in ("..", "-dash", "sp ace", "feature//x", "a@{b"):
            with self.subTest(head=head):
                code, _, _ = run_work(
                    ns, ["preview", "draft", "--issue", "5", "--head", head,
                         "--base", "main", "--title", "T"], self.root)
                self.assertEqual(code, 1)


class LabelOpTests(TrackWorkCase):
    def script_label(self, stubs, labels):
        stubs.json_get(f"repos/{REPO}/issues/5", issue_doc(labels=labels))
        stubs.json_get("user", {"id": 7})

    def test_add_label_preserving_others(self):
        stubs = GhStubs()
        self.script_label(stubs, ["bug"])
        stubs.json_get(f"repos/{REPO}/labels/enhancement",
                       {"name": "enhancement"})
        ns = self.fresh_project(stubs=stubs)
        code, out, err = run_work(
            ns, ["preview", "label", "--issue", "5", "--label",
                 "enhancement", "--json"], self.root)
        self.assertEqual(code, 0, err)
        report = json.loads(out)
        self.assertEqual(report["action"], "add")
        self.assertEqual(report["proposed"]["labels"], ["bug", "enhancement"])

        stubs.expect_write(f"repos/{REPO}/issues/5", "PATCH",
                           lambda payload: issue_doc(labels=payload["labels"]))
        receipt = self.receipt_path()
        code, out, err = run_work(
            ns, ["apply", "label", "--issue", "5", "--label", "enhancement",
                 "--confirm", report["plan_sha256"], "--receipt", receipt,
                 "--json"], self.root)
        self.assertEqual(code, 0, err)
        self.assertEqual(json.loads(out)["state"], "applied")
        endpoint, method, payload = stubs.write_calls[0]
        self.assertEqual((endpoint, method), (f"repos/{REPO}/issues/5", "PATCH"))
        self.assertEqual(payload["labels"], ["bug", "enhancement"])
        self.assertNotIn("plan_sha256", payload)

    def test_label_already_present_none(self):
        stubs = GhStubs()
        self.script_label(stubs, ["bug", "enhancement"])
        stubs.json_get(f"repos/{REPO}/labels/enhancement",
                       {"name": "enhancement"})
        ns = self.fresh_project(stubs=stubs)
        code, out, err = run_work(
            ns, ["preview", "label", "--issue", "5", "--label",
                 "enhancement", "--json"], self.root)
        self.assertEqual(code, 0, err)
        report = json.loads(out)
        self.assertEqual(report["action"], "none")
        receipt = self.receipt_path()
        code, out, err = run_work(
            ns, ["apply", "label", "--issue", "5", "--label", "enhancement",
                 "--confirm", report["plan_sha256"], "--receipt", receipt,
                 "--json"], self.root)
        self.assertEqual(code, 0, err)
        self.assertEqual(json.loads(out)["state"], "unchanged")
        self.assertEqual(stubs.write_calls, [])

    def test_missing_label_refused(self):
        stubs = GhStubs()
        ns = self.fresh_project(stubs=stubs)
        self.script_label(stubs, ["bug"])
        stubs.json_get(f"repos/{REPO}/labels/missing",
                       ns["TrackingError"]("gh failed"))
        code, _, err = run_work(
            ns, ["preview", "label", "--issue", "5", "--label", "missing"],
            self.root)
        self.assertEqual(code, 1)
        self.assertIn("only existing labels", err)
        self.assertNotIn("may not exist", err)

    def test_dot_and_pathlike_labels_refused_pre_get(self):
        stubs = GhStubs()
        self.script_label(stubs, ["bug"])
        stubs.json_get(f"repos/{REPO}/labels/enhancement",
                       {"name": "enhancement"})
        ns = self.fresh_project(stubs=stubs)
        for name in (".", "..", "a/b", "a\\b", "../evil"):
            with self.subTest(name=name):
                code, _, err = run_work(
                    ns, ["preview", "label", "--issue", "5", "--label", name],
                    self.root)
                self.assertEqual(code, 1)
                self.assertIn("path-like", err)
                self.assertEqual(stubs.get_calls, [])

    def test_dropped_label_is_unknown(self):
        stubs = GhStubs()
        self.script_label(stubs, ["bug"])
        stubs.json_get(f"repos/{REPO}/labels/enhancement",
                       {"name": "enhancement"})
        ns = self.fresh_project(stubs=stubs)
        code, out, _ = run_work(
            ns, ["preview", "label", "--issue", "5", "--label",
                 "enhancement", "--json"], self.root)
        confirm = json.loads(out)["plan_sha256"]
        stubs.expect_write(f"repos/{REPO}/issues/5", "PATCH",
                           issue_doc(labels=["enhancement"]))
        receipt = self.receipt_path()
        code, _, err = run_work(
            ns, ["apply", "label", "--issue", "5", "--label", "enhancement",
                 "--confirm", confirm, "--receipt", receipt], self.root)
        self.assertEqual(code, 1)
        self.assertIn("Unknown", err)
        records = read_receipt(receipt)
        self.assertEqual([r["state"] for r in records], ["pending", "unknown"])

    def test_label_name_validation(self):
        ns = self.fresh_project()
        for name in ("", " ", "x" * 101, "a\tb"):
            with self.subTest(name=name):
                code, _, _ = run_work(
                    ns, ["preview", "label", "--issue", "5", "--label", name],
                    self.root)
                self.assertEqual(code, 1)


class MilestoneOpTests(TrackWorkCase):
    def script_milestone(self, stubs, milestone, issue_milestone):
        stubs.json_get(f"repos/{REPO}/milestones/3", milestone)
        stubs.json_get(f"repos/{REPO}/issues/5",
                       issue_doc(milestone=issue_milestone))
        stubs.json_get("user", {"id": 7})

    def test_assign_open_milestone(self):
        stubs = GhStubs()
        self.script_milestone(stubs,
                              {"number": 3, "state": "open", "title": "v1.0"},
                              None)
        ns = self.fresh_project(stubs=stubs)
        code, out, err = run_work(
            ns, ["preview", "milestone", "--issue", "5", "--milestone", "3",
                 "--json"], self.root)
        self.assertEqual(code, 0, err)
        report = json.loads(out)
        self.assertEqual(report["action"], "add")
        self.assertEqual(report["proposed"]["milestone"], 3)

        stubs.expect_write(
            f"repos/{REPO}/issues/5", "PATCH",
            issue_doc(milestone={"number": 3, "title": "v1.0", "state": "open"}))
        receipt = self.receipt_path()
        code, out, err = run_work(
            ns, ["apply", "milestone", "--issue", "5", "--milestone", "3",
                 "--confirm", report["plan_sha256"], "--receipt", receipt,
                 "--json"], self.root)
        self.assertEqual(code, 0, err)
        self.assertEqual(json.loads(out)["state"], "applied")
        endpoint, method, payload = stubs.write_calls[0]
        self.assertEqual(payload, {"milestone": 3})

    def test_already_assigned_none(self):
        stubs = GhStubs()
        self.script_milestone(stubs,
                              {"number": 3, "state": "open", "title": "v1.0"},
                              {"number": 3, "title": "v1.0", "state": "open"})
        ns = self.fresh_project(stubs=stubs)
        code, out, err = run_work(
            ns, ["preview", "milestone", "--issue", "5", "--milestone", "3",
                 "--json"], self.root)
        self.assertEqual(code, 0, err)
        self.assertEqual(json.loads(out)["action"], "none")

    def test_different_milestone_is_update(self):
        stubs = GhStubs()
        self.script_milestone(stubs,
                              {"number": 3, "state": "open", "title": "v1.0"},
                              {"number": 2, "title": "v0.9", "state": "open"})
        ns = self.fresh_project(stubs=stubs)
        code, out, err = run_work(
            ns, ["preview", "milestone", "--issue", "5", "--milestone", "3",
                 "--json"], self.root)
        self.assertEqual(code, 0, err)
        self.assertEqual(json.loads(out)["action"], "update")

    def test_closed_milestone_refused(self):
        stubs = GhStubs()
        self.script_milestone(stubs,
                              {"number": 3, "state": "closed", "title": "v1.0"},
                              None)
        ns = self.fresh_project(stubs=stubs)
        code, _, err = run_work(
            ns, ["preview", "milestone", "--issue", "5", "--milestone", "3"],
            self.root)
        self.assertEqual(code, 1)
        self.assertIn("closed", err)

    def test_milestone_number_mismatch_refused(self):
        stubs = GhStubs()
        self.script_milestone(stubs,
                              {"number": 4, "state": "open", "title": "v1.0"},
                              None)
        ns = self.fresh_project(stubs=stubs)
        code, _, err = run_work(
            ns, ["preview", "milestone", "--issue", "5", "--milestone", "3"],
            self.root)
        self.assertEqual(code, 1)
        self.assertIn("different milestone", err)


class BoardOpTests(TrackWorkCase):
    def script_board(self, stubs):
        stubs.json_get(f"repos/{REPO}/issues/5", issue_doc())
        stubs.json_get("user", {"id": 7})

    def board_plan(self, action="add", apply_result=True, plan_calls=None,
                   facts=None):
        def plan(repo, issue_number, project_number, timeout):
            if plan_calls is not None:
                plan_calls.append((repo, issue_number, project_number,
                                   timeout))
            facts_doc = facts if facts is not None else {
                "action": action,
                "proposed": {"project": project_number},
                "binding": {"project_id": 99, "issue": issue_number},
            }
            return facts_doc, lambda: apply_result
        return plan

    def test_board_add_applied(self):
        stubs = GhStubs()
        self.script_board(stubs)
        plan_calls = []
        ns = self.fresh_project(mode="full", stubs=stubs)
        plan = self.board_plan(plan_calls=plan_calls)
        code, out, err = run_work(
            ns, ["preview", "board", "--issue", "5", "--project", "3",
                 "--json"], self.root, board_plan=plan)
        self.assertEqual(code, 0, err)
        report = json.loads(out)
        self.assertEqual(report["action"], "add")
        self.assertEqual(report["operation"], "board")
        self.assertEqual(report["proposed"], {"project": 3})
        self.assertEqual(len(plan_calls), 1)
        self.assertEqual(plan_calls[0][:3], (REPO, 5, 3))
        self.assertIsInstance(plan_calls[0][3], int)

        receipt = self.receipt_path()
        code, out, err = run_work(
            ns, ["apply", "board", "--issue", "5", "--project", "3",
                 "--confirm", report["plan_sha256"], "--receipt", receipt,
                 "--json"], self.root, board_plan=plan)
        self.assertEqual(code, 0, err)
        applied = json.loads(out)
        self.assertEqual(applied["state"], "applied")
        records = read_receipt(receipt)
        self.assertEqual([r["state"] for r in records], ["pending", "applied"])
        self.assertEqual(records[-1]["project"], 3)

    def test_board_none_unchanged_without_apply(self):
        stubs = GhStubs()
        self.script_board(stubs)
        ns = self.fresh_project(mode="full", stubs=stubs)
        plan = self.board_plan(action="none")
        code, out, err = run_work(
            ns, ["preview", "board", "--issue", "5", "--project", "3",
                 "--json"], self.root, board_plan=plan)
        self.assertEqual(code, 0, err)
        report = json.loads(out)
        self.assertEqual(report["action"], "none")
        receipt = self.receipt_path()
        code, out, err = run_work(
            ns, ["apply", "board", "--issue", "5", "--project", "3",
                 "--confirm", report["plan_sha256"], "--receipt", receipt,
                 "--json"], self.root, board_plan=plan)
        self.assertEqual(code, 0, err)
        self.assertEqual(json.loads(out)["state"], "unchanged")

    def test_board_unverified_is_unknown(self):
        stubs = GhStubs()
        self.script_board(stubs)
        ns = self.fresh_project(mode="full", stubs=stubs)
        plan = self.board_plan(apply_result=False)
        code, out, _ = run_work(
            ns, ["preview", "board", "--issue", "5", "--project", "3",
                 "--json"], self.root, board_plan=plan)
        confirm = json.loads(out)["plan_sha256"]
        receipt = self.receipt_path()
        code, _, err = run_work(
            ns, ["apply", "board", "--issue", "5", "--project", "3",
                 "--confirm", confirm, "--receipt", receipt], self.root,
            board_plan=plan)
        self.assertEqual(code, 1)
        self.assertIn("Unknown", err)
        records = read_receipt(receipt)
        self.assertEqual([r["state"] for r in records], ["pending", "unknown"])

    def test_board_malformed_facts_refused(self):
        for facts in ({"action": "add", "proposed": {}},
                      {"action": "add", "proposed": {}, "binding": {},
                       "extra": 1},
                      {"action": "bogus", "proposed": {}, "binding": {}},
                      {"action": "add", "proposed": "text", "binding": {}}):
            with self.subTest(facts=facts):
                stubs = GhStubs()
                self.script_board(stubs)
                ns = self.fresh_project(mode="full", stubs=stubs)
                code, _, err = run_work(
                    ns, ["preview", "board", "--issue", "5", "--project",
                         "3"], self.root,
                    board_plan=self.board_plan(facts=facts))
                self.assertEqual(code, 1)
                self.assertIn("board plan is malformed", err)

    def test_board_refusal_propagates(self):
        stubs = GhStubs()
        self.script_board(stubs)
        ns = self.fresh_project(mode="full", stubs=stubs)

        def plan(repo, issue_number, project_number, timeout):
            raise ns["TrackingError"]("missing project scope")
        code, _, err = run_work(
            ns, ["preview", "board", "--issue", "5", "--project", "3"],
            self.root, board_plan=plan)
        self.assertEqual(code, 1)
        self.assertIn("missing project scope", err)

    def test_board_digest_binds_binding(self):
        stubs = GhStubs()
        self.script_board(stubs)
        ns = self.fresh_project(mode="full", stubs=stubs)
        plans = []
        for binding in ({"a": 1}, {"a": 2}):
            def plan(repo, number, project, timeout, binding=binding):
                return ({"action": "add", "proposed": {"project": project},
                         "binding": binding}, lambda: True)
            code, out, err = run_work(
                ns, ["preview", "board", "--issue", "5", "--project", "3",
                     "--json"], self.root, board_plan=plan)
            self.assertEqual(code, 0, err)
            plans.append(json.loads(out)["plan_sha256"])
        self.assertNotEqual(plans[0], plans[1])

    def test_board_without_planner_refused(self):
        stubs = GhStubs()
        self.script_board(stubs)
        ns = self.fresh_project(mode="full", stubs=stubs)
        code, _, err = run_work(
            ns, ["preview", "board", "--issue", "5", "--project", "3"],
            self.root, board_plan=None)
        self.assertEqual(code, 1)
        self.assertIn("unavailable", err)


class EngineShapeTests(TrackWorkCase):
    def test_engine_reuses_helper_symbols(self):
        ns = load_namespace()
        self.assertIn("work_main", ns)
        for name in ("gh_timeout", "gh_json", "gh_json_list", "gh_api_input",
                     "fetch_user", "fetch_issue_comment", "fetch_comment_list",
                     "receipt_open", "receipt_append", "validate_repo",
                     "validate_confirm", "write_status_comment"):
            self.assertIn(name, ns)

    def test_no_live_call_in_tests(self):
        # The raw gh_api helper is never stubbed away by accident: it must
        # remain untouched in the namespace, and every test above drives
        # work_main only through the stubbed layer.
        ns = load_namespace(GhStubs())
        self.assertTrue(callable(ns["gh_api"]))
        self.assertTrue(callable(ns["work_main"]))

    def test_error_output_is_short_and_safe(self):
        stubs = GhStubs()
        ns = self.fresh_project(stubs=stubs)
        code, _, err = run_work(
            ns, ["preview", "status", "--issue", "5", "--text", "hi"],
            self.root)
        self.assertEqual(code, 1)
        self.assertLess(len(err.splitlines()), 5)
        self.assertNotIn(self.root, err)
        self.assertIn("stub: unexpected GET", err)


if __name__ == "__main__":
    unittest.main(verbosity=1)
