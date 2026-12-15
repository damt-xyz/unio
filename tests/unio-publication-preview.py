#!/usr/bin/env python3
# Unio — Copyright (C) 2026 damt.xyz and contributors
# SPDX-License-Identifier: AGPL-3.0-only; see LICENSE and NOTICE.
"""Offline tests for the allowlisted publication preview (issue #16), the
read-only GitHub tracking preview (issue #30) and its optional explicit
status-comment workflow (issue #30, comment slice).

Uses only private synthetic bare remotes, injected local remote-tracking
facts, ordinary offline mock files and a stub gh that answers read-only GET
requests plus the single allowed managed-comment write. Never pushes,
fetches or contacts a provider; both previews are proven offline through a
git command wrapper and an in-process recorder, and the tracking preview
and status-comment workflow are proven against a stub gh on PATH.
"""
import contextlib
import importlib.util
import io
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

SOURCE = Path(__file__).resolve().parent.parent
passed = 0

CRED_URL = "https://unio-preview-token@example.invalid/owner/repo.git"


def check(label, condition, detail=""):
    global passed
    if not condition:
        msg = f"FAIL {label}"
        if detail:
            msg += f"\nDetail: {detail}"
        print(msg, file=sys.stderr)
        sys.exit(1)
    passed += 1
    print(f"  ok {label}", flush=True)


