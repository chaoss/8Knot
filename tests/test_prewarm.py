"""Scheduling tests use fake task results and a fake clock; the resolver test uses a live test database."""

import ast
import importlib
import logging
import os
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import uuid4

import pytest

from cache_manager import prewarm

ROOT = Path(__file__).parents[1]


class FakeJob:
    """A Celery result that finishes after `ticks` polls; ticks=None never finishes (a RETRY loop)."""

    def __init__(self, job_id, ticks, error, on_success, flaky_polls=0):
        self.id = job_id
        self.flaky_polls = flaky_polls  # result backend raises for this many state reads
        self.ticks = ticks
        self.error = error
        self.on_success = on_success
        self.result = None
        self.done = False
        self.observed = False  # the warmer has read its terminal state, so its slot may be released

    def tick(self):
        if self.done or self.ticks is None:
            return
        self.ticks -= 1
        if self.ticks <= 0:
            self.done = True
            if self.error is None:
                self.on_success()
            else:
                self.result = self.error

    def _backend(self):
        if self.flaky_polls > 0:
            self.flaky_polls -= 1
            raise ConnectionError("result backend unavailable")

    def ready(self):
        self._backend()
        self.observed = self.done
        return self.done

    def successful(self):
        return self.done and self.error is None


@pytest.fixture
def runtime(monkeypatch):
    for key in ("HOST", "PORT", "DATABASE", "USERNAME", "PASSWORD"):
        monkeypatch.setenv(f"AUGUR_{key}", "5432" if key == "PORT" else "unused")
    cf = importlib.import_module("cache_manager.cache_facade")
    registry = importlib.import_module("queries.registry")
    manager = importlib.import_module("db_manager.collectoss_manager")
    repos = {"first": [1, 2], "second": [2, 3], "third": [4]}
    resolve = Mock(side_effect=lambda names: {name: repos[name] for name in names if name in repos})
    monkeypatch.setattr(manager.CollectOSSManager, "resolve_org_repos", resolve)
    get_engine = Mock()
    monkeypatch.setattr(manager.CollectOSSManager, "get_engine", get_engine)

    clock = SimpleNamespace(now=0.0)
    jobs = []
    state = SimpleNamespace(peak=0, behavior={}, ticks=1, cached=set(), events=[], calls={})

    def outstanding():
        return sum(not job.observed for job in jobs)

    def fake_sleep(seconds):
        clock.now += seconds
        for job in jobs:
            job.tick()

    monkeypatch.setattr(prewarm.time, "monotonic", lambda: clock.now)
    monkeypatch.setattr(prewarm.time, "sleep", fake_sleep)

    tasks = []
    for name in ("alpha", "beta"):
        task = Mock(__name__=name)

        def dispatch(args, queue, name=name):
            assert queue == "data"
            missing = args[0]
            call = state.calls[name] = state.calls.get(name, 0) + 1
            # behavior: name -> "fail" | "hang" | "nocache" | "flaky" | callable(call) -> one of those or None
            action = state.behavior.get(name)
            action = action(call, missing) if callable(action) else action
            state.events.append(("dispatch", name, missing))

            def succeed():
                state.events.append(("complete", name, missing))
                if action != "nocache":
                    state.cached.update((name, repo) for repo in missing)

            error = RuntimeError("query failed") if action == "fail" else None
            ticks = None if action == "hang" else state.ticks
            job = FakeJob(
                f"{name}-{missing}",
                ticks,
                error,
                succeed,
                flaky_polls=4 if action == "flaky" else 0,
            )
            jobs.append(job)
            state.peak = max(state.peak, outstanding())
            return job

        task.apply_async.side_effect = dispatch
        tasks.append(task)
    monkeypatch.setattr(registry, "QUERIES", tasks)
    monkeypatch.setattr(
        cf,
        "get_uncached",
        lambda name, ids: [repo for repo in ids if (name, repo) not in state.cached],
    )
    return SimpleNamespace(
        cf=cf,
        tasks=tasks,
        state=state,
        jobs=jobs,
        resolve=resolve,
        get_engine=get_engine,
        outstanding=outstanding,
        clock=clock,
    )


def test_parse_and_disabled_cli(monkeypatch):
    assert prewarm.parse_orgs(" Kubernetes, apache, ,kubernetes,ANSIBLE ") == [
        "kubernetes",
        "apache",
        "ansible",
    ]
    monkeypatch.setattr(prewarm, "warm_orgs", Mock(side_effect=AssertionError("must not run")))
    assert prewarm.main(["--orgs", " , "]) == 0
    assert prewarm.main(["--orgs", ""]) == 0


