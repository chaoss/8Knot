--------------------------- MODULE QueryMetricsRecorder ---------------------------
(* Model of _record(), _events(), and _reset_after_fork() in 8Knot/query_metrics.py *)
(* at 1daa2933, under gunicorn threads and gunicorn/Celery prefork.                *)
(*                                                                              *)
(* Each recording action isolates one shared-state read/write, lock operation,   *)
(* queue allocation, or writer activation. Local bookkeeping is folded into that *)
(* step; pid is constant within a process. Thread.start() internals are abstracted *)
(* to writer activation before it returns; allocation and activation are separate.*)
(* Fork includes the child hook (lines 117-122): its three writes are sequential, *)
(* but no child recording thread runs until the hook returns, so they are one    *)
(* observable transition. The parent's memory is independent. Process 0 forks   *)
(* outside recording calls; process 1 starts fresh calls after the hook.         *)
(* Model only enabled recording (QUERY_METRICS_TOKEN set, lines 84-85), successful *)
(* allocation/startup, and a live writer thereafter. See the skill for bounds.   *)

EXTENDS Naturals

CONSTANTS
    Threads,        \* request threads per process (gunicorn --threads)
    Calls,          \* timing()/search() calls each thread makes
    ParentRecords,  \* TRUE if the forking process itself ever calls timing()/search()
    None

Procs == {0, 1}

VARIABLES
    gpid,     \* module global _pid, per process
    gqueue,   \* module global _queue, per process
    lock,     \* holder of module global _lock, per process: None or <<proc, thread>>
    drained,  \* queues that have a live _writer thread in this process
    nextq,    \* next fresh queue id (queue.Queue())
    forked,   \* the fork has happened
    pc,       \* where each thread is inside timing()/search() -> _record() -> _events()
    events,   \* local `events` in _events()
    ret,      \* the queue _events() returned to _record(), about to put_nowait on it
    calls     \* calls made so far

vars == <<gpid, gqueue, lock, drained, nextq, forked, pc, events, ret, calls>>

Active(p) == IF p = 0 THEN ParentRecords ELSE forked

Init ==
    /\ gpid = [p \in Procs |-> None]                   \* _pid = None      (line 34)
    /\ gqueue = [p \in Procs |-> None]                 \* _queue = None    (line 33)
    /\ lock = [p \in Procs |-> None]                   \* _lock unlocked   (line 32)
    /\ drained = [p \in Procs |-> {}]
    /\ nextq = 1
    /\ forked = FALSE
    /\ pc = [p \in Procs |-> [t \in Threads |-> "idle"]]
    /\ events = [p \in Procs |-> [t \in Threads |-> None]]
    /\ ret = [p \in Procs |-> [t \in Threads |-> None]]
    /\ calls = [p \in Procs |-> [t \in Threads |-> 0]]

Go(p, t, s) == pc' = [pc EXCEPT ![p][t] = s]

\* lines 100-101: pid = os.getpid(); if _pid == pid (one shared read)
CheckPid(p, t) ==
    /\ Active(p) /\ pc[p][t] = "idle" /\ calls[p][t] < Calls
    /\ calls' = [calls EXCEPT ![p][t] = @ + 1]
    /\ Go(p, t, IF gpid[p] = p THEN "fastread" ELSE "acquire")
    /\ UNCHANGED <<gpid, gqueue, lock, drained, nextq, forked, events, ret>>

\* line 102: return _queue  (fast path, no lock)
FastRead(p, t) ==
    /\ pc[p][t] = "fastread"
    /\ ret' = [ret EXCEPT ![p][t] = gqueue[p]]
    /\ Go(p, t, "put")
    /\ UNCHANGED <<gpid, gqueue, lock, drained, nextq, forked, events, calls>>

\* line 103: with _lock:
Acquire(p, t) ==
    /\ pc[p][t] = "acquire" /\ lock[p] = None
    /\ lock' = [lock EXCEPT ![p] = <<p, t>>]
    /\ Go(p, t, "recheck")
    /\ UNCHANGED <<gpid, gqueue, drained, nextq, forked, events, ret, calls>>

\* line 104: if _pid != pid
Recheck(p, t) ==
    /\ pc[p][t] = "recheck"
    /\ Go(p, t, IF gpid[p] # p THEN "create" ELSE "lockedread")
    /\ UNCHANGED <<gpid, gqueue, lock, drained, nextq, forked, events, ret, calls>>

\* line 105: events = queue.Queue(maxsize=QUEUE_SIZE)
Create(p, t) ==
    /\ pc[p][t] = "create"
    /\ events' = [events EXCEPT ![p][t] = nextq]
    /\ nextq' = nextq + 1
    /\ Go(p, t, "startwriter")
    /\ UNCHANGED <<gpid, gqueue, lock, drained, forked, ret, calls>>

\* line 106: threading.Thread(target=_writer, args=(events,), daemon=True).start()
StartWriter(p, t) ==
    /\ pc[p][t] = "startwriter"
    /\ drained' = [drained EXCEPT ![p] = @ \cup {events[p][t]}]
    /\ Go(p, t, "setqueue")
    /\ UNCHANGED <<gpid, gqueue, lock, nextq, forked, events, ret, calls>>

\* line 107: _queue = events
SetQueue(p, t) ==
    /\ pc[p][t] = "setqueue"
    /\ gqueue' = [gqueue EXCEPT ![p] = events[p][t]]
    /\ Go(p, t, "setpid")
    /\ UNCHANGED <<gpid, lock, drained, nextq, forked, events, ret, calls>>

\* line 108: _pid = pid
SetPid(p, t) ==
    /\ pc[p][t] = "setpid"
    /\ gpid' = [gpid EXCEPT ![p] = p]
    /\ Go(p, t, "lockedread")
    /\ UNCHANGED <<gqueue, lock, drained, nextq, forked, events, ret, calls>>

\* line 109: return _queue  (evaluated while still holding the lock)
LockedRead(p, t) ==
    /\ pc[p][t] = "lockedread"
    /\ ret' = [ret EXCEPT ![p][t] = gqueue[p]]
    /\ Go(p, t, "release")
    /\ UNCHANGED <<gpid, gqueue, lock, drained, nextq, forked, events, calls>>

\* lines 103/109: leaving the `with _lock:` block after evaluating the return
Release(p, t) ==
    /\ pc[p][t] = "release"
    /\ lock' = [lock EXCEPT ![p] = None]
    /\ Go(p, t, "put")
    /\ UNCHANGED <<gpid, gqueue, drained, nextq, forked, events, ret, calls>>

\* line 86: _events().put_nowait(event), via timing/search at lines 39/44
Put(p, t) ==
    /\ pc[p][t] = "put"
    /\ ret' = [ret EXCEPT ![p][t] = None]
    /\ Go(p, t, "idle")
    /\ UNCHANGED <<gpid, gqueue, lock, drained, nextq, forked, events, calls>>

\* os.fork() while process 0 records; child hook registered at line 122 runs first.
\* _reset_after_fork(), lines 117-119, replaces inherited lock, queue, and pid.
Fork ==
    /\ ~forked
    /\ forked' = TRUE
    /\ gpid' = [gpid EXCEPT ![1] = None]
    /\ gqueue' = [gqueue EXCEPT ![1] = None]
    /\ lock' = [lock EXCEPT ![1] = None]
    /\ drained' = [drained EXCEPT ![1] = {}]     \* threads do not survive fork
    /\ UNCHANGED <<nextq, pc, events, ret, calls>>

\* every recording thread has made all its calls; nothing more happens
Done ==
    /\ forked
    /\ \A p \in Procs, t \in Threads : ~Active(p) \/ (pc[p][t] = "idle" /\ calls[p][t] = Calls)
    /\ UNCHANGED vars

Step(p, t) ==
    \/ CheckPid(p, t) \/ FastRead(p, t) \/ Acquire(p, t) \/ Recheck(p, t)
    \/ Create(p, t) \/ StartWriter(p, t) \/ SetQueue(p, t) \/ SetPid(p, t) \/ LockedRead(p, t)
    \/ Release(p, t) \/ Put(p, t)

Next == Fork \/ Done \/ \E p \in Procs, t \in Threads : Step(p, t)

\* An event is only put on a queue that a live writer in this process drains.
EventsReachAWriter ==
    \A p \in Procs, t \in Threads : pc[p][t] = "put" => ret[p][t] \in drained[p]

\* _lock is never held by a thread that does not exist in this process.
\* (A fork while another thread holds _lock leaves it held forever in the child.)
NoOrphanedLock ==
    \A p \in Procs : lock[p] # None => lock[p][1] = p

==================================================================================