def main():
    global passed
    # Private project-owned tmp paths, never shared /tmp or /dev/shm state.
    with tempfile.TemporaryDirectory(prefix=".unio-publication-preview-",
                                      dir=os.environ.get("TMPDIR", str(SOURCE))) as tmp:
        base = Path(tmp)
        env = dict(
            os.environ,
            UNIO_BIN_DIR=str(base / "bin"),
            UNIO_CONF_DIR=str(base / "conf"),
            UNIO_COMPLETION_DIR=str(base / "completion"),
            UNIO_AUTO_VERIFY="0",
            UNIO_AUTO_SYNC="0",
            UNIO_TIMEOUT="30",
            GIT_AUTHOR_NAME="offline",
            GIT_COMMITTER_NAME="offline",
            GIT_AUTHOR_EMAIL="offline@example.invalid",
            GIT_COMMITTER_EMAIL="offline@example.invalid",
            GIT_CONFIG_GLOBAL="/dev/null",
            GIT_CONFIG_NOSYSTEM="1",
        )
        for key in ("UNIO_SAVE_TEST_FAULT", "UNIO_TEST_FAULT_DIR", "BASH_ENV"):
            env.pop(key, None)

        subprocess.run(["bash", str(SOURCE / "unio-install.sh")],
                       env=env, check=True, capture_output=True)
        unio_bin = str(base / "bin" / "unio")

        proj_root = base / "project with spaces"
        repo = proj_root / "repo"
        repo.mkdir(parents=True)

        def run(args, cwd=repo, codes=(0,), extra=None):
            cp = subprocess.run(
                args, cwd=cwd, env=dict(env, **(extra or {})), text=True,
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=120,
            )
            if cp.returncode not in codes:
                raise AssertionError(
                    f"Command {args} failed with exit {cp.returncode}\n"
                    f"stdout:\n{cp.stdout}\nstderr:\n{cp.stderr}")
            return cp

        def git(*args, cwd=repo, codes=(0,)):
            return run(["git", *args], cwd=cwd, codes=codes)

        def preview(*args, codes=(0,), extra=None, cwd=repo):
            return run([unio_bin, "publish", "preview", *args],
                       cwd=cwd, codes=codes, extra=extra)

        # ---- synthetic offline history -----------------------------------
        git("init", "-q", "-b", "main")
        (repo / "README.md").write_text("readme\n", encoding="utf-8")
        git("add", "-A")
        git("commit", "-qm", "initial")
        c0 = git("rev-parse", "HEAD").stdout.strip()

        run([unio_bin, "init", "mock"], cwd=repo)

        (repo / "docs").mkdir()
        (repo / "src").mkdir()
        (repo / "private").mkdir()
        (repo / "docs" / "guide.md").write_text("guide v1\n", encoding="utf-8")
        (repo / "docs" / "old.md").write_text("old\n", encoding="utf-8")
        (repo / "src" / "app.py").write_text("print('v1')\n", encoding="utf-8")
        (repo / "private" / "notes.md").write_text("private v1\n", encoding="utf-8")
        git("add", "-A")
        git("commit", "-qm", "base")
        c1 = git("rev-parse", "HEAD").stdout.strip()

        (repo / "docs" / "guide.md").write_text("guide v2\n", encoding="utf-8")
        (repo / "docs" / "old.md").unlink()
        (repo / "src" / "app.py").write_text("print('v2')\n", encoding="utf-8")
        (repo / "src" / "lib.py").write_text("lib\n", encoding="utf-8")
        (repo / "private" / "notes.md").unlink()
        (repo / "other").mkdir()
        (repo / "other" / "private2.md").write_text("other\n", encoding="utf-8")
        git("add", "-A")
        git("commit", "-qm", "candidate")
        c2 = git("rev-parse", "HEAD").stdout.strip()

        (repo / "docs" / "guide.md").write_text("guide v3\n", encoding="utf-8")
        git("add", "-A")
        git("commit", "-qm", "later local history")
        c3 = git("rev-parse", "HEAD").stdout.strip()

        # A second candidate with the same selected path but changed content.
        git("checkout", "-q", "-b", "cand2", c1)
        (repo / "docs" / "guide.md").write_text("guide OTHER\n", encoding="utf-8")
        git("add", "-A")
        git("commit", "-qm", "candidate two")
        c2b = git("rev-parse", "HEAD").stdout.strip()

        # A candidate containing an unsupported mode (symlink).
        git("checkout", "-q", "-b", "candsym", c1)
        os.symlink("README.md", repo / "docs" / "link.md")
        git("add", "-A")
        git("commit", "-qm", "symlink candidate")
        csym = git("rev-parse", "HEAD").stdout.strip()
        git("checkout", "-q", "main")

        # ---- private synthetic bare remotes (never contacted) ------------
        remotes_dir = base / "bare remotes with spaces"
        remotes_dir.mkdir(parents=True)
        bare_pub = remotes_dir / "public release.git"
        bare_same = remotes_dir / "same repo.git"
        bare_dev = remotes_dir / "dev remote.git"
        bare_unpinned = remotes_dir / "unpinned remote.git"
        for bare in (bare_pub, bare_same, bare_dev, bare_unpinned):
            subprocess.run(["git", "init", "--bare", "-q", str(bare)],
                           check=True, env=env, capture_output=True)
        git("remote", "add", "public", str(bare_pub))
        git("remote", "add", "same", str(bare_same))
        git("remote", "add", "dev", str(bare_dev))
        git("remote", "add", "unapproved", str(bare_unpinned))
        git("remote", "add", "cred", CRED_URL)

        (proj_root / "coord" / "base").write_text("main\n", encoding="utf-8")
        run([unio_bin, "remote-policy", "set", "public", "release"])
        run([unio_bin, "remote-policy", "set", "same", "same-remote"])
        run([unio_bin, "remote-policy", "set", "dev", "development"])
        run([unio_bin, "remote-policy", "set", CRED_URL, "release"])

        # Injected local remote-tracking facts; nothing is ever fetched.
        git("update-ref", "refs/remotes/public/main", c1)
        git("update-ref", "refs/remotes/cred/main", c1)

        # ---- usage ---------------------------------------------------------
        cp = run([unio_bin, "publish"], codes=(2,))
        check("publish without preview prints usage", "usage: unio publish preview" in cp.stderr)
        cp = run([unio_bin, "publish", "status"], codes=(2,))
        check("unknown publish subcommand refused", "unknown publish subcommand" in cp.stderr)
        cp = preview("--remote", "public", codes=(2,))
        check("missing required options refused", "usage" in cp.stderr)
        cp = preview("--remote", "public", "--base", c1, "--candidate", c2,
                     "--path", "docs/guide.md", "--path", "docs/guide.md", codes=(1,))
        check("duplicate selected path refused", "duplicate selected path" in cp.stderr)

        # ---- exact destination and base: success ---------------------------
        cp = preview("--remote", "public", "--base", c1, "--candidate", c2,
                     "--path", "docs/guide.md", "--path", "src/app.py",
                     "--path", "src/lib.py", "--path", "docs/old.md", "--json")
        doc = json.loads(cp.stdout)
        check("report kind and observation flag",
              doc["kind"] == "publication-preview" and doc["observation"] is True)
        check("full requested revisions reported",
              doc["revisions"] == {"base": c1, "candidate": c2})
        check("base tied to cached remote-tracking fact",
              doc["base_binding"]["cached"] is True
              and doc["base_binding"]["tracking_ref"] == "refs/remotes/public/main"
              and doc["base_binding"]["cached_tip"] == c1
              and doc["base_binding"]["matches_requested_base"] is True)
        check("cached fact labeled as non-network", "no network" in doc["base_binding"]["source"])
        check("destination redacted and pinned",
              doc["destination"]["display"] == "[destination]"
              and doc["destination"]["role"] == "release"
              and doc["destination"]["pinned"] is True)
        check("destination URL never printed",
              str(bare_pub) not in cp.stdout and "file://" not in cp.stdout)
        changes = {c["path"]: c for c in doc["changes"]}
        check("exact changed selected paths",
              set(changes) == {"docs/guide.md", "src/app.py", "src/lib.py", "docs/old.md"})
        check("modify metadata without reading blobs",
              changes["docs/guide.md"]["status"] == "M"
              and changes["docs/guide.md"]["old_mode"] == "100644"
              and changes["docs/guide.md"]["new_mode"] == "100644"
              and changes["docs/guide.md"]["old_oid"] ==
              git("rev-parse", c1 + ":docs/guide.md").stdout.strip()
              and changes["docs/guide.md"]["new_oid"] ==
              git("rev-parse", c2 + ":docs/guide.md").stdout.strip())
        check("added metadata", changes["src/lib.py"]["status"] == "A"
              and changes["src/lib.py"]["old_oid"] is None
              and changes["src/lib.py"]["new_mode"] == "100644"
              and changes["src/lib.py"]["new_oid"] ==
              git("rev-parse", c2 + ":src/lib.py").stdout.strip())
        check("deleted metadata", changes["docs/old.md"]["status"] == "D"
              and changes["docs/old.md"]["new_oid"] is None
              and changes["docs/old.md"]["old_oid"] ==
              git("rev-parse", c1 + ":docs/old.md").stdout.strip())
        check("omitted changes counted only",
              doc["selected"]["omitted_changes"] == 2
              and doc["selected"]["changed"] == 4
              and doc["selected"]["requested"] == 4
              and doc["selected"]["empty_delta"] is False)
        check("omitted private path names never printed",
              "private/notes.md" not in cp.stdout and "other/private2.md" not in cp.stdout)
        check("digest is deterministic sha256", re.fullmatch(r"[0-9a-f]{64}", doc["digest"]["value"]))
        check("checked facts listed", any("cached remote-tracking" in item for item in doc["checked"]))
        check("pending publish checks listed",
              any("push" in item for item in doc["pending"]) and len(doc["pending"]) >= 4)
        check("note states preview is not permission", "not permission" in doc["note"])
        digest_full = doc["digest"]["value"]

        # ---- text output ---------------------------------------------------
        cp = preview("--remote", "public", "--base", c1, "--candidate", c2,
                     "--path", "docs/guide.md", "--path", "src/app.py",
                     "--path", "src/lib.py", "--path", "docs/old.md")
        check("text output is human readable",
              cp.stdout.startswith("publication preview (observation; not permission)")
              and c1 in cp.stdout and c2 in cp.stdout)
        check("text output shows cached fact and pending",
              "cached fact" in cp.stdout and "still pending" in cp.stdout)
        check("text digest matches json digest",
              f"sha256:{digest_full}" in cp.stdout)

        # ---- deterministic digest ------------------------------------------
        cp_a = preview("--remote", "public", "--base", c1, "--candidate", c2,
                       "--path", "docs/guide.md", "--path", "src/app.py", "--json")
        cp_b = preview("--remote", "public", "--base", c1, "--candidate", c2,
                       "--path", "src/app.py", "--path", "docs/guide.md", "--json")
        check("digest independent of argument order",
              json.loads(cp_a.stdout)["digest"]["value"] == json.loads(cp_b.stdout)["digest"]["value"])
        cp_c = preview("--remote", "public", "--base", c1, "--candidate", c2b,
                       "--path", "docs/guide.md", "--path", "src/app.py", "--json")
        check("changed delta changes the digest",
              json.loads(cp_c.stdout)["digest"]["value"] != json.loads(cp_a.stdout)["digest"]["value"])

        # ---- empty selected delta ------------------------------------------
        cp = preview("--remote", "public", "--base", c1, "--candidate", c2,
                     "--path", "README.md", "--json")
        doc = json.loads(cp.stdout)
        check("empty selected delta handled explicitly",
              doc["changes"] == [] and doc["selected"]["empty_delta"] is True
              and doc["selected"]["omitted_changes"] == 6
              and re.fullmatch(r"[0-9a-f]{64}", doc["digest"]["value"]))
        cp = preview("--remote", "public", "--base", c1, "--candidate", c1,
                     "--path", "docs/guide.md", "--json")
        doc = json.loads(cp.stdout)
        check("identical revisions give empty delta",
              doc["changes"] == [] and doc["selected"]["empty_delta"] is True)
        cp = preview("--remote", "public", "--base", c1, "--candidate", csym,
                     "--path", "README.md", "--json")
        doc = json.loads(cp.stdout)
        check("unsupported unselected mode only counted",
              doc["changes"] == [] and doc["selected"]["omitted_changes"] == 1)

        # ---- same-remote role and missing cached fact ----------------------
        cp = preview("--remote", "same", "--base", c1, "--candidate", c2,
                     "--path", "docs/guide.md", codes=(1,))
        check("missing cached remote-tracking fact refused",
              "missing locally cached remote-tracking branch 'refs/remotes/same/main'" in cp.stderr)
        git("update-ref", "refs/remotes/same/main", c1)
        cp = preview("--remote", "same", "--base", c1, "--candidate", c2,
                     "--path", "docs/guide.md", "--json")
        check("same-remote destination accepted",
              json.loads(cp.stdout)["destination"]["role"] == "same-remote")

        # ---- wrong or ambiguous destination --------------------------------
        cp = preview("--remote", "dev", "--base", c1, "--candidate", c2,
                     "--path", "docs/guide.md", codes=(1,))
        check("development destination refused",
              "role 'development'" in cp.stderr and "release or same-remote" in cp.stderr)
        cp = preview("--remote", "unapproved", "--base", c1, "--candidate", c2,
                     "--path", "docs/guide.md", codes=(1,))
        check("unpinned destination refused", "not pinned as an owner-approved" in cp.stderr)
        cp = preview("--remote", "nosuch", "--base", c1, "--candidate", c2,
                     "--path", "docs/guide.md", codes=(1,))
        check("unknown remote refused", "no configured push destination" in cp.stderr)
        git("config", "--add", "remote.public.pushurl", str(bare_pub))
        git("config", "--add", "remote.public.pushurl", str(bare_dev))
        cp = preview("--remote", "public", "--base", c1, "--candidate", c2,
                     "--path", "docs/guide.md", codes=(1,))
        check("multi-URL destination refused",
              "exactly one resolved push destination" in cp.stderr
              and str(bare_dev) not in cp.stderr and str(bare_pub) not in cp.stderr)
        git("config", "--unset-all", "remote.public.pushurl")
        # The reproduced probe: two equally pinned push URLs, indistinguishable
        # by policy; only the URL count distinguishes them now.
        run([unio_bin, "remote-policy", "set", str(bare_unpinned), "release"])
        git("config", "--add", "remote.public.pushurl", str(bare_pub))
        git("config", "--add", "remote.public.pushurl", str(bare_unpinned))
        cp = preview("--remote", "public", "--base", c1, "--candidate", c2,
                     "--path", "docs/guide.md", codes=(1,))
        check("two equally pinned push destinations refused",
              "exactly one resolved push destination" in cp.stderr
              and "equally pinned" in cp.stderr
              and str(bare_unpinned) not in cp.stderr and str(bare_pub) not in cp.stderr)
        git("config", "--unset-all", "remote.public.pushurl")
        cp = preview("--remote", "public", "--base", c1, "--candidate", c2,
                     "--path", "docs/guide.md", "--json")
        check("single pinned destination still works",
              json.loads(cp.stdout)["destination"]["pinned"] is True)

        # ---- credential-bearing destination never leaks ---------------------
        cp = preview("--remote", "cred", "--base", c1, "--candidate", c2,
                     "--path", "docs/guide.md", "--json")
        check("credential destination pinned and redacted",
              "unio-preview-token" not in cp.stdout and "example.invalid" not in cp.stdout
              and json.loads(cp.stdout)["destination"]["display"] == "[destination]")

        # ---- ambient repository override refused (two-repository repro) ----
        # Repository B: a second synthetic checkout whose remote is pinned to
        # the very same destination URL as project A's policy entry, with its
        # own branch cache and its own commits. Before the fix, ambient
        # GIT_DIR=B let B's cached tracking fact and commit ids pass
        # alongside A's policy: the guard's destination read and the
        # object reads both resolved against B.
        side_root = base / "second synthetic checkout"
        side_repo = side_root / "repo"
        side_repo.mkdir(parents=True)
        run(["git", "init", "-q", "-b", "main"], cwd=side_repo)
        (side_repo / "guide.md").write_text("b1\n", encoding="utf-8")
        run(["git", "add", "-A"], cwd=side_repo)
        run(["git", "commit", "-qm", "side base"], cwd=side_repo)
        b1 = run(["git", "rev-parse", "HEAD"], cwd=side_repo).stdout.strip()
        (side_repo / "guide.md").write_text("b2\n", encoding="utf-8")
        run(["git", "add", "-A"], cwd=side_repo)
        run(["git", "commit", "-qm", "side candidate"], cwd=side_repo)
        b2 = run(["git", "rev-parse", "HEAD"], cwd=side_repo).stdout.strip()
        run(["git", "remote", "add", "public", str(bare_pub)], cwd=side_repo)
        run(["git", "update-ref", "refs/remotes/public/main", b1], cwd=side_repo)
        side_git_dir = str(side_repo / ".git")
        cp = preview("--remote", "public", "--base", b1, "--candidate", b2,
                     "--path", "guide.md", codes=(1,),
                     extra={"GIT_DIR": side_git_dir})
        check("ambient GIT_DIR override refused before any inspection",
              "GIT_DIR" in cp.stderr and "per-repository" in cp.stderr
              and "unset" in cp.stderr.lower())
        check("override refusal never prints the override value or the other checkout",
              side_git_dir not in cp.stderr and str(side_root) not in cp.stderr
              and str(side_root) not in cp.stdout and "guide.md" not in cp.stderr)
        check("no output names the unrelated checkout's commits",
              b1 not in cp.stdout and b2 not in cp.stdout
              and b1 not in cp.stderr and b2 not in cp.stderr)
        cp = preview("--remote", "public", "--base", b1, "--candidate", b2,
                     "--path", "guide.md", codes=(1,))
        check("without the override the other repository's commits are refused",
              "does not resolve to an exact commit" in cp.stderr)
        # Baseline: the identical preview against project A's own checkout
        # still succeeds (explicit config paths such as GIT_CONFIG_GLOBAL,
        # set for this whole suite, stay supported and are not overrides).
        cp = preview("--remote", "public", "--base", c1, "--candidate", c2,
                     "--path", "docs/guide.md", "--json")
        check("baseline preview without the override succeeds",
              json.loads(cp.stdout)["revisions"] == {"base": c1, "candidate": c2})

        # ---- wrong base ------------------------------------------------------
        cp = preview("--remote", "public", "--base", c3, "--candidate", c2,
                     "--path", "docs/guide.md", codes=(1,))
        check("changed base refused",
              "changed base" in cp.stderr and "does not equal" in cp.stderr)
        cp = preview("--remote", "public", "--base", c1[:12], "--candidate", c2,
                     "--path", "docs/guide.md", codes=(1,))
        check("abbreviated base refused", "exact full lowercase hex commit id" in cp.stderr)
        cp = preview("--remote", "public", "--base", "main", "--candidate", c2,
                     "--path", "docs/guide.md", codes=(1,))
        check("branch name as base refused", "exact full lowercase hex commit id" in cp.stderr)
        cp = preview("--remote", "public", "--base", "f" * 40, "--candidate", c2,
                     "--path", "docs/guide.md", codes=(1,))
        check("nonexistent base refused", "does not resolve to an exact commit" in cp.stderr)
        cp = preview("--remote", "public", "--base", c1, "--candidate", c0,
                     "--path", "docs/guide.md", codes=(1,))
        check("non-ancestor candidate refused", "not an ancestor" in cp.stderr)
        tree_oid = git("rev-parse", c1 + "^{tree}").stdout.strip()
        cp = preview("--remote", "public", "--base", c1, "--candidate", tree_oid,
                     "--path", "docs/guide.md", codes=(1,))
        check("tree object as candidate refused", "does not resolve to an exact commit" in cp.stderr)
        blob_oid = git("rev-parse", c1 + ":README.md").stdout.strip()
        cp = preview("--remote", "public", "--base", blob_oid, "--candidate", c2,
                     "--path", "docs/guide.md", codes=(1,))
        check("blob object as base refused", "does not resolve to an exact commit" in cp.stderr)

        # ---- selected path refusals -----------------------------------------
        for label, path, reason in (
            ("secret .env", ".env", "secret-looking"),
            ("secret credentials", "prod/credentials.yaml", "secret-looking"),
            ("secret key file", "keys/id_rsa", "secret-looking"),
            ("secret certificate", "tls/server.pem", "secret-looking"),
            ("parent escape", "../outside.txt", "safe"),
            ("absolute path", "/etc/passwd", "relative"),
            ("glob path", "src/*.py", "glob"),
            ("dot component", "docs/./guide.md", "safe"),
            ("git dir path", ".git/config", ".git directory"),
        ):
            args = ["--remote", "public", "--base", c1, "--candidate", c2,
                    "--path", path]
            cp = preview(*args, codes=(1,))
            check(f"selected path refused: {label}", reason in cp.stderr)
        cp = preview("--remote", "public", "--base", c1, "--candidate", csym,
                     "--path", "docs/link.md", codes=(1,))
        check("unsupported mode refused", "unsupported file mode 120000" in cp.stderr)

        # ---- overlay dependency between additions and omitted deletions ----
        git("checkout", "-q", "-b", "ovparent", c1)
        (repo / "abc").write_text("abc v1\n", encoding="utf-8")
        git("add", "-A")
        git("commit", "-qm", "overlay base: regular file abc")
        cov_base = git("rev-parse", "HEAD").stdout.strip()
        (repo / "abc").unlink()
        (repo / "abc").mkdir()
        (repo / "abc" / "item").write_text("abc item\n", encoding="utf-8")
        git("add", "-A")
        git("commit", "-qm", "overlay candidate: file abc becomes abc/item")
        cov_cand = git("rev-parse", "HEAD").stdout.strip()
        git("checkout", "-q", "-b", "ovchild", c1)
        (repo / "abc").mkdir()
        (repo / "abc" / "item").write_text("abc item\n", encoding="utf-8")
        git("add", "-A")
        git("commit", "-qm", "overlay reverse base: file abc/item")
        cov_rbase = git("rev-parse", "HEAD").stdout.strip()
        (repo / "abc" / "item").unlink()
        (repo / "abc").rmdir()
        (repo / "abc").write_text("abc v2\n", encoding="utf-8")
        git("add", "-A")
        git("commit", "-qm", "overlay reverse candidate: abc/item becomes file abc")
        cov_rcand = git("rev-parse", "HEAD").stdout.strip()
        git("checkout", "-q", "main")
        git("update-ref", "refs/remotes/public/main", cov_base)
        cp = preview("--remote", "public", "--base", cov_base, "--candidate", cov_cand,
                     "--path", "abc/item", codes=(1,))
        check("omitted parent deletion blocks selected child addition",
              "cannot overlay the base tree" in cp.stderr and "prerequisite" in cp.stderr)
        check("omitted parent path never named",
              "'abc'" not in cp.stderr and cp.stderr.count("abc") == cp.stderr.count("abc/item"))
        cp = preview("--remote", "public", "--base", cov_base, "--candidate", cov_cand,
                     "--path", "abc", "--path", "abc/item", "--json")
        doc = json.loads(cp.stdout)
        check("explicit prerequisite deletion lets the preview work",
              {c["path"]: c["status"] for c in doc["changes"]} == {"abc": "D", "abc/item": "A"})
        git("update-ref", "refs/remotes/public/main", cov_rbase)
        cp = preview("--remote", "public", "--base", cov_rbase, "--candidate", cov_rcand,
                     "--path", "abc", codes=(1,))
        check("omitted child deletion blocks selected parent addition",
              "cannot overlay the base tree" in cp.stderr and "prerequisite" in cp.stderr)
        cp = preview("--remote", "public", "--base", cov_rbase, "--candidate", cov_rcand,
                     "--path", "abc", "--path", "abc/item", "--json")
        doc = json.loads(cp.stdout)
        check("reverse overlay works with every prerequisite selected",
              {c["path"]: c["status"] for c in doc["changes"]} == {"abc": "A", "abc/item": "D"})
        git("update-ref", "refs/remotes/public/main", c1)

        # ---- working tree and ref stability ---------------------------------
        refs_before = git("for-each-ref").stdout
        status_before = git("status", "--porcelain").stdout
        head_before = git("rev-parse", "HEAD").stdout
        objects_before = git("count-objects", "-v").stdout
        preview("--remote", "public", "--base", c1, "--candidate", c2,
                "--path", "docs/guide.md", "--path", "src/app.py", "--json")
        preview("--remote", "same", "--base", c1, "--candidate", c2,
                "--path", "docs/guide.md", "--json")
        check("refs unchanged by previews", git("for-each-ref").stdout == refs_before)
        check("working tree unchanged by previews",
              git("status", "--porcelain").stdout == status_before)
        check("HEAD unchanged by previews", git("rev-parse", "HEAD").stdout == head_before)
        check("no temporary git objects created",
              git("count-objects", "-v").stdout == objects_before)

        # ---- dirty working tree does not affect tree facts -------------------
        (repo / "docs" / "guide.md").write_text("dirty uncommitted\n", encoding="utf-8")
        cp = preview("--remote", "public", "--base", c1, "--candidate", c2,
                     "--path", "docs/guide.md", "--path", "src/app.py", "--json")
        check("uncommitted changes ignored (no working-directory reads)",
              json.loads(cp.stdout)["digest"]["value"] ==
              json.loads(cp_a.stdout)["digest"]["value"])
        git("checkout", "--", "docs/guide.md")

        # ---- policy states ----------------------------------------------------
        policy_file = proj_root / "coord" / "remote-policy.json"
        stored = json.loads(policy_file.read_text(encoding="utf-8"))
        stored["enabled"] = False
        policy_file.write_text(json.dumps(stored, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        cp = preview("--remote", "public", "--base", c1, "--candidate", c2,
                     "--path", "docs/guide.md", codes=(1,))
        check("disabled policy refused", "no enabled remote policy" in cp.stderr)
        stored["enabled"] = True
        policy_file.write_text(json.dumps(stored, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        policy_backup = (proj_root / "coord" / "remote-policy.json").read_bytes()
        policy_file.unlink()
        cp = preview("--remote", "public", "--base", c1, "--candidate", c2,
                     "--path", "docs/guide.md", codes=(1,))
        check("missing policy refused", "no enabled remote policy" in cp.stderr)
        (proj_root / "coord" / "remote-policy.json").write_bytes(policy_backup)
        os.chmod(proj_root / "coord" / "remote-policy.json", 0o600)
        # Every writable temp path here sits inside some Unio project, so the
        # no-project refusal is proven by stubbing the root lookup in-process.
        spec = importlib.util.spec_from_file_location(
            "publication_preview", str(SOURCE / "tools" / "publication-preview.py"))
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        real_guard_loader = mod.load_remote_guard
        no_project_guard = dict(real_guard_loader())
        no_project_guard["find_project_root"] = lambda start=None: None
        mod.load_remote_guard = lambda: no_project_guard
        out, err = io.StringIO(), io.StringIO()
        try:
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                code = mod.main(["preview", "--remote", "public", "--base", c1,
                                 "--candidate", c2, "--path", "docs/guide.md"])
        finally:
            mod.load_remote_guard = real_guard_loader
        check("outside a project refused",
              code == 1 and "not inside a Unio project" in err.getvalue())

        # ---- offline proof through a git wrapper ------------------------------
        git_real = shutil.which("git")
        check("git available for wrapper", bool(git_real))
        wrap = base / "gitwrap"
        wrap.mkdir()
        git_log = base / "git-preview.log"
        wrapper = wrap / "git"
        wrapper.write_text(
            "#!/bin/sh\n"
            "# Match the actual subcommand: git is invoked with global options\n"
            "# first (--no-replace-objects, -C DIR), so $1 is never it.\n"
            "sub=\n"
            "skip=\n"
            "for arg in \"$@\"; do\n"
            "  if [ -n \"$skip\" ]; then skip=; continue; fi\n"
            "  case \"$arg\" in\n"
            "    -C) skip=1;;\n"
            "    -*) ;;\n"
            "    *) sub=$arg; break;;\n"
            "  esac\n"
            "done\n"
            "case \"$sub\" in fetch|ls-remote|push) "
            "echo \"network git command refused: $sub\" >&2; exit 129;; esac\n"
            "printf '%s\\n' \"$*\" >> " + shlex.quote(str(git_log)) + "\n"
            "exec " + shlex.quote(git_real) + " \"$@\"\n", encoding="utf-8")
        wrapper.chmod(0o755)
        # The guard must actually refuse: a naive `case \"$1\"` would never
        # match because git is always called with global options first.
        cp = run([str(wrapper), "fetch"], codes=(129,))
        check("wrapper refuses a bare network subcommand",
              "network git command refused: fetch" in cp.stderr)
        cp = run([str(wrapper), "--no-replace-objects", "-C", str(repo), "ls-remote"],
                 codes=(129,))
        check("wrapper refuses a network subcommand after global options",
              "network git command refused: ls-remote" in cp.stderr)
        cp = preview("--remote", "public", "--base", c1, "--candidate", c2,
                     "--path", "docs/guide.md", "--json",
                     extra={"PATH": str(wrap) + os.pathsep + env["PATH"]})
        logged = git_log.read_text(encoding="utf-8").splitlines()
        check("preview runs with a fetch/push/ls-remote-refusing git",
              json.loads(cp.stdout)["kind"] == "publication-preview" and len(logged) > 3)
        check("tree delta computed via diff-tree",
              any(line.split().count("diff-tree") for line in logged))
        check("no checkout, clone or cat-file git command used",
              not any(re.search(r"(^| )checkout( |$)", line) or " clone " in line
                      or re.search(r"(^| )cat-file( |$)", line) for line in logged))

        # ---- synthetic local partial clone: implicit fetch refused ------------
        # A file:// tree:0 partial clone of a private local bare repo: no
        # external service is contacted. diff-tree wants the base tree, which
        # is absent, so an implicit promisor fetch would normally write a new
        # pack during this supposedly read-only preview.
        pseed = base / "partial seed"
        pseed.mkdir()
        run(["git", "init", "-q", "-b", "main"], cwd=pseed)
        (pseed / "f.txt").write_text("v1\n", encoding="utf-8")
        run(["git", "add", "-A"], cwd=pseed)
        run(["git", "commit", "-qm", "p1"], cwd=pseed)
        p1 = run(["git", "rev-parse", "HEAD"], cwd=pseed).stdout.strip()
        (pseed / "f.txt").write_text("v2\n", encoding="utf-8")
        run(["git", "add", "-A"], cwd=pseed)
        run(["git", "commit", "-qm", "p2"], cwd=pseed)
        p2 = run(["git", "rev-parse", "HEAD"], cwd=pseed).stdout.strip()
        pupstream = remotes_dir / "partial upstream.git"
        run(["git", "clone", "-q", "--bare", str(pseed), str(pupstream)], cwd=base)
        run(["git", "config", "uploadpack.allowFilter", "true"], cwd=pupstream)
        upstream_url = "file://" + str(pupstream)
        pproj = base / "partial clone project"
        pclone = pproj / "repo"
        pproj.mkdir()
        run(["git", "clone", "-q", "--filter=tree:0", upstream_url, str(pclone)], cwd=base)
        run([unio_bin, "init", "mock"], cwd=pclone)
        (pproj / "coord" / "base").write_text("main\n", encoding="utf-8")
        run([unio_bin, "remote-policy", "set", upstream_url, "release"], cwd=pclone)
        run(["git", "update-ref", "refs/remotes/origin/main", p1], cwd=pclone)

        def object_files(repo_dir):
            return sorted((str(p.relative_to(repo_dir / ".git" / "objects")), p.stat().st_size)
                           for p in (repo_dir / ".git" / "objects").rglob("*") if p.is_file())

        objects_before = object_files(pclone)
        cp = run([unio_bin, "publish", "preview", "--remote", "origin", "--base", p1,
                  "--candidate", p2, "--path", "f.txt"], cwd=pclone, codes=(1,))
        check("partial clone missing tree refused without implicit fetch",
              "implicit object fetching is refused" in cp.stderr
              and "never fetches" in cp.stderr)
        check("partial clone refusal never exposes the upstream location",
              "file://" not in cp.stderr and str(pupstream) not in cp.stderr)
        check("partial clone repository object files unchanged",
              object_files(pclone) == objects_before)

        # ---- git failure diagnostics stay generic (no raw stderr) ---------
        # A corrupt loose object makes the allowlisted diff-tree read fail
        # with git stderr that names the local object path; the refusal must
        # stay generic and redacted instead of echoing that stderr.
        cseed = base / "corrupt object project"
        crepo = cseed / "repo"
        crepo.mkdir(parents=True)
        run(["git", "init", "-q", "-b", "main"], cwd=crepo)
        (crepo / "f.txt").write_text("v1\n", encoding="utf-8")
        run(["git", "add", "-A"], cwd=crepo)
        run(["git", "commit", "-qm", "c1"], cwd=crepo)
        k1 = run(["git", "rev-parse", "HEAD"], cwd=crepo).stdout.strip()
        (crepo / "f.txt").write_text("v2\n", encoding="utf-8")
        run(["git", "add", "-A"], cwd=crepo)
        run(["git", "commit", "-qm", "c2"], cwd=crepo)
        k2 = run(["git", "rev-parse", "HEAD"], cwd=crepo).stdout.strip()
        run([unio_bin, "init", "mock"], cwd=crepo)
        (cseed / "coord" / "base").write_text("main\n", encoding="utf-8")
        run(["git", "remote", "add", "public", str(bare_pub)], cwd=crepo)
        run([unio_bin, "remote-policy", "set", "public", "release"], cwd=crepo)
        run(["git", "update-ref", "refs/remotes/public/main", k1], cwd=crepo)
        k2_tree = run(["git", "rev-parse", k2 + "^{tree}"], cwd=crepo).stdout.strip()
        loose = crepo / ".git" / "objects" / k2_tree[:2] / k2_tree[2:]
        check("corruptible loose object present", loose.is_file())
        loose.chmod(0o644)
        loose.write_bytes(b"garbage bytes that are not a zlib stream")
        cp = run([unio_bin, "publish", "preview", "--remote", "public", "--base", k1,
                  "--candidate", k2, "--path", "f.txt"], cwd=crepo, codes=(1,))
        check("git read failure refused generically",
              "a read-only git diff-tree read failed" in cp.stderr
              and "withheld" in cp.stderr)
        check("git failure redaction never prints the local object path",
              ".git/objects" not in cp.stderr and str(crepo) not in cp.stderr
              and str(loose) not in cp.stderr and "garbage" not in cp.stderr)

        # ---- in-process module checks -----------------------------------------
        spec = importlib.util.spec_from_file_location(
            "publication_preview", str(SOURCE / "tools" / "publication-preview.py"))
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        guard_ns = mod.load_remote_guard()
        check("preview reuses the canonical remote guard",
              callable(guard_ns.get("load_policy"))
              and callable(guard_ns.get("match_destination_to_role")))

        real_run = subprocess.run
        recorded = []
        known = {"rev-parse", "merge-base", "diff-tree", "remote", "check-ref-format"}

        def git_subcommand(argv_cmd):
            # The actual subcommand, not the first argv field: git runs with
            # global options (--no-replace-objects, -C DIR) before it.
            args = argv_cmd[1:]
            i = 0
            while i < len(args):
                if args[i] == "-C":
                    i += 2
                    continue
                if str(args[i]).startswith("-"):
                    i += 1
                    continue
                return args[i]
            return None

        def recording_run(*a, **k):
            argv_cmd = a[0] if a else k.get("args")
            if isinstance(argv_cmd, list) and argv_cmd and argv_cmd[0] == "git":
                recorded.append(git_subcommand(argv_cmd) or "<none>")
            return real_run(*a, **k)

        out, err = io.StringIO(), io.StringIO()
        prev_cwd = os.getcwd()
        os.chdir(repo)
        try:
            subprocess.run = recording_run
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                code = mod.main(["preview", "--remote", "public", "--base", c1,
                                 "--candidate", c2, "--path", "docs/guide.md", "--json"])
        finally:
            subprocess.run = real_run
            os.chdir(prev_cwd)
        check("in-process preview succeeds",
              code == 0 and json.loads(out.getvalue())["revisions"]["base"] == c1)
        check("in-process git commands are read-only and offline",
              recorded and all(sub in known for sub in recorded)
              and "rev-parse" in recorded and "diff-tree" in recorded)

        real_tracking = mod.read_tracking
        state = {"calls": 0}

        def drifting_tracking(repo_dir, tracking_ref):
            state["calls"] += 1
            if state["calls"] > 1:
                return c3
            return real_tracking(repo_dir, tracking_ref)

        mod.read_tracking = drifting_tracking
        out, err = io.StringIO(), io.StringIO()
        os.chdir(repo)
        try:
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                code = mod.main(["preview", "--remote", "public", "--base", c1,
                                 "--candidate", c2, "--path", "docs/guide.md"])
        finally:
            mod.read_tracking = real_tracking
            os.chdir(prev_cwd)
        check("destination drift refused",
              code == 1 and "destination drift" in err.getvalue())

        real_commit = mod.resolve_commit
        state2 = {"calls": 0}

        def drifting_commit(repo_dir, label, oid):
            state2["calls"] += 1
            if state2["calls"] > 3:
                # The re-verification resolves the same input to a different object.
                return oid[:-1] + ("0" if oid[-1] != "0" else "1")
            return real_commit(repo_dir, label, oid)

        mod.resolve_commit = drifting_commit
        out, err = io.StringIO(), io.StringIO()
        os.chdir(repo)
        try:
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                code = mod.main(["preview", "--remote", "public", "--base", c1,
                                 "--candidate", c2, "--path", "docs/guide.md"])
        finally:
            mod.resolve_commit = real_commit
            os.chdir(prev_cwd)
        check("source change refused",
              code == 1 and "source change" in err.getvalue())

        # ---- tracking preview: offline stub gh (issue #30) -----------------
        # The installed `unio track` is exercised against a stub gh on PATH.
        # The stub answers explicit GET requests to github.com from fixture
        # JSON or, for the comment workflow, from a private state file (GET
        # user and GET the issue comments); it requires disabled interactive
        # prompts, requires the raw-sha Accept header for tag commit
        # lookups, refuses every other method and endpoint, performs only
        # the single allowed issue-comment POST/PATCH with one JSON object
        # on stdin, logs its full argv plus every write attempt, and never
        # contacts any network service.
        gh_stub_dir = base / "gh stub"
        gh_stub_dir.mkdir()
        gh_stub = gh_stub_dir / "gh"
        gh_log = base / "gh-calls.log"
        gh_fixtures = base / "gh-fixtures.json"
        # Private stub-side remote state: the GET user and issue-comment
        # facts plus the mutable comment list the one allowed write changes.
        gh_state = base / "gh-stub-state.json"
        gh_writes_log = base / "gh-writes.log"
        gh_stub.write_text(
            "#!/usr/bin/env python3\n"
            "import json, os, re, sys, time\n"
            "argv = sys.argv[1:]\n"
            "log = os.environ.get('UNIO_GH_STUB_LOG')\n"
            "if log:\n"
            "    with open(log, 'a', encoding='utf-8') as fh:\n"
            "        fh.write(json.dumps(argv) + '\\n')\n"
            "if argv[:1] != ['api']:\n"
            "    sys.stderr.write('stub gh: only api is supported\\n')\n"
            "    sys.exit(3)\n"
            "\n"
            "def option(name):\n"
            "    return argv[argv.index(name) + 1] if name in argv else None\n"
            "\n"
            "def die(msg, code):\n"
            "    sys.stderr.write('stub gh: ' + msg + '\\n')\n"
            "    sys.exit(code)\n"
            "\n"
            "method = option('--method')\n"
            "if option('--hostname') != 'github.com' \\\n"
            "        or method not in ('GET', 'POST', 'PATCH'):\n"
            "    die('only explicit GET, POST and PATCH to github.com are supported', 3)\n"
            "endpoint = ''\n"
            "for arg in argv[1:]:\n"
            "    if arg == 'user' or arg == '/user' \\\n"
            "            or arg.startswith('repos/') or arg.startswith('/repos/'):\n"
            "        endpoint = arg\n"
            "norm = endpoint[1:] if endpoint.startswith('/') else endpoint\n"
            "GET_COMMENTS = re.compile(\n"
            "    r'^repos/[^/]+/[^/]+/issues/\\d+/comments\\?per_page=100$')\n"
            "POST_COMMENT = re.compile(r'^repos/[^/]+/[^/]+/issues/\\d+/comments$')\n"
            "PATCH_COMMENT = re.compile(r'^repos/[^/]+/[^/]+/issues/comments/\\d+$')\n"
            "allowed_write = (method == 'POST' and POST_COMMENT.match(norm)) \\\n"
            "    or (method == 'PATCH' and PATCH_COMMENT.match(norm))\n"
            "if method != 'GET' and not allowed_write:\n"
            "    die('only explicit GET, POST and PATCH to github.com are supported', 3)\n"
            "if os.environ.get('GH_PROMPT_DISABLED') != '1':\n"
            "    die('interactive prompts must be disabled', 7)\n"
            "with open(os.environ['UNIO_GH_STUB_FIXTURES'], encoding='utf-8') as fh:\n"
            "    fixtures = json.load(fh)\n"
            "state = None\n"
            "state_path = os.environ.get('UNIO_GH_STUB_STATE')\n"
            "if state_path and os.path.exists(state_path):\n"
            "    with open(state_path, encoding='utf-8') as fh:\n"
            "        state = json.load(fh)\n"
            "if method == 'GET':\n"
            "    if norm == 'user':\n"
            "        if state is None:\n"
            "            die('unexpected endpoint', 4)\n"
            "        sys.stdout.write(json.dumps(state['user']))\n"
            "        sys.exit(0)\n"
            "    if GET_COMMENTS.match(norm):\n"
            "        if state is None:\n"
            "            die('unexpected endpoint', 4)\n"
            "        sys.stdout.write(json.dumps(state['comments']))\n"
            "        sys.exit(0)\n"
            "    if '/commits/refs/tags/' in endpoint \\\n"
            "            and option('-H') != 'Accept: application/vnd.github.sha':\n"
            "        die('tag commit lookups must request the raw sha media type', 6)\n"
            "    if endpoint not in fixtures:\n"
            "        die('unexpected endpoint', 4)\n"
            "    item = fixtures[endpoint]\n"
            "    if item.get('fail'):\n"
            "        sys.stderr.write('gh: token ghp_STUBSECRET123 invalid for this repo\\n')\n"
            "        sys.exit(1)\n"
            "    if 'slow' in item:\n"
            "        time.sleep(item['slow'])\n"
            "    if 'raw' in item:\n"
            "        sys.stdout.write(item['raw'])\n"
            "    else:\n"
            "        sys.stdout.write(json.dumps(item['json']))\n"
            "    sys.exit(0)\n"
            "if option('--input') != '-':\n"
            "    die('writes must stream the JSON body on stdin via --input -', 5)\n"
            "raw = sys.stdin.read(1048577)\n"
            "writes_log = os.environ.get('UNIO_GH_STUB_WRITES_LOG')\n"
            "if writes_log:\n"
            "    with open(writes_log, 'a', encoding='utf-8') as fh:\n"
            "        fh.write(json.dumps({'method': method, 'endpoint': endpoint,\n"
            "                             'argv': argv, 'stdin': raw}) + '\\n')\n"
            "try:\n"
            "    payload = json.loads(raw)\n"
            "except ValueError:\n"
            "    payload = None\n"
            "if not isinstance(payload, dict) or set(payload) != {'body'} \\\n"
            "        or not isinstance(payload['body'], str):\n"
            "    die('the write payload must be one JSON object with only a body', 5)\n"
            "if state is None:\n"
            "    die('unexpected endpoint', 4)\n"
            "mode = state.get('mode', 'ok')\n"
            "if mode == 'fail':\n"
            "    sys.stderr.write('gh: connection reset during the write\\n')\n"
            "    sys.exit(1)\n"
            "if mode == 'ambiguous':\n"
            "    sys.stdout.write('HTTP/2.0 201 created but this is not json')\n"
            "    sys.exit(0)\n"
            "actor = dict(state['user'])\n"
            "if mode == 'wrong_author':\n"
            "    actor = {'id': 999999, 'login': 'someone-else'}\n"
            "body = payload['body']\n"
            "if mode == 'wrong_body':\n"
            "    body = body + ' TAMPERED'\n"
            "if method == 'POST':\n"
            "    cid = state['next_id']\n"
            "    state['next_id'] = cid + 1\n"
            "    comment = {'id': cid, 'body': body, 'user': actor,\n"
            "                'issue_url': 'https://api.github.com/'\n"
            "                + norm[:-len('/comments')],\n"
            "                'created_at': '2026-02-03T00:00:00Z',\n"
            "                'updated_at': '2026-02-03T00:00:00Z'}\n"
            "    state['comments'].append(comment)\n"
            "else:\n"
            "    cid = int(norm.rsplit('/', 1)[1])\n"
            "    comment = next((c for c in state['comments'] if c['id'] == cid),\n"
            "                   None)\n"
            "    if comment is None:\n"
            "        sys.stderr.write('gh: comment not found\\n')\n"
            "        sys.exit(1)\n"
            "    comment['body'] = body\n"
            "    comment['user'] = actor\n"
            "    comment['updated_at'] = '2026-02-03T00:00:00Z'\n"
            "with open(state_path, 'w', encoding='utf-8') as fh:\n"
            "    json.dump(state, fh)\n"
            "sys.stdout.write(json.dumps(comment))\n",
            encoding="utf-8")
        gh_stub.chmod(0o755)

        TRK_REPO = "owner/repo"
        TRK_TAG = "v1.0"
        TRK_SHA = "f" * 40
        TRK_ISSUE = 30
        EP_RELEASE = f"repos/{TRK_REPO}/releases/tags/{TRK_TAG}"
        EP_COMMIT = f"repos/{TRK_REPO}/commits/refs/tags/{TRK_TAG}"
        EP_ISSUE = f"repos/{TRK_REPO}/issues/{TRK_ISSUE}"
        # Distinctive strings that must never reach any output surface.
        CONTRIB_SECRET = "UNIQUE-CONTRIBUTOR-TEXT-987654321"
        CONTRIB_LOGIN = "octo-ghost-admin"

        def track_env(extra=None):
            merged = {
                "PATH": str(gh_stub_dir) + os.pathsep + env["PATH"],
                "UNIO_GH_STUB_FIXTURES": str(gh_fixtures),
                "UNIO_GH_STUB_LOG": str(gh_log),
                "UNIO_GH_STUB_STATE": str(gh_state),
                "UNIO_GH_STUB_WRITES_LOG": str(gh_writes_log),
            }
            merged.update(extra or {})
            return merged

        def track(*args, codes=(0,), extra=None, cwd=repo):
            return run([unio_bin, "track", "preview", *args],
                       cwd=cwd, codes=codes, extra=track_env(extra))

        def set_gh_fixtures(release, commit, issue):
            gh_fixtures.write_text(json.dumps({
                EP_RELEASE: release, EP_COMMIT: commit, EP_ISSUE: issue},
                ensure_ascii=False), encoding="utf-8")

        def release_item(draft=False, published="2026-01-01T00:00:00Z",
                         tag_name=TRK_TAG, release_id=13579):
            return {"json": {"tag_name": tag_name, "draft": draft,
                            "published_at": published, "id": release_id}}

        def commit_item(sha=TRK_SHA):
            return {"raw": sha + "\n"}

        def issue_item(body=CONTRIB_SECRET, state="open", number=TRK_ISSUE,
                       comments=0, repo=None, user_id=111002,
                       issue_id=987654321, updated="2026-02-02T03:04:05Z"):
            doc = {"number": number, "state": state, "id": issue_id,
                   "user": {"login": CONTRIB_LOGIN, "id": user_id},
                   "repository_url": f"https://api.github.com/repos/{repo or TRK_REPO}",
                   "url": f"https://api.github.com/repos/{TRK_REPO}/issues/{number}",
                   "updated_at": updated, "comments": comments,
                   "html_url": f"https://github.com/{TRK_REPO}/issues/{number}"}
            if body is not None:
                doc["body"] = body
            return {"json": doc}

        def trk_marker(checks="unknown", revision=TRK_SHA, release=TRK_TAG):
            return (f"<!-- unio:tracking v1 release={release} "
                    f"revision={revision} checks={checks} -->")

        def reset_gh_log():
            gh_log.write_text("", encoding="utf-8")

        def gh_log_lines():
            return [json.loads(line) for line in
                    gh_log.read_text(encoding="utf-8").splitlines() if line]

        set_gh_fixtures(release_item(), commit_item(), issue_item())

        # ---- tracking usage and strict option parsing ----------------------
        cp = run([unio_bin, "track"], codes=(2,))
        check("track without preview prints usage",
              "usage: unio track preview" in cp.stderr)
        cp = run([unio_bin, "track", "status"], codes=(2,))
        check("unknown track subcommand refused",
              "unknown track subcommand 'status'" in cp.stderr)
        cp = track("--repo", TRK_REPO, codes=(2,))
        check("missing required tracking options refused",
              "usage: unio track preview" in cp.stderr)
        cp = track("--repo", TRK_REPO, "--release", TRK_TAG, "--issue", "30",
                   "--bogus", "x", codes=(2,))
        check("unknown tracking option refused", "unknown argument '--bogus'" in cp.stderr)
        cp = track("--repo", TRK_REPO, "--release", TRK_TAG, "--issue", "30",
                   "--json", "--json", codes=(2,))
        check("duplicate --json refused", "duplicate option '--json'" in cp.stderr)
        cp = track("--repo", TRK_REPO, "--repo", TRK_REPO, "--release", TRK_TAG,
                   "--issue", "30", codes=(2,))
        check("duplicate --repo refused", "duplicate option '--repo'" in cp.stderr)
        cp = track("--repo", TRK_REPO, "--release", TRK_TAG, "--issue", "30",
                   "--passed", "3", codes=(2,))
        check("partial gate option set refused",
              "must be supplied together" in cp.stderr)

        # ---- invalid values are refusals, never guesses ---------------------
        for label, args, reason in (
            ("repo without slash", ("--repo", "ownerrepo"), "OWNER/REPO"),
            ("repo with extra slash", ("--repo", "a/b/c"), "invalid"),
            ("issue zero", ("--issue", "0"), "positive issue number"),
            ("issue text", ("--issue", "abc"), "positive issue number"),
            ("tag with space", ("--release", "v1 0"), "safe git tag name"),
            ("tag parent escape", ("--release", "../x"), "safe git tag name"),
            ("tag dot component", ("--release", "foo/./v1"), "safe git tag name"),
            ("tag empty component", ("--release", "foo//v1"), "safe git tag name"),
            ("tag hidden component", ("--release", "foo/.v1"), "safe git tag name"),
            ("tag lock component", ("--release", "foo/v1.lock/bar"), "safe git tag name"),
            ("short gate revision", ("--gate-revision", "f" * 12, "--passed", "1",
                                     "--total", "2"), "full lowercase hex"),
            ("total zero", ("--gate-revision", TRK_SHA, "--passed", "0",
                            "--total", "0"), "at least 1"),
            ("passed over total", ("--gate-revision", TRK_SHA, "--passed", "6",
                                  "--total", "5"), "exceeds --total"),
            ("negative count", ("--gate-revision", TRK_SHA, "--passed", "-1",
                                "--total", "5"), "plain decimal count"),
        ):
            values = {"--repo": TRK_REPO, "--release": TRK_TAG, "--issue": "30",
                      "--gate-revision": None, "--passed": None, "--total": None}
            for i in range(0, len(args), 2):
                values[args[i]] = args[i + 1]
            cmd = []
            for name, value in values.items():
                if value is not None:
                    cmd += [name, value]
            cp = track(*cmd, codes=(1,))
            check(f"tracking value refused: {label}", reason in cp.stderr)

        # ---- tracking success: no gate counts -> status unknown --------------
        reset_gh_log()
        cp = track("--repo", TRK_REPO, "--release", TRK_TAG, "--issue", "30", "--json")
        doc = json.loads(cp.stdout)
        check("tracking report kind and observation flag",
              doc["kind"] == "tracking-preview" and doc["observation"] is True)
        check("no counts means gate status unknown, never guessed",
              doc["gate"]["status"] == "unknown"
              and doc["gate"]["passed"] is None and doc["gate"]["total"] is None)
        check("release resolved published and not draft",
              doc["release"] == {"tag": TRK_TAG, "published": True, "draft": False})
        check("tag commit resolved exactly", doc["revision"] == TRK_SHA)
        check("issue open and not a pull request",
              doc["issue"] == {"number": TRK_ISSUE, "state": "open",
                               "is_pull_request": False})
        check("absent marker proposes adding one",
              doc["marker"]["state"] == "absent" and doc["marker"]["existing"] is None
              and doc["action"] == "add")
        check("suggested comment is bounded",
              0 < len(doc["suggested_markdown"]) <= 2000
              and len(doc["suggested_markdown"].splitlines()) <= 6)
        check("suggested marker uses unknown checks",
              doc["marker"]["proposed"] == trk_marker("unknown"))
        check("tracking pending list keeps the human in charge",
              len(doc["pending"]) >= 3
              and any("never closed" in item for item in doc["pending"]))
        check("marker comparison stated as body-only",
              any("issue body only" in item and "never updates that body" in item
                  for item in doc["checked"]))
        cp = track("--repo", TRK_REPO, "--release", TRK_TAG, "--issue", "30")
        check("tracking text output is human readable",
              cp.stdout.startswith("tracking preview (observation")
              and TRK_TAG in cp.stdout and TRK_SHA in cp.stdout)
        check("gate status reported unknown in text",
              "unknown (no counts supplied)" in cp.stdout)

        # ---- tracking: only Unio's own marker is compared --------------------
        body = (f"Contributor prose mentioning unio:tracking as a word.\n"
                f"<!-- an ordinary contributor comment -->\n"
                f"{CONTRIB_SECRET} by {CONTRIB_LOGIN}\n")
        set_gh_fixtures(release_item(), commit_item(), issue_item(body=body))
        cp = track("--repo", TRK_REPO, "--release", TRK_TAG, "--issue", "30", "--json")
        doc = json.loads(cp.stdout)
        check("contributor comments and prose are not markers",
              doc["marker"]["state"] == "absent" and doc["action"] == "add")

        # ---- tracking: operator counts, partial vs all-passed ----------------
        cp = track("--repo", TRK_REPO, "--release", TRK_TAG, "--issue", "30",
                   "--gate-revision", TRK_SHA, "--passed", "3", "--total", "5",
                   "--json")
        doc = json.loads(cp.stdout)
        check("partial counts reported exactly",
              doc["gate"]["status"] == "partial"
              and doc["gate"]["passed"] == 3 and doc["gate"]["total"] == 5)
        check("counts labeled operator-supplied, never native proof",
              "operator-supplied" in doc["gate"]["source"].lower()
              and any("never treated as native proof" in item for item in doc["checked"]))
        check("partial suggested marker carries the counts",
              doc["marker"]["proposed"] == trk_marker("3/5"))
        cp = track("--repo", TRK_REPO, "--release", TRK_TAG, "--issue", "30",
                   "--gate-revision", TRK_SHA, "--passed", "0", "--total", "5",
                   "--json")
        check("zero passed is still partial, never all-passed",
              json.loads(cp.stdout)["gate"]["status"] == "partial")
        cp = track("--repo", TRK_REPO, "--release", TRK_TAG, "--issue", "30",
                   "--gate-revision", TRK_SHA, "--passed", "5", "--total", "5",
                   "--json")
        doc = json.loads(cp.stdout)
        check("all-passed reported exactly",
              doc["gate"]["status"] == "all-passed"
              and doc["marker"]["proposed"] == trk_marker("5/5"))
        lowered = doc["suggested_markdown"].lower()
        check("all-passed never suggests closing or completion",
              "close" not in lowered and "complet" not in lowered
              and "ready" not in lowered
              and "stays open until a human decides" in lowered)

        # ---- tracking: mismatched gate revision refused ------------------------
        cp = track("--repo", TRK_REPO, "--release", TRK_TAG, "--issue", "30",
                   "--gate-revision", "e" * 40, "--passed", "5", "--total", "5",
                   codes=(1,))
        check("mismatched gate revision refused",
              "mismatched gate revision" in cp.stderr and "does not equal" in cp.stderr)

        # ---- tracking: marker no-op, staleness and ambiguity -----------------
        set_gh_fixtures(release_item(), commit_item(),
                       issue_item(body=f"notes\n{trk_marker('3/5')}\n"))
        cp = track("--repo", TRK_REPO, "--release", TRK_TAG, "--issue", "30",
                   "--gate-revision", TRK_SHA, "--passed", "3", "--total", "5",
                   "--json")
        doc = json.loads(cp.stdout)
        check("current marker is a no-op",
              doc["action"] == "none" and doc["marker"]["noop"] is True
              and doc["marker"]["state"] == "current"
              and doc["suggested_markdown"] is None)
        cp = track("--repo", TRK_REPO, "--release", TRK_TAG, "--issue", "30",
                   "--gate-revision", TRK_SHA, "--passed", "5", "--total", "5",
                   "--json")
        doc = json.loads(cp.stdout)
        check("stale marker proposes replacing only the owned marker",
              doc["action"] == "replace" and doc["marker"]["state"] == "stale"
              and doc["marker"]["existing"]["line"] == trk_marker("3/5")
              and doc["marker"]["proposed"] == trk_marker("5/5"))
        set_gh_fixtures(release_item(), commit_item(),
                       issue_item(body=f"empty body marker below\n\n"))
        cp = track("--repo", TRK_REPO, "--release", TRK_TAG, "--issue", "30", "--json")
        doc = json.loads(cp.stdout)
        check("empty body has no marker and proposes one",
              doc["marker"]["state"] == "absent" and doc["action"] == "add")
        set_gh_fixtures(release_item(), commit_item(),
                       issue_item(body=f"first {trk_marker()}\nsecond {trk_marker()}\n"))
        cp = track("--repo", TRK_REPO, "--release", TRK_TAG, "--issue", "30",
                   codes=(1,))
        check("duplicate markers refused as ambiguous",
              "2 Unio tracking marker lines" in cp.stderr
              and "ambiguous" in cp.stderr)
        set_gh_fixtures(release_item(), commit_item(),
                       issue_item(body=f"<!-- unio:tracking v1 release={TRK_TAG} -->\n"))
        cp = track("--repo", TRK_REPO, "--release", TRK_TAG, "--issue", "30",
                   codes=(1,))
        check("marker with empty fields refused as unreadable",
              "unreadable Unio tracking marker" in cp.stderr
              and "ambiguous" in cp.stderr)
        set_gh_fixtures(release_item(), commit_item(),
                       issue_item(body=f"garbage {trk_marker(revision='e' * 41)}\n"))
        cp = track("--repo", TRK_REPO, "--release", TRK_TAG, "--issue", "30",
                   codes=(1,))
        check("marker with invalid revision refused",
              "unreadable Unio tracking marker" in cp.stderr)

        # ---- tracking: absent/stale/current instructions and copy round trips ----
        # The plain-text action must name the required edit in the issue
        # description, never a bare comment: freshness is compared against
        # the issue body only, so a comment alone never makes the next
        # preview current.
        marker_re = re.compile(r"^marker line\s*:\n  (<!-- unio:tracking v1 [^\n]* -->)$",
                               re.MULTILINE)

        # absent: append the copyable line on its own line in the description.
        set_gh_fixtures(release_item(), commit_item(),
                        issue_item(body=f"prose line one\n{CONTRIB_SECRET}\n"))
        cp = track("--repo", TRK_REPO, "--release", TRK_TAG, "--issue", "30",
                   "--gate-revision", TRK_SHA, "--passed", "3", "--total", "5")
        check("absent instruction: append the marker line to the issue description",
              "append the copyable marker line" in cp.stdout
              and "on its own line" in cp.stdout
              and "issue description" in cp.stdout
              and "preserving all existing text" in cp.stdout)
        marker_out = marker_re.search(cp.stdout)
        check("absent preview prints the exact copyable marker line separately",
              marker_out is not None and marker_out.group(1) == trk_marker("3/5"))
        check("absent preview states a comment alone never updates the description",
              "a comment alone never" in cp.stdout and "optional" in cp.stdout)
        check("absent instructions never echo contributor text",
              CONTRIB_SECRET not in cp.stdout and CONTRIB_SECRET not in cp.stderr)
        cp = track("--repo", TRK_REPO, "--release", TRK_TAG, "--issue", "30",
                   "--gate-revision", TRK_SHA, "--passed", "3", "--total", "5",
                   "--json")
        doc = json.loads(cp.stdout)
        check("absent JSON names the issue description as the edit destination",
              doc["marker"]["destination"] == "issue description")

        # operator-copy round trip: appending the printed line to the fixture
        # body must make the very next preview a no-op.
        applied_body = f"prose line one\n{CONTRIB_SECRET}\n\n{marker_out.group(1)}\n"
        set_gh_fixtures(release_item(), commit_item(), issue_item(body=applied_body))
        cp = track("--repo", TRK_REPO, "--release", TRK_TAG, "--issue", "30",
                   "--gate-revision", TRK_SHA, "--passed", "3", "--total", "5",
                   "--json")
        doc = json.loads(cp.stdout)
        check("copy round trip: appended line makes the next preview current",
              doc["action"] == "none" and doc["marker"]["state"] == "current"
              and doc["suggested_markdown"] is None
              and doc["marker"]["destination"] is None)

        # stale: replace only the single owned line in the description.
        stale_body = f"head {CONTRIB_SECRET}\n{trk_marker('3/5')}\ntail\n"
        set_gh_fixtures(release_item(), commit_item(), issue_item(body=stale_body))
        cp = track("--repo", TRK_REPO, "--release", TRK_TAG, "--issue", "30",
                   "--gate-revision", TRK_SHA, "--passed", "5", "--total", "5")
        check("stale instruction: replace only the owned line in the issue description",
              "replace only the single owned marker line" in cp.stdout
              and "issue description" in cp.stdout)
        check("stale preview never copies the previous marker into the output",
              trk_marker("3/5") not in cp.stdout)
        marker_out = marker_re.search(cp.stdout)
        check("stale preview prints the exact copyable marker line separately",
              marker_out is not None and marker_out.group(1) == trk_marker("5/5"))

        # operator-copy round trip: replacing only the owned line in the
        # fixture body must make the next preview a no-op.
        updated_body = stale_body.replace(trk_marker("3/5"), marker_out.group(1))
        set_gh_fixtures(release_item(), commit_item(), issue_item(body=updated_body))
        cp = track("--repo", TRK_REPO, "--release", TRK_TAG, "--issue", "30",
                   "--gate-revision", TRK_SHA, "--passed", "5", "--total", "5",
                   "--json")
        doc = json.loads(cp.stdout)
        check("copy round trip: replaced line makes the next preview current",
              doc["action"] == "none" and doc["marker"]["state"] == "current"
              and doc["marker"]["existing"]["line"] == trk_marker("5/5"))

        # current: no edit and no call to action at all.
        set_gh_fixtures(release_item(), commit_item(),
                        issue_item(body=f"notes\n{trk_marker('3/5')}\n"))
        cp = track("--repo", TRK_REPO, "--release", TRK_TAG, "--issue", "30",
                   "--gate-revision", TRK_SHA, "--passed", "3", "--total", "5")
        check("current marker needs no edit and no call to action",
              "none (the tracked marker is already current)" in cp.stdout
              and "body edit" not in cp.stdout and "marker line" not in cp.stdout
              and "suggested comment" not in cp.stdout)

        # ---- tracking: remote state refusals -----------------------------------
        set_gh_fixtures(release_item(draft=True), commit_item(), issue_item())
        cp = track("--repo", TRK_REPO, "--release", TRK_TAG, "--issue", "30",
                   codes=(1,))
        check("draft release refused", "is a draft" in cp.stderr
              and "published releases" in cp.stderr)
        set_gh_fixtures(release_item(published=None), commit_item(), issue_item())
        cp = track("--repo", TRK_REPO, "--release", TRK_TAG, "--issue", "30",
                   codes=(1,))
        check("unpublished release refused", "not published" in cp.stderr)
        set_gh_fixtures(release_item(), commit_item(),
                       issue_item(state="closed"))
        cp = track("--repo", TRK_REPO, "--release", TRK_TAG, "--issue", "30",
                   codes=(1,))
        check("closed issue refused", "is closed" in cp.stderr)
        pr = issue_item()
        pr["json"]["pull_request"] = {"url": "https://github.com/owner/repo/pull/30"}
        set_gh_fixtures(release_item(), commit_item(), pr)
        cp = track("--repo", TRK_REPO, "--release", TRK_TAG, "--issue", "30",
                   codes=(1,))
        check("pull request refused", "is a pull request" in cp.stderr)
        set_gh_fixtures({"json": {"tag_name": "other", "draft": False,
                                  "published_at": "2026-01-01T00:00:00Z"}},
                        commit_item(), issue_item())
        cp = track("--repo", TRK_REPO, "--release", TRK_TAG, "--issue", "30",
                   codes=(1,))
        check("release response naming another tag refused",
              "reports a different tag" in cp.stderr)
        set_gh_fixtures(release_item(), {"raw": "not-a-sha"}, issue_item())
        cp = track("--repo", TRK_REPO, "--release", TRK_TAG, "--issue", "30",
                   codes=(1,))
        check("commit response without exact sha refused",
              "no exact full commit id" in cp.stderr)

        # ---- tracking: API failure, time limit, bounds, sanitization ----------
        reset_gh_log()
        set_gh_fixtures({"fail": True}, commit_item(), issue_item())
        cp = track("--repo", TRK_REPO, "--release", TRK_TAG, "--issue", "30",
                   codes=(1,))
        check("gh api failure refused generically",
              "gh api GET request failed" in cp.stderr
              and "never printed" in cp.stderr)
        check("gh failure never echoes gh stderr or secrets",
              "ghp_STUBSECRET123" not in cp.stderr and "token" not in cp.stderr.lower()
              and "invalid for this repo" not in cp.stderr)
        set_gh_fixtures({"slow": 8}, commit_item(), issue_item())
        cp = track("--repo", TRK_REPO, "--release", TRK_TAG, "--issue", "30",
                   extra={"UNIO_TRACK_TIMEOUT": "2"}, codes=(1,))
        check("slow gh response hits the time limit",
              "exceeded the time limit" in cp.stderr and "no partial response" in cp.stderr)
        cp = track("--repo", TRK_REPO, "--release", TRK_TAG, "--issue", "30",
                   extra={"UNIO_TRACK_TIMEOUT": "abc"}, codes=(1,))
        check("invalid timeout value refused", "UNIO_TRACK_TIMEOUT" in cp.stderr)
        set_gh_fixtures({"raw": "x" * 1048577}, commit_item(), issue_item())
        cp = track("--repo", TRK_REPO, "--release", TRK_TAG, "--issue", "30",
                   codes=(1,))
        check("unbounded response refused",
              "exceeds the response size bound" in cp.stderr)
        set_gh_fixtures({"raw": "not json at all"}, commit_item(), issue_item())
        cp = track("--repo", TRK_REPO, "--release", TRK_TAG, "--issue", "30",
                   codes=(1,))
        check("malformed response refused", "not valid UTF-8 JSON" in cp.stderr)
        set_gh_fixtures({"raw": "[" * 100000 + "]" * 100000}, commit_item(),
                        issue_item())
        cp = track("--repo", TRK_REPO, "--release", TRK_TAG, "--issue", "30",
                   codes=(1,))
        check("deeply nested JSON refused without a traceback",
              "not valid UTF-8 JSON" in cp.stderr
              and "Traceback" not in cp.stderr)
        set_gh_fixtures(release_item(), commit_item(),
                       issue_item(body="a" * 65537))
        cp = track("--repo", TRK_REPO, "--release", TRK_TAG, "--issue", "30",
                   codes=(1,))
        check("unbounded issue body refused",
              "exceeds the input bound" in cp.stderr)
        cp = track("--repo", TRK_REPO, "--release", "v9.9", "--issue", "30",
                   codes=(1,))
        check("unknown release endpoint refused as gh failure",
              "gh api GET request failed" in cp.stderr)

        # ---- tracking: GET-only gh, exact endpoints, stable JSON -------------
        set_gh_fixtures(release_item(), commit_item(), issue_item())
        reset_gh_log()
        cp = track("--repo", TRK_REPO, "--release", TRK_TAG, "--issue", "30", "--json")
        calls = gh_log_lines()
        check("exactly three gh calls for one preview", len(calls) == 3)
        check("every gh call is an explicit GET to github.com",
              all("--hostname" in call and call[call.index("--hostname") + 1] == "github.com"
                  and "--method" in call and call[call.index("--method") + 1] == "GET"
                  for call in calls))
        check("gh calls hit exactly the three read-only endpoints",
              [call[-1] for call in calls] == [EP_RELEASE, EP_COMMIT, EP_ISSUE])
        check("every gh call pins an Accept header",
              all("-H" in call for call in calls))
        check("tag commit resolved via the fully qualified ref with the raw sha media type",
              calls[1][calls[1].index("-H") + 1] == "Accept: application/vnd.github.sha")
        check("release and issue calls request JSON",
              all(call[call.index("-H") + 1] == "Accept: application/vnd.github+json"
                  for call in (calls[0], calls[2])))
        cp = run([str(gh_stub), "api", "--hostname", "github.com",
                  "--method", "POST", EP_RELEASE], codes=(3,))
        check("stub gh refuses non-GET methods",
              "only explicit GET" in cp.stderr)
        cp_a = track("--repo", TRK_REPO, "--release", TRK_TAG, "--issue", "30", "--json")
        cp_b = track("--repo", TRK_REPO, "--release", TRK_TAG, "--issue", "30", "--json")
        check("tracking JSON output is stable across runs", cp_a.stdout == cp_b.stdout)

        # ---- tracking: sanitization and no state writes ------------------------
        cp = track("--repo", TRK_REPO, "--release", TRK_TAG, "--issue", "30", "--json")
        check("contributor body text never printed",
              CONTRIB_SECRET not in cp.stdout and CONTRIB_SECRET not in cp.stderr)
        check("account login, id and remote URLs never printed",
              CONTRIB_LOGIN not in cp.stdout and "987654321" not in cp.stdout
              and "13579" not in cp.stdout and "https://github.com" not in cp.stdout)
        refs_before = git("for-each-ref").stdout
        status_before = git("status", "--porcelain").stdout
        conf_before = sorted(str(p.relative_to(base / "conf"))
                             for p in (base / "conf").rglob("*"))
        tree_before = sorted(str(p.relative_to(proj_root))
                             for p in proj_root.rglob("*"))
        track("--repo", TRK_REPO, "--release", TRK_TAG, "--issue", "30",
              "--gate-revision", TRK_SHA, "--passed", "3", "--total", "5", "--json")
        track("--repo", TRK_REPO, "--release", TRK_TAG, "--issue", "30")
        check("tracking preview writes no git state",
              git("for-each-ref").stdout == refs_before
              and git("status", "--porcelain").stdout == status_before)
        check("tracking preview changes no config or project files",
              sorted(str(p.relative_to(base / "conf"))
                     for p in (base / "conf").rglob("*")) == conf_before
              and sorted(str(p.relative_to(proj_root))
                          for p in proj_root.rglob("*")) == tree_before)

        # ---- status-comment workflow (issue #30, comment slice) -----------
        # Black-box tests for the optional explicit comment mode. Preview
        # never writes and never applies implicitly; apply recomputes the
        # plan from fresh facts, performs at most the one allowed POST or
        # PATCH of the managed comment, and records a private pending then
        # terminal JSONL receipt. The stub gh above serves GET user and GET
        # the issue comments from the private state file and performs only
        # the two allowed comment writes; no real provider is contacted.
        ACTOR_ID = 444001
        ACTOR_LOGIN = "unio-release-actor"
        OTHER_ID = 777001
        OTHER_LOGIN = "octo-contributor"
        CONTRIB_NOTE = "UNIQUE-UNRELATED-COMMENT-TEXT-555555"
        CMARK = "<!-- unio:status-comment v1 -->"
        EP_COMMENTS_GET = (
            f"repos/{TRK_REPO}/issues/{TRK_ISSUE}/comments?per_page=100")
        EP_COMMENTS_POST = f"repos/{TRK_REPO}/issues/{TRK_ISSUE}/comments"

        def comment_item(cid, body, uid=ACTOR_ID, login=ACTOR_LOGIN,
                         issue_url=None):
            return {"id": cid, "body": body,
                    "user": {"id": uid, "login": login},
                    "issue_url": issue_url or (
                        f"https://api.github.com/repos/{TRK_REPO}/issues/"
                        f"{TRK_ISSUE}"),
                    "created_at": "2026-02-01T00:00:00Z",
                    "updated_at": "2026-02-01T00:00:00Z"}

        def set_gh_state(comments=(), mode="ok", user_id=ACTOR_ID):
            gh_state.write_text(json.dumps({
                "user": {"id": user_id, "login": ACTOR_LOGIN},
                "comments": list(comments), "next_id": 555100,
                "mode": mode}), encoding="utf-8")

        def read_gh_state():
            return json.loads(gh_state.read_text(encoding="utf-8"))

        def reset_writes_log():
            gh_writes_log.write_text("", encoding="utf-8")

        def writes_log_lines():
            if not gh_writes_log.exists():
                return []
            return [json.loads(line) for line in
                    gh_writes_log.read_text(encoding="utf-8").splitlines() if line]

        def comment_fixtures(comments, **kw):
            set_gh_fixtures(release_item(), commit_item(),
                           issue_item(comments=comments, **kw))

        def call_endpoint(call):
            for arg in reversed(call):
                if arg.startswith("-") or arg == "api":
                    continue
                if arg == "user" or arg.startswith("repos/") \
                        or arg.startswith("/repos/"):
                    return arg.lstrip("/")
            return None

        def call_method(call):
            return call[call.index("--method") + 1] if "--method" in call else None

        def comment_issue_number(doc):
            issue = doc.get("issue")
            if isinstance(issue, dict):
                return issue.get("number")
            for key in ("issue_number", "issue", "number"):
                if key in doc:
                    return doc[key]
            return None

        def private_leaks(text):
            for value in (str(ACTOR_ID), str(OTHER_ID), ACTOR_LOGIN, OTHER_LOGIN,
                          "987654321", "13579", "111002", "https://api.github.com",
                          CONTRIB_SECRET, CONTRIB_NOTE, str(base)):
                if value in text:
                    return value
            return None

        def cargs(passed=None, total=None):
            args = ["--repo", TRK_REPO, "--release", TRK_TAG, "--issue", "30"]
            if passed is not None:
                args += ["--gate-revision", TRK_SHA, "--passed", str(passed)]
                if total is not None:
                    args += ["--total", str(total)]
            return args

        def cpreview(*args, codes=(0,), extra=None):
            return track("--comment", *args, codes=codes, extra=extra)

        def capply(*args, codes=(0,), extra=None):
            return run([unio_bin, "track", "apply", "--comment", *args],
                       codes=codes, extra=track_env(extra))

        def receipt_lines(path):
            text = path.read_text(encoding="utf-8")
            return [json.loads(line) for line in text.splitlines() if line], text

        # ---- comment preview: add, no writes, exact read shape -------------
        set_gh_state([])
        comment_fixtures(0)
        reset_gh_log()
        reset_writes_log()
        cp = cpreview(*cargs(), "--json")
        doc = json.loads(cp.stdout)
        check("comment preview reports state preview with action add",
              doc["state"] == "preview" and doc["action"] == "add")
        check("comment preview success fields name repo and issue",
              doc["repo"] == TRK_REPO and comment_issue_number(doc) == TRK_ISSUE)
        plan_plain = doc["plan_sha256"]
        body_plain = doc["proposed_body"]
        check("comment plan digest is full lowercase sha256",
              re.fullmatch(r"[0-9a-f]{64}", plan_plain) is not None)
        check("proposed comment starts with the exact managed marker",
              body_plain.splitlines()[0] == CMARK)
        check("proposed comment is distinct from the legacy body marker",
              "<!-- unio:tracking" not in body_plain)
        check("proposed body carries release, commit, issue and unknown counts",
              TRK_TAG in body_plain and TRK_SHA in body_plain
              and "#30" in body_plain and "unknown" in body_plain.lower())
        calls = gh_log_lines()
        check("comment preview reads exactly the five comment-mode facts",
              len(calls) == 5
              and sorted(call_endpoint(c) for c in calls)
              == sorted([EP_RELEASE, EP_COMMIT, EP_ISSUE, "user", EP_COMMENTS_GET]))
        check("comment preview reads are explicit github.com GETs",
              all(call_method(c) == "GET" and "--hostname" in c
                  and c[c.index("--hostname") + 1] == "github.com" for c in calls))
        check("comment preview never writes and never applies implicitly",
              writes_log_lines() == [])
        check("comment preview leaks no ids, prose, paths or upstream output",
              private_leaks(cp.stdout + cp.stderr) is None)
        cp = cpreview(*cargs(), "--json")
        doc = json.loads(cp.stdout)
        check("comment preview is deterministic for identical inputs",
              doc["plan_sha256"] == plan_plain
              and doc["proposed_body"] == body_plain)
        cp = cpreview(*cargs(3, 5), "--json")
        doc = json.loads(cp.stdout)
        body_35 = doc["proposed_body"]
        plan_35 = doc["plan_sha256"]
        check("operator counts reach the proposed comment body",
              "3/5" in body_35 and doc["action"] == "add")
        check("operator counts change the plan digest",
              plan_35 != plan_plain and body_35 != body_plain)
        cp = cpreview(*cargs(5, 5), "--json")
        doc = json.loads(cp.stdout)
        body_55 = doc["proposed_body"]
        plan_55 = doc["plan_sha256"]
        check("different counts give a different body and digest",
              "5/5" in body_55 and body_55 != body_35 and plan_55 != plan_35)
        cp = cpreview(*cargs(3, 5))
        # Leading display indentation is ignored; the proposed lines must
        # appear exactly, one output line each.
        out_lines = [line.lstrip() for line in cp.stdout.splitlines()]
        check("human comment preview shows destination, action, comment and digest",
              all(line in out_lines for line in body_35.splitlines())
              and plan_35 in cp.stdout
              and TRK_REPO in cp.stdout and "add" in cp.stdout.lower())
        check("human comment preview leaks nothing private",
              private_leaks(cp.stdout + cp.stderr) is None)

        # ---- comment mode: options are validated before any gh call --------
        reset_gh_log()
        cp = cpreview("--repo", TRK_REPO, codes=(2,))
        check("comment preview without required options prints usage",
              "usage" in cp.stderr and gh_log_lines() == [])
        reset_gh_log()
        cp = cpreview(*cargs(), "--bogus", "x", codes=(2,))
        check("unknown comment option refused before gh",
              "unknown argument '--bogus'" in cp.stderr and gh_log_lines() == [])
        reset_gh_log()
        cp = cpreview(*cargs(3), codes=(2,))
        check("partial gate option set refused on comment preview",
              "must be supplied together" in cp.stderr and gh_log_lines() == [])
        cp = run([unio_bin, "track", "apply"], codes=(2,), extra=track_env())
        check("track apply without options prints usage", "usage" in cp.stderr)
        reset_gh_log()
        cp = capply(*cargs(), codes=(2,))
        check("apply without --confirm and --receipt refused before gh",
              "usage" in cp.stderr and gh_log_lines() == [])
        reset_gh_log()
        cp = capply(*cargs(), "--confirm", "b" * 64, codes=(2,))
        check("apply without --receipt refused before gh",
              "usage" in cp.stderr and gh_log_lines() == [])
        reset_gh_log()
        cp = capply(*cargs(), "--receipt", str(base / "comment-receipt-x.jsonl"),
                    codes=(2,))
        check("apply without --confirm refused before gh",
              "usage" in cp.stderr and gh_log_lines() == [])
        reset_gh_log()
        cp = capply("--repo", TRK_REPO, "--release", TRK_TAG, "--issue", "30",
                    "--passed", "3", codes=(2,))
        check("partial gate option set refused on apply",
              "must be supplied together" in cp.stderr and gh_log_lines() == [])
        for label, bad in (("short", "abcd"), ("uppercase", "A" * 64),
                           ("non-hex", "z" * 64)):
            reset_gh_log()
            cp = capply(*cargs(), "--confirm", bad,
                        "--receipt", str(base / "comment-receipt-x.jsonl"),
                        codes=(1,))
            check(f"malformed --confirm refused before gh: {label}",
                  gh_log_lines() == [])
        reset_gh_log()
        cp = cpreview("--repo", TRK_REPO, "--release", "v1 0", "--issue", "30",
                      codes=(1,))
        check("existing tag validation unchanged in comment mode",
              "safe git tag name" in cp.stderr and gh_log_lines() == [])

        # ---- comment mode: canonical remote facts are validated ------------
        reset_writes_log()
        comment_fixtures(0, repo="other/repo")
        cp = cpreview(*cargs(), codes=(1,))
        check("noncanonical issue repository_url refused without a write",
              writes_log_lines() == [] and "Traceback" not in cp.stderr)
        reset_writes_log()
        comment_fixtures(0, number=31)
        cp = cpreview(*cargs(), codes=(1,))
        check("issue response naming another number refused",
              writes_log_lines() == [])
        reset_writes_log()
        comment_fixtures(0, user_id="111002")
        cp = cpreview(*cargs(), codes=(1,))
        check("issue user id that is not a positive integer refused",
              writes_log_lines() == [])
        reset_writes_log()
        comment_fixtures(0, issue_id="987654321")
        cp = cpreview(*cargs(), codes=(1,))
        check("issue id that is not a positive integer refused",
              writes_log_lines() == [])
        reset_writes_log()
        set_gh_state([comment_item(555002, CONTRIB_NOTE, uid=OTHER_ID,
                                   login=OTHER_LOGIN)])
        comment_fixtures(5)
        cp = cpreview(*cargs(), codes=(1,))
        check("comment count mismatch refused", writes_log_lines() == [])
        reset_writes_log()
        set_gh_state([comment_item(600000 + i, f"note {i}\n", uid=OTHER_ID,
                                   login=OTHER_LOGIN) for i in range(100)])
        comment_fixtures(100)
        cp = cpreview(*cargs(), codes=(1,))
        check("at least 100 comments refused as possibly truncated",
              writes_log_lines() == [])

        # ---- comment mode: only Unio's own managed comment counts ---------
        reset_writes_log()
        set_gh_state([comment_item(555000, body_35), comment_item(555002, body_35)])
        comment_fixtures(2)
        cp = cpreview(*cargs(3, 5), codes=(1,))
        check("duplicate managed comments refused as ambiguous",
              writes_log_lines() == [] and "Traceback" not in cp.stderr)
        reset_writes_log()
        set_gh_state([comment_item(555000, body_35, uid=OTHER_ID,
                                   login=OTHER_LOGIN)])
        comment_fixtures(1)
        cp = cpreview(*cargs(3, 5), codes=(1,))
        check("managed comment belonging to another user refused",
              writes_log_lines() == [])
        for label, marker_body in (
                ("added prose on the marker line",
                 CMARK + " and some added prose\nsecond line\n"),
                ("truncated marker line", "<!-- unio:status-comment v1\nrest\n"),
                ("newer marker version",
                 "<!-- unio:status-comment v2 -->\nrest\n")):
            reset_writes_log()
            set_gh_state([comment_item(555000, marker_body)])
            comment_fixtures(1)
            cp = cpreview(*cargs(), codes=(1,))
            check(f"noncanonical managed comment refused: {label}",
                  writes_log_lines() == [] and "Traceback" not in cp.stderr)
        reset_writes_log()
        set_gh_state([comment_item(555000, body_35 + "\nhand-edited tail\n")])
        comment_fixtures(1)
        cp = cpreview(*cargs(3, 5), codes=(1,))
        check("own comment with edited prose is never edited (refused)",
              writes_log_lines() == [])
        reset_writes_log()
        comment_fixtures(0, state="closed")
        cp = cpreview(*cargs(), codes=(1,))
        check("closed issue refused in comment mode", writes_log_lines() == [])
        reset_writes_log()
        pr = issue_item(comments=0)
        pr["json"]["pull_request"] = {
            "url": f"https://github.com/{TRK_REPO}/pull/30"}
        set_gh_fixtures(release_item(), commit_item(), pr)
        cp = cpreview(*cargs(), codes=(1,))
        check("pull request refused in comment mode", writes_log_lines() == [])
        reset_writes_log()
        set_gh_state([])
        comment_fixtures(0, body=f"notes\n{trk_marker('3/5')}\n")
        cp = cpreview(*cargs(3, 5), "--json")
        doc = json.loads(cp.stdout)
        check("legacy issue-body marker is not a comment-mode marker",
              doc["action"] == "add" and writes_log_lines() == [])

        # ---- apply: create the managed comment, readback, then no-op ------
        set_gh_state([])
        comment_fixtures(0)
        cp = cpreview(*cargs(3, 5), "--json")
        doc = json.loads(cp.stdout)
        plan_add = doc["plan_sha256"]
        body_add = doc["proposed_body"]
        check("comment preview before the first apply proposes add",
              doc["action"] == "add" and doc["state"] == "preview")
        receipt = base / "comment-receipt-create.jsonl"
        reset_gh_log()
        reset_writes_log()
        cp = capply(*cargs(3, 5), "--confirm", plan_add, "--receipt", str(receipt),
                    "--json")
        doc = json.loads(cp.stdout)
        check("apply reports the created comment",
              doc["state"] == "applied" and doc["action"] == "add"
              and doc["repo"] == TRK_REPO
              and comment_issue_number(doc) == TRK_ISSUE
              and doc["plan_sha256"] == plan_add)
        gets = {call_endpoint(c) for c in gh_log_lines()
                if call_method(c) == "GET"}
        check("apply re-reads exactly the five comment-mode facts",
              gets == {EP_RELEASE, EP_COMMIT, EP_ISSUE, "user", EP_COMMENTS_GET})
        writes = writes_log_lines()
        check("apply performs exactly one POST to the issue comments",
              len(writes) == 1 and writes[0]["method"] == "POST"
              and call_endpoint(writes[0]["argv"]) == EP_COMMENTS_POST)
        wargv = writes[0]["argv"]
        check("the POST is an explicit github.com write streaming stdin",
              "--hostname" in wargv
              and wargv[wargv.index("--hostname") + 1] == "github.com"
              and "--input" in wargv and wargv[wargv.index("--input") + 1] == "-")
        payload = json.loads(writes[0]["stdin"])
        check("the POST payload carries only the generated comment body",
              set(payload) == {"body"} and payload["body"] == body_add)
        # The apply output deliberately omits the raw comment id; the synced
        # private applied receipt is the authoritative place for it.
        lines, receipt_text = receipt_lines(receipt)
        applied = [rec for rec in lines if rec.get("state") == "applied"]
        check("the applied receipt carries the one verified comment id",
              len(applied) == 1
              and isinstance(applied[0].get("comment_id"), int)
              and applied[0]["comment_id"] > 0)
        verified_id = applied[0]["comment_id"]
        store = read_gh_state()
        created = [c for c in store["comments"] if c["id"] == verified_id]
        check("the receipt id identifies the only comment the POST created",
              len(created) == 1 and len(store["comments"]) == 1
              and created[0]["body"] == body_add
              and created[0]["user"]["id"] == ACTOR_ID)
        check("the stub reply comment carries the canonical repos/ issue url",
              created[0]["issue_url"]
              == f"https://api.github.com/repos/{TRK_REPO}/issues/{TRK_ISSUE}")
        check("stdout, stderr and the json result omit the comment id",
              "comment_id" not in doc and "comment_id" not in cp.stdout
              and "comment_id" not in cp.stderr
              and str(verified_id) not in cp.stdout + cp.stderr)
        all_logged = (gh_log.read_text(encoding="utf-8")
                      + gh_writes_log.read_text(encoding="utf-8"))
        check("confirmation digest and receipt path are never sent remotely",
              plan_add not in all_logged and str(receipt) not in all_logged)
        check("apply output leaks no ids, prose, paths or upstream output",
              private_leaks(cp.stdout + cp.stderr) is None)
        st = os.stat(receipt)
        lines, receipt_text = receipt_lines(receipt)
        check("receipt is a new private regular JSONL file",
              receipt.is_file() and st.st_mode & 0o777 == 0o600)
        check("receipt records pending then applied",
              len(lines) >= 2 and lines[0].get("state") == "pending"
              and lines[-1].get("state") == "applied")
        check("receipt leaks no ids, prose, paths or upstream output",
              private_leaks(receipt_text) is None)
        comment_fixtures(1)
        cp = cpreview(*cargs(3, 5), "--json")
        doc = json.loads(cp.stdout)
        check("new preview after create sees the current managed comment",
              doc["action"] == "none" and doc["state"] == "preview"
              and doc.get("proposed_body") in (None, body_add))
        receipt2 = base / "comment-receipt-unchanged.jsonl"
        reset_writes_log()
        cp = capply(*cargs(3, 5), "--confirm", doc["plan_sha256"],
                    "--receipt", str(receipt2), "--json")
        doc2 = json.loads(cp.stdout)
        check("apply of a current comment is unchanged with no remote write",
              doc2["state"] == "unchanged" and doc2["action"] == "none"
              and writes_log_lines() == [])
        lines, _ = receipt_lines(receipt2)
        check("unchanged receipt ends in the unchanged state",
              lines and lines[-1].get("state") == "unchanged")

        # ---- apply: replace only the own stale comment, preserve the rest --
        set_gh_state([comment_item(555000, body_35),
                     comment_item(555001, CONTRIB_NOTE, uid=OTHER_ID,
                                  login=OTHER_LOGIN)])
        comment_fixtures(2)
        cp = cpreview(*cargs(5, 5), "--json")
        doc = json.loads(cp.stdout)
        check("stale own comment proposes a replace",
              doc["action"] == "replace" and doc["state"] == "preview")
        plan_rep = doc["plan_sha256"]
        receipt3 = base / "comment-receipt-replace.jsonl"
        reset_gh_log()
        reset_writes_log()
        cp = capply(*cargs(5, 5), "--confirm", plan_rep, "--receipt", str(receipt3),
                    "--json")
        doc = json.loads(cp.stdout)
        check("apply replaces the stale comment",
              doc["state"] == "applied" and doc["action"] == "replace")
        writes = writes_log_lines()
        check("apply performs exactly one PATCH of the managed comment",
              len(writes) == 1 and writes[0]["method"] == "PATCH"
              and call_endpoint(writes[0]["argv"])
              == f"repos/{TRK_REPO}/issues/comments/555000")
        payload = json.loads(writes[0]["stdin"])
        check("the PATCH payload carries only the new generated comment",
              set(payload) == {"body"} and payload["body"] == body_55)
        state = read_gh_state()
        by_id = {c["id"]: c for c in state["comments"]}
        check("the managed comment now carries the new body",
              by_id[555000]["body"] == body_55)
        check("unrelated comments and prose are never edited",
              by_id[555001]["body"] == CONTRIB_NOTE
              and len(state["comments"]) == 2)
        lines, receipt_text = receipt_lines(receipt3)
        check("replace receipt records pending then applied",
              len(lines) >= 2 and lines[0].get("state") == "pending"
              and lines[-1].get("state") == "applied"
              and private_leaks(receipt_text) is None)
        check("replace output leaks no ids, prose, paths or upstream output",
              private_leaks(cp.stdout + cp.stderr) is None)
        cp = cpreview(*cargs(5, 5), "--json")
        check("new preview after replace is current",
              json.loads(cp.stdout)["action"] == "none")

        # ---- apply: stale plans are refused before any mutation ------------
        set_gh_state([])
        comment_fixtures(0)
        cp = cpreview(*cargs(3, 5), "--json")
        plan_stale = json.loads(cp.stdout)["plan_sha256"]
        reset_writes_log()
        cp = capply(*cargs(3, 5), "--confirm", "a" * 64,
                    "--receipt", str(base / "comment-receipt-wrong.jsonl"),
                    codes=(1,))
        check("well-formed but wrong confirmation refused without a write",
              writes_log_lines() == [])
        reset_writes_log()
        comment_fixtures(0, body="edited prose while applying\n",
                         updated="2026-02-09T08:00:00Z")
        cp = capply(*cargs(3, 5), "--confirm", plan_stale,
                    "--receipt", str(base / "comment-receipt-drift.jsonl"),
                    codes=(1,))
        check("issue drift between preview and apply refused before mutation",
              writes_log_lines() == [])
        reset_writes_log()
        set_gh_state([], user_id=444002)
        comment_fixtures(0)
        cp = capply(*cargs(3, 5), "--confirm", plan_stale,
                    "--receipt", str(base / "comment-receipt-actor.jsonl"),
                    codes=(1,))
        check("actor change between preview and apply refused before mutation",
              writes_log_lines() == [])
        reset_writes_log()
        set_gh_state([comment_item(555000, body_35)])
        comment_fixtures(1)
        cp = cpreview(*cargs(5, 5), "--json")
        plan_comment = json.loads(cp.stdout)["plan_sha256"]
        state = read_gh_state()
        state["comments"][0]["body"] = body_55
        gh_state.write_text(json.dumps(state), encoding="utf-8")
        cp = capply(*cargs(5, 5), "--confirm", plan_comment,
                    "--receipt", str(base / "comment-receipt-comment.jsonl"),
                    codes=(1,))
        check("previous comment changed between preview and apply refused",
              writes_log_lines() == [])
        reset_writes_log()
        set_gh_state([])
        comment_fixtures(0)
        cp = capply(*cargs(5, 5), "--confirm", plan_stale,
                    "--receipt", str(base / "comment-receipt-counts.jsonl"),
                    codes=(1,))
        check("counts differing from the confirmed plan refused",
              writes_log_lines() == [])

        # ---- apply: uncertain writes end Unknown, never replayed -----------
        for label, mode in (("gh transport failure", "fail"),
                            ("unparseable post reply", "ambiguous"),
                            ("post reply with a different body", "wrong_body"),
                            ("post reply from another author", "wrong_author")):
            set_gh_state([], mode=mode)
            comment_fixtures(0)
            cp = cpreview(*cargs(3, 5), "--json")
            plan_u = json.loads(cp.stdout)["plan_sha256"]
            receipt_u = base / f"comment-receipt-unknown-{mode}.jsonl"
            reset_writes_log()
            cp = capply(*cargs(3, 5), "--confirm", plan_u,
                        "--receipt", str(receipt_u), codes=(1, 2))
            check(f"uncertain comment write reported as unknown: {label}",
                  ("unknown" in (cp.stdout + cp.stderr).lower()
                   or "uncertain" in (cp.stdout + cp.stderr).lower())
                  and "Traceback" not in cp.stderr)
            check(f"uncertain comment write never replays: {label}",
                  len(writes_log_lines()) == 1)
            lines, receipt_text = receipt_lines(receipt_u)
            check(f"uncertain receipt records pending then unknown: {label}",
                  lines and lines[0].get("state") == "pending"
                  and lines[-1].get("state") == "unknown"
                  and all("comment_id" not in rec for rec in lines)
                  and private_leaks(receipt_text) is None)

        # ---- apply: a receipt file is created new, never reused ------------
        set_gh_state([])
        comment_fixtures(0)
        cp = cpreview(*cargs(3, 5), "--json")
        plan_reuse = json.loads(cp.stdout)["plan_sha256"]
        reused = base / "comment-receipt-reused.jsonl"
        reused.write_text("sentinel never overwritten\n", encoding="utf-8")
        reset_writes_log()
        cp = capply(*cargs(3, 5), "--confirm", plan_reuse, "--receipt", str(reused),
                    codes=(1,))
        check("an existing receipt file is refused, never reused",
              reused.read_text(encoding="utf-8") == "sentinel never overwritten\n"
              and writes_log_lines() == [])

        # ---- the plain tracking preview is unchanged by the feature --------
        set_gh_state([])
        comment_fixtures(0)
        reset_gh_log()
        cp = track("--repo", TRK_REPO, "--release", TRK_TAG, "--issue", "30",
                   "--json")
        calls = gh_log_lines()
        check("preview without --comment still reads only the three legacy facts",
              len(calls) == 3
              and sorted(call_endpoint(c) for c in calls)
              == sorted([EP_RELEASE, EP_COMMIT, EP_ISSUE]))

        # ---- comment-mode guards for the separately corrected runtime ------
        # Short black-box regression checks for the update guards that the
        # runtime correction (TRACK-COMMENT follow-up) adds on top of the
        # implementation. Every refusal guard must hold without a single
        # remote write: none of these cases may mutate.

        # Help: the track usage and the help listing must each carry exactly
        # one preview --comment entry and one apply --comment entry.
        cp = run([unio_bin, "track"], codes=(2,))
        check("track usage shows a single preview --comment entry",
              cp.stderr.count("track preview --comment") == 1)
        check("track usage shows a single apply --comment entry",
              cp.stderr.count("track apply --comment") == 1)
        cp = run([unio_bin, "help"], codes=(0,))
        check("help lists a single track preview --comment entry",
              cp.stdout.count("track preview --comment") == 1)
        check("help lists a single track apply --comment entry",
              cp.stdout.count("track apply --comment") == 1)

        # A managed comment that lives on a foreign issue (its issue_url
        # names another issue) is not this issue's managed comment.
        reset_writes_log()
        set_gh_state([comment_item(
            555000, body_35,
            issue_url=f"https://api.github.com/repos/{TRK_REPO}/issues/31")])
        comment_fixtures(1)
        cp = cpreview(*cargs(3, 5), codes=(1,))
        check("managed comment with a foreign issue_url refused without a write",
              writes_log_lines() == [] and "Traceback" not in cp.stderr)

        # Repeated comment ids on one page cannot identify one comment.
        reset_writes_log()
        set_gh_state([comment_item(555000, CONTRIB_NOTE, uid=OTHER_ID,
                                  login=OTHER_LOGIN),
                      comment_item(555000, "another note\n", uid=OTHER_ID,
                                   login=OTHER_LOGIN)])
        comment_fixtures(2)
        cp = cpreview(*cargs(), codes=(1,))
        check("repeated comment ids refused without a write",
              writes_log_lines() == [] and "Traceback" not in cp.stderr)

        # A canonical managed body that names another issue or repository
        # is not a managed comment of this issue.
        reset_writes_log()
        foreign_body = "\n".join([
            CMARK,
            "Unio status comment for issue #31 in other/repo.",
            f"Tracked release: {TRK_TAG} (revision {TRK_SHA}).",
            "Unio gate checks: 3/5 passed (operator-reported)."])
        set_gh_state([comment_item(555000, foreign_body)])
        comment_fixtures(1)
        cp = cpreview(*cargs(3, 5), codes=(1,))
        check("canonical body naming another issue or repository refused",
              writes_log_lines() == [] and "Traceback" not in cp.stderr)

        # A comment-only updated_at change on Unio's own managed comment
        # (the issue's own updated_at and body unchanged) must still stale
        # a previously confirmed plan; the contract binds the managed
        # comment's id, body and updated_at, not other contributors'
        # comments.
        set_gh_state([comment_item(555001, body_plain)])
        comment_fixtures(1)
        cp = cpreview(*cargs(3, 5), "--json")
        doc = json.loads(cp.stdout)
        plan_comment_ts = doc["plan_sha256"]
        check("managed comment from an uncounted status previews as replace",
              doc["action"] == "replace" and doc["state"] == "preview")
        state = read_gh_state()
        state["comments"][0]["updated_at"] = "2026-02-01T12:00:00Z"
        gh_state.write_text(json.dumps(state), encoding="utf-8")
        reset_writes_log()
        cp = capply(*cargs(3, 5), "--confirm", plan_comment_ts,
                    "--receipt", str(base / "comment-receipt-comment-ts.jsonl"),
                    codes=(1,))
        check("managed comment updated_at change stales the confirmed plan",
              writes_log_lines() == []
              and "confirmation digest" in cp.stderr)
        state = read_gh_state()
        check("stale refusal mutates nothing and is no silent no-op",
              len(state["comments"]) == 1
              and state["comments"][0]["id"] == 555001
              and state["comments"][0]["body"] == body_plain
              and state["comments"][0]["updated_at"]
              == "2026-02-01T12:00:00Z")

        # A replaced release (same tag and tag commit, different release id)
        # must stale a previously confirmed plan.
        set_gh_state([])
        comment_fixtures(0)
        cp = cpreview(*cargs(3, 5), "--json")
        plan_release = json.loads(cp.stdout)["plan_sha256"]
        set_gh_fixtures(release_item(release_id=24680), commit_item(),
                        issue_item(comments=0))
        reset_writes_log()
        cp = capply(*cargs(3, 5), "--confirm", plan_release,
                    "--receipt", str(base / "comment-receipt-release.jsonl"),
                    codes=(1,))
        check("replaced release with a new release id stales the confirmed plan",
              writes_log_lines() == [])

        # An ambiguous write outcome reports the unknown status, demands a
        # manual follow-up and attempts exactly one write.
        set_gh_state([], mode="ambiguous")
        comment_fixtures(0)
        cp = cpreview(*cargs(3, 5), "--json")
        plan_amb = json.loads(cp.stdout)["plan_sha256"]
        receipt_amb = base / "comment-receipt-guard-ambiguous.jsonl"
        reset_writes_log()
        cp = capply(*cargs(3, 5), "--confirm", plan_amb,
                    "--receipt", str(receipt_amb), codes=(1, 2))
        out = cp.stdout + cp.stderr
        check("ambiguous write outcome reports unknown and a manual follow-up",
              ("unknown" in out.lower() or "uncertain" in out.lower())
              and "manual" in out.lower()
              and "Traceback" not in cp.stderr)
        check("ambiguous write outcome attempts exactly one write",
              len(writes_log_lines()) == 1)
        lines, receipt_text = receipt_lines(receipt_amb)
        check("ambiguous receipt ends unknown without leaking",
              lines and lines[-1].get("state") == "unknown"
              and private_leaks(receipt_text) is None)

    print(f"publication + tracking preview: {passed} checks passed")


if __name__ == "__main__":
    main()
