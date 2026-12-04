---
name: verify-query-metrics-recorder
description: "Model-check the query metrics recorder (8Knot/query_metrics.py, _record(), _events(), _reset_after_fork()) with TLA+: events target a live writer in the same process and forked children get a fresh lock. Use before merging any change to query_metrics.py, to how gunicorn or Celery workers are started (--preload, --threads, pool type), or to where timing()/search() are called."
---

# Verify the query metrics recorder

## What is verified

- **Property (`EventsReachAWriter`):** when enabled, a call to `timing()` or `search()` reaches `put_nowait` with a queue that has a live `_writer` thread in the same process.
  **Harm if broken:** metrics are silently lost. `_record()` swallows exceptions, so nothing logs a bad queue reference.
- **Property (`NoOrphanedLock`):** `_lock` is never held by a thread that does not exist in the process.
  **Harm if broken:** after a fork, the first `timing()`/`search()` in the child blocks forever, which hangs the request or Celery task that called it.
- **Deadlock checking:** TLC rejects any reachable nonterminal state without a next step. `Done` explicitly stutters after all bounded calls finish. This is not a fairness or eventual-delivery proof.

## Covered code

| Model action | Code (at sync commit) |
| --- | --- |
| `Init` | `8Knot/query_metrics.py` lines 32-34 (`_lock`, `_queue`, `_pid`) |
| `CheckPid`, `FastRead` | `_events()`, lines 100-102 (`pid = os.getpid()`, `if _pid == pid: return _queue`) |
| `Acquire`, `Release` | line 103 (`with _lock:`); release after evaluating line 109 |
| `Recheck` | line 104 (`if _pid != pid`) |
| `Create` | line 105 (allocate a new `queue.Queue`) |
| `StartWriter` | line 106 (start `_writer` with that local queue) |
| `SetQueue`, `SetPid` | lines 107, 108. The order matters: `_queue` before `_pid`. |
| `LockedRead` | line 109 (`return _queue`, while holding the lock) |
| `Put` | `_record()`, line 86 (`_events().put_nowait(event)`); `timing()`/`search()` delegate at lines 39/44 |
| `Fork` | gunicorn/Celery `os.fork()` plus `_reset_after_fork()`, lines 117-119: fresh unlocked `_lock`, `_queue = None`, `_pid = None`; registered at line 122; no inherited writers |
| `Done` | model-only terminal stutter after the bounded calls |

The token check in `_record()` (lines 84-85) is assumed true; the disabled no-op and exception handler (lines 87-89) are outside the model.

Call sites, which define which processes record:
- `8Knot/_celery.py`, lines 58/65 (`queue_wait`, `e2e` in task signals);
- `8Knot/cache_manager/cache_facade.py`, lines 105-106/232 (`source_sql`, `cache_write`, `cache_read`);
- `8Knot/pages/index/index_callbacks.py`, lines 469/472 (`search("repo", ...)`, `search("org", ...)`).

**Sync commit:** `1daa29333a70803c853b807655fd111010292572` (`1daa2933`, branch `query-metrics-endpoint`). Move it forward only after confirming the table still describes the code.

## Bounds and assumptions

- 2 recording threads per process, 2 calls per thread, one fork, 2 processes. Every interleaving within this abstraction is explored: **167 distinct states** for deployment, **51,438** for parent recording.
- `QueryMetricsRecorder.cfg` sets `ParentRecords = FALSE`: the process that forks never calls `timing()`/`search()`. This matches the current call sites:
  - gunicorn runs without `--preload`, so the master never imports the app;
  - Celery's MainProcess never runs tasks;
  - every call site is in a request thread or in a task.
- `ParentRecords.cfg` sets `ParentRecords = TRUE`: parent recording can overlap a fork. This now passes because the child hook resets all three globals.
- Recording actions isolate one shared-state read/write, lock operation, allocation, or writer activation. Local PID lookup/bookkeeping is folded into the adjacent step because PID is constant. Queue allocation and writer activation are separate actions; successful `Thread.start()` is abstracted to activation before returning.
- `Fork` folds the three sequential hook writes into one observable transition: no child recording thread runs until the hook returns, and parent memory is independent. The fork caller is outside `_record()`/`_events()`; the child starts fresh calls. Inherited in-flight recorder frames, reentrant signal handlers, and other at-fork callbacks that record are outside these bounds.
- **Not covered:** allocation/startup failure, writer death, `_writer` batching, Redis failures, queue overflow, counting/exposition logic, free-threaded Python, or more processes/forks/calls. A live writer is assumed to keep running; successful delivery to Redis is not proved.

