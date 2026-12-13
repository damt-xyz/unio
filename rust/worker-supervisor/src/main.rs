// Unio — Copyright (C) 2026 Daniel Mitev
// Public attribution: Daniel Mevit (@danielmevit)
// Original project: https://github.com/danielmevit/unio
// SPDX-License-Identifier: AGPL-3.0-only
// See LICENSE and NOTICE for attribution and warranty terms.

//! Offline child-process supervision pilot for `unio supervisor pilot`.
//!
//! Dependency-free (standard library only). The supervisor mode spawns a
//! bounded synthetic child mode of this same binary and records exactly one
//! JSON observation line per run. Only spawned, owned `Child` handles are
//! ever signalled: no PID scanning, no process-group operations, no
//! arbitrary signal targets, no provider calls, no fabricated statuses.

use std::env;
use std::process::{Child, Command, ExitStatus, Stdio};
use std::thread;
use std::time::{Duration, Instant};

const SCENARIOS: [&str; 4] = [
    "fast-success",
    "fast-failure",
    "nested",
    "missing-exit-evidence",
];

// Exit contract (mirrored by `unio supervisor pilot`, which preserves it):
//   0  observed child exited 0 (nested: the owned tree was bounded and reaped)
//   2  usage error (unknown scenario or child mode)
//   3  fast-failure: the observed child's exact nonzero code
//   4  launch succeeded but no exit evidence within the deadline
//   5  launch (spawn) failure
const USAGE_EXIT: i32 = 2;
const FAST_FAILURE_EXIT: i32 = 3;
const NO_EXIT_EVIDENCE_EXIT: i32 = 4;
const LAUNCH_FAILURE_EXIT: i32 = 5;

// A deliberately hanging fixture is always bounded twice: the supervisor
// holds the Child handle and applies a small deadline, and the fixture
// itself self-exits within its own budget so even an orphan cannot linger.
const MISSING_EVIDENCE_DEADLINE: Duration = Duration::from_millis(2000);
const NESTED_DEADLINE: Duration = Duration::from_millis(2500);
const HANG_FIXTURE_BUDGET: Duration = Duration::from_secs(30);
const POLL_INTERVAL: Duration = Duration::from_millis(10);

fn jstr(value: &str) -> String {
    let mut out = String::with_capacity(value.len() + 2);
    out.push('"');
    for ch in value.chars() {
        match ch {
            '"' => out.push_str("\\\""),
            '\\' => out.push_str("\\\\"),
            '\n' => out.push_str("\\n"),
            '\r' => out.push_str("\\r"),
            '\t' => out.push_str("\\t"),
            c if (c as u32) < 0x20 => {
                out.push_str(&format!("\\u{:04x}", c as u32));
            }
            c => out.push(c),
        }
    }
    out.push('"');
    out
}

fn exit_evidence(status: &ExitStatus) -> String {
    if let Some(code) = status.code() {
        return format!("{{\"kind\":\"code\",\"code\":{code}}}");
    }
    #[cfg(unix)]
    {
        use std::os::unix::process::ExitStatusExt;
        if let Some(signal) = status.signal() {
            return format!("{{\"kind\":\"signal\",\"signal\":{signal}}}");
        }
    }
    "{\"kind\":\"unknown\"}".to_string()
}

/// Poll the owned child until it exits or the deadline passes.
/// `None` means genuinely absent evidence at the deadline, never a guess.
fn wait_with_deadline(child: &mut Child, deadline: Duration) -> Option<ExitStatus> {
    let started = Instant::now();
    loop {
        match child.try_wait() {
            Ok(Some(status)) => return Some(status),
            Ok(None) => {
                if started.elapsed() >= deadline {
                    return None;
                }
                thread::sleep(POLL_INTERVAL);
            }
            Err(_) => return None,
        }
    }
}

/// Bounded cleanup of exactly this owned child handle: signal it, then reap
/// it. Nothing outside the handle is ever touched.
fn kill_and_reap(child: &mut Child) -> (bool, Option<ExitStatus>) {
    let killed = child.kill().is_ok();
    let reaped = child.wait().ok();
    (killed, reaped)
}

fn spawn_fixture(exe: &str, kind: &str, stdout: Stdio, stderr: Stdio) -> std::io::Result<Child> {
    Command::new(exe)
        .arg("--child")
        .arg(kind)
        .stdout(stdout)
        .stderr(stderr)
        .spawn()
}

