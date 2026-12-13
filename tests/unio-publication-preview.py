#!/usr/bin/env python3
# Unio — Copyright (C) 2026 damt.xyz and contributors
# SPDX-License-Identifier: AGPL-3.0-only; see LICENSE and NOTICE.
"""Offline tests for the allowlisted publication preview (issue #16).

Uses only private synthetic bare remotes, injected local remote-tracking
facts and ordinary offline mock files. Never pushes, fetches or contacts a
provider; the preview itself is proven offline through a git command
wrapper and an in-process recorder.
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

    print(f"publication preview: {passed} checks passed")


if __name__ == "__main__":
    main()