## Run

```sh
formal/query_metrics/check.sh                      # deployment: must pass
formal/query_metrics/check.sh ParentRecords.cfg    # parent recording: must also pass
```

Both must print `No error has been found` with deadlock checking enabled. You need Java 11 or later; if necessary, prepend a Java installation's `bin` to `PATH`. The script downloads the v1.7.4 release of `tla2tools.jar` and checks its SHA-256 (its CLI banner is TLC2 2.19). Runs take a few seconds at these bounds.

TLC uses breadth-first search, so its first invariant counterexample is shortest in model actions. Translate each state transition into the mapped code operation; include the initial state separately when counting trace length.

## When a change touches covered code

1. Diff the covered lines against the sync commit. If the steps changed (split, reordered, moved outside the lock, new code that writes `_queue` or `_pid`), update `QueryMetricsRecorder.tla` from the code first, keeping one indivisible step per action, and only then rerun.
2. **If it fails, replay the trace against the real code** before you call it a bug.
   - If every step can happen in the code, it is a bug. Report it as steps in the code's words.
   - If a step cannot happen in the code, the model is wrong. Fix the model.
   - Never weaken an invariant or a bound to get a pass.
3. **If it passes, show that it can still fail.** Copy the model, configs, and `check.sh` outside the repo. Run each mutation independently with unchanged invariants/bounds/deadlock checking, then discard the copies:
   - Remove the reset: in `Fork`, assign the child's `gpid`, `gqueue`, and `lock` from process 0 instead of `None`; keep child writers empty. `ParentRecords.cfg` must break `NoOrphanedLock`.
   - Publish PID first: change the control flow to `StartWriter -> SetPid -> SetQueue -> LockedRead`. `QueryMetricsRecorder.cfg` must break `EventsReachAWriter`.
4. If startup flags or call sites change, reassess which process forks and whether callbacks or in-flight recorder frames fall outside the model. Run both configurations; parent recording alone is now supported.
5. Update the coverage table, measured state counts, and sync commit. CI runs both configurations and warns if recorder code changes without a model/skill update.

## Fixed: child inherits a lock held by a vanished thread

Before the hook, a parent thread holding `_lock` at fork left the child blocked forever. The reset at `1daa2933` replaces that lock and discards the inherited queue/PID before any child recording.

Verified 2026-12-04 with pinned TLC and Java 25:
- Deployment: `286 states generated, 167 distinct states found`, no error.
- Parent recording: `174777 states generated, 51438 distinct states found`, no error.
- Reset removed: exit 12, `Invariant NoOrphanedLock is violated`, 22 distinct states explored. Shortest trace: initial state → parent `CheckPid` → parent `Acquire` → `Fork`. The child's lock owner is `<<0, t1>>`, which does not exist in process 1.
- PID published first: exit 12, `Invariant EventsReachAWriter is violated`, 32 distinct states explored. Shortest trace: initial state → `Fork` → child t1 `CheckPid` → `Acquire` → `Recheck` → `Create` → `StartWriter` → `SetPid` → child t2 `CheckPid` → `FastRead`. Thread t2 is about to call `put_nowait` on `None`, even though a writer is running on t1's unpublished queue; `_record()` would swallow the resulting exception.

Real-code replay on CPython 3.12, with `QUERY_METRICS_TOKEN` set and Redis installed: a helper thread acquires `m._lock`, signals readiness, and waits; the main thread forks. In the child, install `SIGALRM` to call `os._exit(124)`, arm `signal.alarm(1)`, then call `m.timing("source_sql", "fork_replay", 0.1)`. Use separate interpreter runs for each variant. CPython has no unregister API: for the negative control, intercept `os.register_at_fork` during import and suppress only this module's `_reset_after_fork` registration, forwarding every other registration unchanged. The product file stays unchanged.

```text
no-hook: ALARM after 1s; child timing() blocked
no-hook: child exit=124, expected=124
with-hook: child timing() returned in 0.003164s; fresh queue and PID
with-hook: child exit=0, expected=0
```

The positive replay also asserts the child's `_pid == os.getpid()`, `_queue is not None`, and `_lock` is unlocked. Both threaded forks emit Python 3.12's expected `DeprecationWarning`; the alarm makes the negative control bounded.