fn observation(
    scenario: &str,
    launch: &str,
    state: &str,
    exit_json: &str,
    extra: &str,
    elapsed: Duration,
    child_pid: Option<u32>,
) {
    let pid = match child_pid {
        Some(pid) => pid.to_string(),
        None => "null".to_string(),
    };
    println!(
        "{{\"schema_version\":1,\"command\":\"unio supervisor pilot\",\"scenario\":{},\"launch\":{},\"state\":{},\"exit\":{},{}\"elapsed_ms\":{},\"child_pid\":{}}}",
        jstr(scenario),
        jstr(launch),
        jstr(state),
        exit_json,
        extra,
        elapsed.as_millis(),
        pid
    );
}

fn run_child_mode(kind: &str, exe: &str) -> ! {
    match kind {
        "fast-success" => {
            println!("fixture fast-success: exiting 0");
            std::process::exit(0);
        }
        "fast-failure" => {
            eprintln!("fixture fast-failure: exiting {FAST_FAILURE_EXIT}");
            std::process::exit(FAST_FAILURE_EXIT);
        }
        "hang" => {
            // Self-bounded hanging fixture: never outlives its own budget.
            thread::sleep(HANG_FIXTURE_BUDGET);
            std::process::exit(0);
        }
        "nested-parent" => {
            // An owned descendant: this fixture owns exactly one child (the
            // hanging fixture), applies its own small deadline, and signals
            // nothing outside that owned child handle.
            let started = Instant::now();
            let mut child = match spawn_fixture(exe, "hang", Stdio::null(), Stdio::null()) {
                Ok(child) => child,
                Err(err) => {
                    eprintln!("fixture nested-parent: spawn failed: {err}");
                    std::process::exit(LAUNCH_FAILURE_EXIT);
                }
            };
            let owned_child_pid = child.id();
            match wait_with_deadline(&mut child, NESTED_DEADLINE) {
                Some(status) => {
                    // The owned child ended by itself before the deadline.
                    println!(
                        "{{\"schema_version\":1,\"fixture\":\"nested-parent\",\"launch\":\"success\",\"state\":\"observed-exit\",\"exit\":{},\"elapsed_ms\":{},\"owned_child_pid\":{}}}",
                        exit_evidence(&status),
                        started.elapsed().as_millis(),
                        owned_child_pid
                    );
                    std::process::exit(status.code().unwrap_or(NO_EXIT_EVIDENCE_EXIT));
                }
                None => {
                    // Bounded termination of exactly this owned child, then
                    // reap it and report the honest evidence.
                    let (killed, reaped) = kill_and_reap(&mut child);
                    let state = if killed {
                        "killed-after-deadline"
                    } else {
                        "deadline-expired-cleanup-failed"
                    };
                    let exit_json = match &reaped {
                        Some(status) => exit_evidence(status),
                        None => "null".to_string(),
                    };
                    println!(
                        "{{\"schema_version\":1,\"fixture\":\"nested-parent\",\"launch\":\"success\",\"state\":{},\"exit\":{},\"cleanup\":{{\"killed_owned_child\":{}}},\"elapsed_ms\":{},\"owned_child_pid\":{}}}",
                        jstr(state),
                        exit_json,
                        killed,
                        started.elapsed().as_millis(),
                        owned_child_pid
                    );
                    // The supervision duty itself completed: the fixture was
                    // bounded, signalled only as owned, and reaped.
                    std::process::exit(if killed { 0 } else { NO_EXIT_EVIDENCE_EXIT });
                }
            }
        }
        _ => {
            eprintln!("unknown child mode '{kind}'");
            std::process::exit(USAGE_EXIT);
        }
    }
}