def test_max_in_flight_must_be_positive():
    with pytest.raises(SystemExit):
        prewarm.main(["--orgs", "first", "--max-in-flight", "0"])


def test_sequential_orgs_only_missing_and_second_run_no_dispatch(runtime):
    runtime.state.cached.add(("alpha", 1))
    assert prewarm.warm_orgs(["first", "second"]) == 4
    assert [e for e in runtime.state.events if e[0] == "dispatch"] == [
        ("dispatch", "alpha", [2]),
        ("dispatch", "beta", [1, 2]),
        ("dispatch", "alpha", [3]),
        ("dispatch", "beta", [3]),
    ]
    # each org was resolved with the bulk API after the engine was initialized
    assert [call.args for call in runtime.resolve.call_args_list] == [
        (["first"],),
        (["second"],),
    ]
    assert runtime.get_engine.called
    runtime.state.events.clear()
    assert prewarm.warm_orgs(["first", "second"]) == 0
    assert runtime.state.events == []


@pytest.mark.parametrize("action", ["fail", "nocache"])
def test_task_failure_drains_org_continues_and_exits_nonzero(runtime, action):
    runtime.state.behavior["alpha"] = lambda call, missing: (action if missing == [1, 2] else None)
    assert prewarm.main(["--orgs", "first,second"]) == 1
    # first org's other task was drained, then the second org still ran fully
    assert ("complete", "beta", [1, 2]) in runtime.state.events
    assert ("complete", "alpha", [2, 3]) in runtime.state.events and (
        "complete",
        "beta",
        [3],
    ) in runtime.state.events
    assert runtime.cf.get_uncached("alpha", [1, 2]) == [1]  # repo 2 was collected by the later org


def test_final_exit_nonzero_despite_later_success(runtime, caplog):
    runtime.state.behavior["beta"] = lambda call, missing: "fail" if call == 1 else None
    with caplog.at_level(logging.INFO):
        assert prewarm.main(["--orgs", "first,second"]) == 1
    assert "PREWARM second: verified" in caplog.text
    assert "PREWARM first: verified" not in caplog.text
    assert "incomplete for orgs: first" in caplog.text


def test_dispatch_failure_still_waits_submitted_tasks(runtime):
    runtime.tasks[1].apply_async.side_effect = RuntimeError("broker unavailable")
    assert prewarm.main(["--orgs", "first,second"]) == 1
    assert ("complete", "alpha", [1, 2]) in runtime.state.events
    assert (
        "complete",
        "alpha",
        [3],
    ) in runtime.state.events  # later org still attempted
    assert runtime.resolve.call_count == 2
    assert runtime.outstanding() == 0


def test_unknown_and_empty_orgs_do_not_abort_later_orgs(runtime):
    assert prewarm.main(["--orgs", "unknown,first,missing,second"]) == 1
    assert runtime.resolve.call_count == 4
    assert runtime.cf.get_uncached("alpha", [1, 2, 3]) == []
    assert runtime.cf.get_uncached("beta", [1, 2, 3]) == []


def test_unknown_org_fails_without_dispatch(runtime):
    assert prewarm.main(["--orgs", "unknown"]) == 1
    assert runtime.state.events == []


def test_resolution_error_continues_with_next_org(runtime):
    runtime.get_engine.side_effect = [RuntimeError("source down"), None, None]
    assert prewarm.main(["--orgs", "first,second"]) == 1
    assert runtime.cf.get_uncached("alpha", [2, 3]) == []


def test_peak_in_flight_never_exceeds_cap_across_orgs(runtime):
    # Tasks need several polls, and a retried task keeps its slot until its final attempt.
    runtime.state.ticks = 3
    assert prewarm.warm_orgs(["first", "second", "third"], max_in_flight=1) == 6
    assert runtime.state.peak == 1
    runtime.state.cached.clear()
    runtime.state.peak = 0
    assert prewarm.warm_orgs(["first", "second", "third"], max_in_flight=2) == 6
    assert runtime.state.peak == 2


