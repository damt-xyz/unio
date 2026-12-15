#!/usr/bin/env python3
# Unio — Copyright (C) 2026 damt.xyz and contributors
# SPDX-License-Identifier: AGPL-3.0-only; see LICENSE and NOTICE.
"""Offline tests for `unio track mode` and its destination enforcement
(issue #30, TRACK-MODE).

Installs the standalone unio into private temp directories and exercises the
real `unio track mode`, `unio track preview` and `unio track apply` commands
inside isolated synthetic projects (a coord/ and wt/ directory pair). Every
GitHub CLI call goes to a stub gh on PATH that answers read-only GET requests
from fixture JSON and logs its full argv; no network, no real gh, no real
profiles. Refusals are proven to happen before any gh request by checking
the stub's call log stays empty.
"""
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

SOURCE = Path(__file__).resolve().parent.parent
passed = 0

REPO = "owner/repo"
OTHER = "other/r"
TAG = "v1.0"
SHA = "f" * 40
ISSUE = "30"
EP_RELEASE = f"repos/{REPO}/releases/tags/{TAG}"
EP_COMMIT = f"repos/{REPO}/commits/refs/tags/{TAG}"
EP_ISSUE = f"repos/{REPO}/issues/{ISSUE}"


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


GH_STUB = """#!/usr/bin/env python3
import json, os, sys
argv = sys.argv[1:]
log = os.environ.get('UNIO_GH_STUB_LOG')
if log:
    with open(log, 'a', encoding='utf-8') as fh:
        fh.write(json.dumps(argv) + '\\n')
if argv[:1] != ['api'] or '--method' not in argv:
    sys.stderr.write('stub gh: only explicit api calls are supported\\n')
    sys.exit(3)
method = argv[argv.index('--method') + 1]
if method != 'GET':
    sys.stderr.write('stub gh: this stub answers GET only\\n')
    sys.exit(3)
endpoint = None
for arg in argv[1:]:
    if arg.startswith('repos/'):
        endpoint = arg
with open(os.environ['UNIO_GH_STUB_FIXTURES'], encoding='utf-8') as fh:
    fixtures = json.load(fh)
if endpoint not in fixtures:
    sys.stderr.write('stub gh: unexpected endpoint\\n')
    sys.exit(4)
item = fixtures[endpoint]
if 'raw' in item:
    sys.stdout.write(item['raw'])
else:
    sys.stdout.write(json.dumps(item['json']))
"""