fn run_scenario(scenario: &str, exe: &str) -> i32 {
    let started = Instant::now();
    match scenario {
        "fast-success" | "fast-failure" => {
            // Fast exits are legitimate: a plain wait captures the exact
            // child result, including a nonzero code, with no deadline that
            // could misclassify a quick exit.
            match spawn_fixture(exe, scenario, Stdio::piped(), Stdio::piped()) {
                Ok(child) => {
                    let child_pid = child.id();
                    match child.wait_with_output() {
                        Ok(output) => {
                            let evidence = exit_evidence(&output.status);
                            observation(
                                scenario,
                                "success",
                                "observed-exit",
                                &evidence,
                                "",
                                started.elapsed(),
                                Some(child_pid),
                            );
                            output.status.code().unwrap_or(NO_EXIT_EVIDENCE_EXIT)
                        }
                        Err(_) => {
                            observation(
                                scenario,
                                "success",
                                "wait-failed",
                                "null",
                                "",
                                started.elapsed(),
                                Some(child_pid),
                            );
                            NO_EXIT_EVIDENCE_EXIT
                        }
                    }
                }
                Err(_) => {
                    observation(
                        scenario,
                        "failed",
                        "spawn-failed",
                        "null",
                        "",
                        started.elapsed(),
                        None,
                    );
                    LAUNCH_FAILURE_EXIT
                }
            }
        }
        "nested" => {
            match spawn_fixture(exe, "nested-parent", Stdio::piped(), Stdio::piped()) {
                Ok(child) => {
                    let child_pid = child.id();
                    match child.wait_with_output() {
                        Ok(output) => {
                            let evidence = exit_evidence(&output.status);
                            // Splice the owned descendant's own JSON
                            // observation line (produced by this binary)
                            // into the supervisor observation.
                            let descendant = String::from_utf8_lossy(&output.stdout)
                                .lines()
                                .rev()
                                .find(|line| line.starts_with('{') && line.ends_with('}'))
                                .map(|line| format!("\"descendant\":{line},"))
                                .unwrap_or_default();
                            observation(
                                scenario,
                                "success",
                                "observed-exit",
                                &evidence,
                                &descendant,
                                started.elapsed(),
                                Some(child_pid),
                            );
                            output.status.code().unwrap_or(NO_EXIT_EVIDENCE_EXIT)
                        }
                        Err(_) => {
                            observation(
                                scenario,
                                "success",
                                "wait-failed",
                                "null",
                                "",
                                started.elapsed(),
                                Some(child_pid),
                            );
                            NO_EXIT_EVIDENCE_EXIT
                        }
                    }
                }
                Err(_) => {
                    observation(
                        scenario,
                        "failed",
                        "spawn-failed",
                        "null",
                        "",
                        started.elapsed(),
                        None,
                    );
                    LAUNCH_FAILURE_EXIT
                }
            }
        }
        "missing-exit-evidence" => {
            match spawn_fixture(exe, "hang", Stdio::null(), Stdio::null()) {
                Ok(mut child) => {
                    let child_pid = child.id();
                    match wait_with_deadline(&mut child, MISSING_EVIDENCE_DEADLINE) {
                        Some(status) => {
                            // Not expected with this fixture (its own budget
                            // far exceeds the deadline), but still exact
                            // evidence if it ever happens.
                            observation(
                                scenario,
                                "success",
                                "observed-exit",
                                &exit_evidence(&status),
                                "",
                                started.elapsed(),
                                Some(child_pid),
                            );
                            status.code().unwrap_or(NO_EXIT_EVIDENCE_EXIT)
                        }
                        None => {
                            // Launch succeeded but no exit evidence exists:
                            // record null plus an explicit state, never a
                            // fabricated exit, then boundedly clean up the
                            // owned child handle.
                            let (killed, reaped) = kill_and_reap(&mut child);
                            let cleanup = format!(
                                "\"cleanup\":{{\"killed_owned_child\":{},\"reap_exit\":{}}},\"deadline_ms\":{},",
                                killed,
                                reaped
                                    .as_ref()
                                    .map(exit_evidence)
                                    .unwrap_or_else(|| "null".to_string()),
                                MISSING_EVIDENCE_DEADLINE.as_millis()
                            );
                            observation(
                                scenario,
                                "success",
                                "no-exit-evidence",
                                "null",
                                &cleanup,
                                started.elapsed(),
                                Some(child_pid),
                            );
                            NO_EXIT_EVIDENCE_EXIT
                        }
                    }
                }
                Err(_) => {
                    observation(
                        scenario,
                        "failed",
                        "spawn-failed",
                        "null",
                        "",
                        started.elapsed(),
                        None,
                    );
                    LAUNCH_FAILURE_EXIT
                }
            }
        }
        _ => USAGE_EXIT,
    }
}

fn usage_exit(exe: &str) -> ! {
    eprintln!("usage: {exe} SCENARIO");
    eprintln!("  scenarios: fast-success fast-failure nested missing-exit-evidence");
    eprintln!("  fixture mode: {exe} --child fast-success|fast-failure|hang|nested-parent");
    std::process::exit(USAGE_EXIT);
}

fn main() {
    let args: Vec<String> = env::args().collect();
    let exe = args
        .first()
        .cloned()
        .unwrap_or_else(|| "unio-worker-supervisor".to_string());
    if args.len() == 3 && args[1] == "--child" {
        run_child_mode(&args[2], &exe);
    }
    if args.len() == 2 && SCENARIOS.contains(&args[1].as_str()) {
        let code = run_scenario(&args[1], &exe);
        std::process::exit(code);
    }
    usage_exit(&exe);
}