def test_timed_out_leftovers_keep_slots_and_cap_holds(runtime):
    # alpha never finishes (endless RETRY) in the first org; the org times out but the slot stays taken.
    runtime.state.behavior["alpha"] = lambda call, missing: ("hang" if missing == [1, 2] else None)
    runtime.state.ticks = 2
    with pytest.raises(RuntimeError, match="first"):
        prewarm.warm_orgs(["first", "second", "third"], timeout=30, max_in_flight=2)
    assert runtime.state.peak <= 2
    assert runtime.outstanding() == 1  # only the hung leftover
    # later orgs ran with the one remaining slot
    assert runtime.cf.get_uncached("alpha", [3, 4]) == []
    assert runtime.cf.get_uncached("beta", [1, 2, 3, 4]) == []


def test_saturated_deadline_fails_without_over_dispatch(runtime, caplog):
    runtime.state.behavior["alpha"] = "hang"
    runtime.state.behavior["beta"] = "hang"
    with pytest.raises(RuntimeError, match="first, second"):
        prewarm.warm_orgs(["first", "second"], timeout=10, max_in_flight=2)
    # the first org filled both slots; the second never found capacity
    assert runtime.state.peak == 2
    assert [e for e in runtime.state.events if e[0] == "dispatch"] == [
        ("dispatch", "alpha", [1, 2]),
        ("dispatch", "beta", [1, 2]),
    ]
    assert "outstanding jobs" in caplog.text


def test_retry_keeps_slot_until_terminal(runtime):
    # first alpha task stays pending for many polls (retrying); no extra task may start beyond the cap
    runtime.state.behavior["alpha"] = lambda call, missing: None
    runtime.state.ticks = 5
    assert prewarm.warm_orgs(["first"], max_in_flight=1) == 2
    assert runtime.state.peak == 1
    dispatches = [e for e in runtime.state.events if e[0] != "dispatch"]
    assert dispatches[0][:2] == (
        "complete",
        "alpha",
    )  # beta started only after alpha finished


def test_backend_errors_keep_slot_until_terminal(runtime):
    # Jobs finish after one poll, but the result backend raises on their first reads. A job whose
    # terminal state was not read still holds its slot, so the cap must not be exceeded.
    runtime.state.behavior["alpha"] = "flaky"
    runtime.state.behavior["beta"] = "flaky"
    assert prewarm.warm_orgs(["first", "second"], max_in_flight=1) == 4
    assert runtime.state.peak == 1
    assert runtime.outstanding() == 0
    assert all(job.flaky_polls == 0 and job.observed for job in runtime.jobs)


def test_first_browser_selection_after_warm_has_no_dispatch(runtime, caplog):
    prewarm.warm_orgs(["first"])
    runtime.state.events.clear()
    # Execute the actual callback body without booting Dash, fetching bot lists,
    # or connecting to a production source DB. This is not a browser E2E test.
    source = ROOT / "8Knot/pages/index/index_callbacks.py"
    tree = ast.parse(source.read_text())
    callback = next(node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name == "run_queries")
    callback.decorator_list = []
    namespace = {"QUERIES": runtime.tasks, "cf": runtime.cf, "logging": logging}
    exec(
        compile(ast.Module(body=[callback], type_ignores=[]), str(source), "exec"),
        namespace,
    )
    assert namespace["run_queries"]([1, 2]) == []
    assert runtime.state.events == []
    assert caplog.text.count("NO DISPATCH") == 2


def test_browser_uses_the_shared_registry():
    tree = ast.parse((ROOT / "8Knot/pages/index/index_callbacks.py").read_text())
    imports = [n for n in tree.body if isinstance(n, ast.ImportFrom) and n.module == "queries.registry"]
    assert [alias.name for alias in imports[0].names] == ["QUERIES"]
    assert not any(
        isinstance(n, ast.Assign) and n.targets[0].id == "QUERIES"
        for n in tree.body
        if isinstance(n, ast.Assign) and isinstance(n.targets[0], ast.Name)
    )