def main():
    global passed
    with tempfile.TemporaryDirectory(prefix=".unio-track-mode-",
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
            GIT_CONFIG_GLOBAL="/dev/null",
            GIT_CONFIG_NOSYSTEM="1",
        )
        env.pop("BASH_ENV", None)
        subprocess.run(["bash", str(SOURCE / "unio-install.sh")],
                       env=env, check=True, capture_output=True)
        unio = str(base / "bin" / "unio")

        # Isolated synthetic project: just the coord/ and wt/ find_root pair.
        proj = base / "project"
        (proj / "coord").mkdir(parents=True)
        (proj / "wt").mkdir()

        # Offline stub gh on PATH; it only answers fixture GETs and logs argv.
        stub_dir = base / "gh stub"
        stub_dir.mkdir()
        (stub_dir / "gh").write_text(GH_STUB, encoding="utf-8")
        os.chmod(stub_dir / "gh", 0o755)
        gh_log = base / "gh-calls.log"
        gh_fixtures = base / "gh-fixtures.json"

        def track_env(extra=None):
            merged = {"PATH": str(stub_dir) + os.pathsep + env["PATH"],
                      "UNIO_GH_STUB_FIXTURES": str(gh_fixtures),
                      "UNIO_GH_STUB_LOG": str(gh_log)}
            merged.update(extra or {})
            return merged

        def run(args, cwd=proj, codes=(0,), extra=None):
            cp = subprocess.run(
                [unio, *args], cwd=str(cwd), env=dict(env, **track_env(extra)),
                text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                timeout=120)
            if cp.returncode not in codes:
                raise AssertionError(
                    f"Command {args} failed with exit {cp.returncode}\n"
                    f"stdout:\n{cp.stdout}\nstderr:\n{cp.stderr}")
            return cp

        def mode(*args, **kw):
            return run(["track", "mode", *args], **kw)

        def preview(*args, **kw):
            return run(["track", "preview", *args], **kw)

        def config_path():
            return proj / "coord" / "tracking.json"

        def config_bytes():
            return config_path().read_bytes() if config_path().exists() else None

        def set_fixtures():
            gh_fixtures.write_text(json.dumps({
                EP_RELEASE: {"json": {"tag_name": TAG, "draft": False,
                                      "published_at": "2026-01-01T00:00:00Z",
                                      "id": 13579}},
                EP_COMMIT: {"raw": SHA + "\n"},
                EP_ISSUE: {"json": {"number": 30, "state": "open",
                                    "id": 987654321,
                                    "user": {"login": "octo", "id": 111002},
                                    "repository_url":
                                        f"https://api.github.com/repos/{REPO}",
                                    "url": f"https://api.github.com/repos/{REPO}/issues/30",
                                    "updated_at": "2026-02-02T03:04:05Z",
                                    "comments": 0,
                                    "html_url":
                                        f"https://github.com/{REPO}/issues/30"}},
                "user": {"json": {"id": 111002, "login": "octo"}},
            }), encoding="utf-8")

        def reset_gh_log():
            gh_log.write_text("", encoding="utf-8")

        def gh_calls():
            return [json.loads(line) for line in
                    gh_log.read_text(encoding="utf-8").splitlines() if line]

        # ---- usage and strict option parsing -------------------------------
        cp = run(["track"], codes=(2,))
        check("bare track prints usage including mode",
              "unio track mode [off|lightweight|standard|full]" in cp.stderr)
        cp = run(["track", "status"], codes=(2,))
        check("unknown track subcommand refused",
              "unknown track subcommand 'status'" in cp.stderr)
        cp = mode("bogus", codes=(2,))
        check("unknown mode positional refused",
              "unknown argument 'bogus'" in cp.stderr
              and config_bytes() is None)
        cp = mode("--repo", codes=(2,))
        check("missing --repo value refused",
              "missing value for '--repo'" in cp.stderr)
        cp = mode("lightweight", "--json", "--json", codes=(2,))
        check("duplicate --json refused", "duplicate option '--json'" in cp.stderr)
        cp = mode("lightweight", "--repo", REPO, "--repo", REPO, codes=(2,))
        check("duplicate --repo refused", "duplicate option '--repo'" in cp.stderr)
        cp = mode("off", "lightweight", codes=(2,))
        check("two mode positionals refused", "the mode was given twice" in cp.stderr)
        cp = mode("--comment", codes=(2,))
        check("preview option refused on mode",
              "unknown argument '--comment'" in cp.stderr)

        # ---- show only: unconfigured default, no write ---------------------
        cp = mode()
        check("unconfigured show reports off and unconfigured",
              "tracking mode      : off (unconfigured" in cp.stdout
              and "destination        : none" in cp.stdout)
        check("unconfigured distinguishes release preview/apply from work",
              "project work" in cp.stdout and "unavailable" in cp.stdout
              and "release" in cp.stdout and "one-shot" in cp.stdout)
        check("unconfigured show writes no config file",
              config_bytes() is None)
        cp = mode("--json")
        doc = json.loads(cp.stdout)
        check("unconfigured mode JSON schema is stable",
              isinstance(doc, dict)
              and set(doc) == {"schema_version", "mode", "repo", "configured",
                               "checklist", "limitations"}
              and doc["schema_version"] == 1 and doc["mode"] == "off"
              and doc["repo"] is None and doc["configured"] is False
              and doc["checklist"] and doc["limitations"])
        check("unconfigured show still writes no config file",
              config_bytes() is None)

        # ---- mode outside a project ----------------------------------------
        # The project-owned tmp sits inside this repository's enclosing Unio
        # project, so a plain directory still resolves a root. An unrelated
        # Git repository is the constructible find_root failure here.
        outside = base / "outside"
        outside.mkdir()
        subprocess.run(["git", "init", "-q", str(outside)],
                       env=dict(env, GIT_CONFIG_GLOBAL="/dev/null"), check=True)
        cp = mode(cwd=outside, codes=(2,))
        check("mode outside a project refused",
              "not inside a Unio project" in cp.stderr)

        # ---- first non-off set requires an explicit destination ------------
        cp = mode("lightweight", codes=(2,))
        check("first non-off set without --repo refused",
              "requires an explicit --repo" in cp.stderr
              and config_bytes() is None)
        cp = mode("standard", codes=(2,))
        check("standard without destination refused",
              "requires an explicit --repo" in cp.stderr
              and config_bytes() is None)

        # ---- invalid destinations are refused, never written ---------------
        for label, bad in (("no slash", "ownerrepo"),
                           ("extra slash", "a/b/c"),
                           ("bad character", "own er/repo"),
                           ("dot-git suffix", "owner/repo.git"),
                           ("empty owner", "/repo")):
            cp = mode("lightweight", "--repo", bad, codes=(1,))
            check(f"invalid destination refused: {label}",
                  ("OWNER/REPO" in cp.stderr or "invalid" in cp.stderr)
                  and config_bytes() is None)

        # ---- set lightweight: strict persisted schema -----------------------
        cp = mode("lightweight", "--repo", REPO, "--json")
        doc = json.loads(cp.stdout)
        check("set lightweight shows configured destination",
              doc["mode"] == "lightweight" and doc["repo"] == REPO
              and doc["configured"] is True)
        check("persisted config is the exact strict schema",
              config_bytes() ==
              b'{"mode": "lightweight", "repo": "owner/repo", "schema_version": 1}\n')
        check("no temp files left behind by the atomic replace",
              not list((proj / "coord").glob(".tracking.json.*")))
        check("mode checklist names the work actions and their confirmation",
              any("track work preview" in item for item in doc["checklist"])
              and any("track work apply" in item
                      and "--confirm" in item and "--receipt" in item
                      for item in doc["checklist"]))

        # ---- changing the non-off level reuses the destination -------------
        cp = mode("standard")
        check("level change without --repo reuses the destination",
              f"destination        : {REPO}" in cp.stdout
              and json.loads(config_path().read_text())["mode"] == "standard")
        cp = mode("full", "--repo", REPO)
        check("level change with the same destination accepted",
              json.loads(config_path().read_text())["mode"] == "full")
        cp = mode("lightweight", "--repo", OTHER, codes=(1,))
        check("level change to a different destination refused",
              "already configured as owner/repo" in cp.stderr
              and json.loads(config_path().read_text())["mode"] == "full")

        # ---- standard and full name their available work actions ------
        cp = mode("full", "--json")
        doc = json.loads(cp.stdout)
        check("full names all its work actions",
              any("board" in item for item in doc["checklist"])
              and all(word in cp.stdout
                      for word in ("blocker", "review", "handoff",
                                   "decision")))
        check("full example is the board work action",
              sum("example:" in item for item in doc["checklist"]) == 1
              and any(item.startswith("example:") and "board" in item
                      for item in doc["checklist"]))
        check("no level claims the work actions are manual-only",
              not any("not automated" in item or "manual -" in item
                      or "by hand" in item
                      for item in doc["checklist"] + doc["limitations"]))
        check("operations outside the work actions stay manual",
              any("stay manual" in item for item in doc["limitations"]))
        cp = mode("standard", "--json")
        doc = json.loads(cp.stdout)
        check("standard names its added work actions",
              any(all(word in item for word in ("issue", "draft", "label",
                                               "milestone"))
                  for item in doc["checklist"]))
        check("standard example is the issue work action",
              sum("example:" in item for item in doc["checklist"]) == 1
              and any(item.startswith("example:") and "issue --key" in item
                      for item in doc["checklist"]))
        cp = mode("lightweight")
        check("lightweight offers the status work action only",
              "status" in cp.stdout
              and "track work preview status" in cp.stdout
              and "milestone work actions need" in cp.stdout
              and "decision comments need full" in cp.stdout)

        # ---- explicit off clears the destination ---------------------------
        cp = mode("off", "--repo", OTHER, codes=(2,))
        check("off with --repo refused",
              "off clears the destination" in cp.stderr
              and json.loads(config_path().read_text())["mode"] == "lightweight")
        cp = mode("off")
        check("explicit off clears the destination",
              config_bytes() ==
              b'{"mode": "off", "repo": null, "schema_version": 1}\n')
        cp = mode("--json")
        doc = json.loads(cp.stdout)
        check("configured off reports configured true and repo null",
              doc["mode"] == "off" and doc["repo"] is None
              and doc["configured"] is True)

        # ---- enforcement on the existing remote commands -------------------
        set_fixtures()

        # configured off blocks preview and apply before any gh request
        reset_gh_log()
        cp = preview("--repo", REPO, "--release", TAG, "--issue", ISSUE,
                     codes=(1,))
        check("configured off blocks preview",
              "configured off" in cp.stderr and "blocked" in cp.stderr)
        check("off blocks preview before any gh call", gh_calls() == [])
        cp = run(["track", "apply", "--comment", "--repo", REPO,
                  "--release", TAG, "--issue", ISSUE,
                  "--confirm", "0" * 64, "--receipt", str(base / "r.json")],
                 codes=(1,))
        check("configured off blocks apply", "configured off" in cp.stderr)
        check("off blocks apply before any gh call", gh_calls() == [])

        # non-off permits only its exact destination
        mode("lightweight", "--repo", REPO)
        reset_gh_log()
        cp = preview("--repo", OTHER, "--release", TAG, "--issue", ISSUE,
                    codes=(1,))
        check("mismatched destination refused before any gh call",
              "configured as owner/repo" in cp.stderr and gh_calls() == [])
        cp = run(["track", "apply", "--comment", "--repo", OTHER,
                  "--release", TAG, "--issue", ISSUE,
                  "--confirm", "0" * 64, "--receipt", str(base / "r.json")],
                 codes=(1,))
        check("mismatched destination refused for apply before any gh call",
              "configured as owner/repo" in cp.stderr and gh_calls() == [])

        # the exact destination still works: the stub gh is reached
        reset_gh_log()
        cp = preview("--repo", REPO, "--release", TAG, "--issue", ISSUE,
                     "--json")
        doc = json.loads(cp.stdout)
        check("configured destination preview still works",
              doc["kind"] == "tracking-preview" and len(gh_calls()) == 3)

        # a subdirectory of the project resolves the same root
        sub = proj / "coord" / "deeper"
        sub.mkdir()
        reset_gh_log()
        cp = preview("--repo", OTHER, "--release", TAG, "--issue", ISSUE,
                    codes=(1,), cwd=sub)
        check("enforcement holds from a project subdirectory",
              "configured as owner/repo" in cp.stderr and gh_calls() == [])

        # unconfigured keeps the original one-shot behavior, any destination
        config_path().unlink()
        reset_gh_log()
        cp = preview("--repo", OTHER, "--release", TAG, "--issue", ISSUE,
                    codes=(1,))
        check("unconfigured preview proceeds to gh for any destination",
              gh_calls() and any(OTHER in " ".join(map(str, call))
                                 for call in gh_calls()))

        # ---- malformed configuration: never a silent unconfigured fallback -
        def write_config(text):
            config_path().write_text(text, encoding="utf-8")

        mode("lightweight", "--repo", REPO)
        good = config_bytes()
        variants = (
            ("invalid json", "{not json"),
            ("non-object json", "[1, 2]"),
            ("duplicate keys",
             '{"mode": "off", "mode": "off", "repo": null, "schema_version": 1}'),
            ("extra key",
             '{"mode": "off", "repo": null, "schema_version": 1, "x": 1}'),
            ("missing key", '{"mode": "off", "repo": null}'),
            ("wrong schema version",
             '{"mode": "off", "repo": null, "schema_version": 2}'),
            ("string schema version",
             '{"mode": "off", "repo": null, "schema_version": "1"}'),
            ("boolean schema version",
             '{"mode": "off", "repo": null, "schema_version": true}'),
            ("unknown mode",
             '{"mode": "turbo", "repo": "owner/repo", "schema_version": 1}'),
            ("null mode", '{"mode": null, "repo": null, "schema_version": 1}'),
            ("invalid stored repo",
             '{"mode": "lightweight", "repo": "ownerrepo", "schema_version": 1}'),
            ("non-off without destination",
             '{"mode": "standard", "repo": null, "schema_version": 1}'),
            ("off with leftover destination",
             '{"mode": "off", "repo": "owner/repo", "schema_version": 1}'),
            ("oversized", '{"mode": "' + "x" * 5000 +
             '", "repo": null, "schema_version": 1}'),
        )
        for label, text in variants:
            write_config(text)
            reset_gh_log()
            cp = mode(codes=(1,))
            check(f"malformed config refused on show: {label}",
                  "tracking configuration" in cp.stderr)
            cp = mode("off", codes=(1,))
            check(f"malformed config refused on set: {label}",
                  "tracking configuration" in cp.stderr
                  and config_path().read_text(encoding="utf-8") == text)
            cp = preview("--repo", REPO, "--release", TAG, "--issue", ISSUE,
                         codes=(1,))
            check(f"malformed config blocks preview: {label}",
                  "tracking configuration" in cp.stderr and gh_calls() == [])

        # non-UTF-8 bytes
        config_path().write_bytes(b'{"mode": "off", "repo": null, '
                                  b'"schema_version": 1, "b\xffad": 1}')
        cp = mode(codes=(1,))
        check("non-UTF-8 config refused", "tracking configuration" in cp.stderr)

        # not an ordinary file, and symlink refusal without replacement
        config_path().unlink()
        (proj / "coord" / "tracking.json").mkdir()
        cp = mode(codes=(1,))
        check("config directory refused",
              "not an ordinary file" in cp.stderr)
        cp = mode("off", codes=(1,))
        check("config directory refused on set",
              "not an ordinary file" in cp.stderr
              and (proj / "coord" / "tracking.json").is_dir())
        (proj / "coord" / "tracking.json").rmdir()
        if os.geteuid() != 0:
            # A read-only coordination directory is a storage error on the
            # write path; the refusal must leave no partial state.
            (proj / "coord").chmod(0o500)
            cp = mode("lightweight", "--repo", REPO, codes=(1,))
            check("unwritable coord refused on set",
                  "could not be written" in cp.stderr
                  and not list((proj / "coord").glob(".tracking.json.*")))
            (proj / "coord").chmod(0o755)
        target = base / "elsewhere.json"
        target.write_text('{"mode": "off", "repo": null, "schema_version": 1}',
                          encoding="utf-8")
        (proj / "coord" / "tracking.json").symlink_to(target)
        cp = mode(codes=(1,))
        check("config symlink refused on show", "symlink" in cp.stderr)
        cp = mode("lightweight", "--repo", REPO, codes=(1,))
        check("config symlink refused on set, never replaced",
              "symlink" in cp.stderr
              and (proj / "coord" / "tracking.json").is_symlink())
        reset_gh_log()
        cp = preview("--repo", REPO, "--release", TAG, "--issue", ISSUE,
                     codes=(1,))
        check("config symlink blocks preview", "symlink" in cp.stderr
              and gh_calls() == [])
        (proj / "coord" / "tracking.json").unlink()

        # ---- good config again, storage hygiene -----------------------------
        mode("lightweight", "--repo", REPO)
        check("reconfigured after anomalies",
              config_bytes() == b'{"mode": "lightweight", "repo": '
                                b'"owner/repo", "schema_version": 1}\n')
        before = config_path().stat().st_ino
        mode("standard")
        check("set replaces the file in place with no leftovers",
              config_path().stat().st_ino != before
              and not list((proj / "coord").glob(".tracking.json.*")))

        print(f"track mode: {passed} checks passed")


if __name__ == "__main__":
    main()