def test_default_disabled_needs_no_database_credentials():
    sample = (ROOT / ".env.sample").read_text().splitlines()
    assert "PREWARM_ORGS=" in sample
    env = {k: v for k, v in os.environ.items() if not k.startswith(("AUGUR_", "PREWARM_"))}
    result = subprocess.run(
        [sys.executable, "cache_manager/prewarm.py"],
        cwd=ROOT / "8Knot",
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert result.returncode == 0, result.stderr
    assert "PREWARM disabled" in result.stderr


def test_standalone_registry_import_does_not_boot_dash(runtime):
    code = """
import sys
from queries.registry import QUERIES
assert len(QUERIES) == 16
assert len({q.name for q in QUERIES}) == 16
assert all(q.name == q.run.__module__ + '.' + q.__name__ for q in QUERIES)
assert 'app' not in sys.modules
assert 'pages.index.index_callbacks' not in sys.modules
"""
    subprocess.run(
        [sys.executable, "-c", code],
        env={
            **os.environ,
            "PYTHONPATH": str(ROOT / "8Knot"),
            **{f"AUGUR_{k}": "unused" for k in ("HOST", "DATABASE", "USERNAME", "PASSWORD")},
            "AUGUR_PORT": "5432",
        },
        check=True,
        timeout=30,
    )


def test_registered_task_names_are_unchanged():
    from queries.registry import QUERIES

    assert [q.name for q in QUERIES] == [
        f"queries.{module}.{fn}"
        for module, fn in (
            ("issues_query", "issues_query"),
            ("commits_query", "commits_query"),
            ("contributors_query", "contributors_query"),
            ("prs_query", "prs_query"),
            ("issue_assignee_query", "issue_assignee_query"),
            ("pr_assignee_query", "pr_assignee_query"),
            ("pr_response_query", "pr_response_query"),
            ("cntrb_per_file_query", "cntrb_per_file_query"),
            ("repo_files_query", "repo_files_query"),
            ("pr_files_query", "pr_file_query"),
            ("repo_languages_query", "repo_languages_query"),
            ("package_version_query", "package_version_query"),
            ("repo_releases_query", "repo_releases_query"),
            ("ossf_score_query", "ossf_score_query"),
            ("repo_info_query", "repo_info_query"),
            ("affiliation_query", "affiliation_query"),
        )
    ]


@pytest.mark.skipif(
    not os.getenv("QUERY_TEST_DSN"),
    reason="Set QUERY_TEST_DSN to run the live resolver test",
)
def test_real_bulk_resolver_initializes_engine_and_skips_unknown_orgs(monkeypatch):
    import psycopg2 as pg

    credentials = pg.extensions.parse_dsn(os.environ["QUERY_TEST_DSN"])
    schema = f"prewarm_test_{uuid4().hex}"
    for key, value in {
        "HOST": credentials["host"],
        "PORT": credentials.get("port", "5432"),
        "DATABASE": credentials["dbname"],
        "USERNAME": credentials["user"],
        "PASSWORD": credentials.get("password", ""),
        "SCHEMA": schema,
    }.items():
        monkeypatch.setenv(f"AUGUR_{key}", value)
    registry = importlib.import_module("queries.registry")
    cf = importlib.import_module("cache_manager.cache_facade")
    conn = pg.connect(os.environ["QUERY_TEST_DSN"])
    conn.autocommit = True
    try:
        with conn.cursor() as cur:
            cur.execute(f'CREATE SCHEMA "{schema}"')
            cur.execute(f'SET search_path TO "{schema}"')
            cur.execute("CREATE TABLE repo_groups (repo_group_id int PRIMARY KEY, rg_name text)")
            cur.execute("CREATE TABLE repo (repo_id int, repo_group_id int)")
            cur.execute("INSERT INTO repo_groups VALUES (1, 'Kubernetes'), (2, 'Apache')")
            cur.execute("INSERT INTO repo VALUES (10, 1), (11, 1), (20, 2)")
        cached = set()
        tasks = []
        for name in ("alpha", "beta"):
            task = Mock(__name__=name)

            def dispatch(args, queue, name=name):
                cached.update((name, repo) for repo in args[0])
                return SimpleNamespace(id=f"{name}-{args[0]}", ready=lambda: True, successful=lambda: True)

            task.apply_async.side_effect = dispatch
            tasks.append(task)
        monkeypatch.setattr(registry, "QUERIES", tasks)
        monkeypatch.setattr(
            cf,
            "get_uncached",
            lambda name, ids: [r for r in ids if (name, r) not in cached],
        )
        with pytest.raises(RuntimeError, match="nonexistent"):
            prewarm.warm_orgs(["nonexistent", "kubernetes", "apache"], timeout=30)
        assert cached == {(n, r) for n in ("alpha", "beta") for r in (10, 11, 20)}
    finally:
        with conn.cursor() as cur:
            cur.execute(f'DROP SCHEMA "{schema}" CASCADE')
        conn.close()
