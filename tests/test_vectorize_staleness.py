"""Golden equivalence tests for vectorized staleness counts in pr_staleness and issue_staleness."""

import importlib
import sys
import types
from unittest.mock import patch

from dateutil.relativedelta import relativedelta
import numpy as np
import pandas as pd
import pytest


def _import_viz(module_name: str):
    """Import a viz module with minimal app/cache stubs, leaving sys.modules clean for other tests."""
    if module_name in sys.modules:
        return sys.modules[module_name]

    app_stub = types.ModuleType("app")

    class _DummyCelery:
        def task(self, *args, **kwargs):
            return lambda fn: fn

    app_stub.celery_app = _DummyCelery()
    cm_stub = types.ModuleType("cache_manager")
    cf_stub = types.ModuleType("cache_manager.cache_facade")
    cm_stub.cache_facade = cf_stub

    stubs = {
        "app": app_stub,
        "cache_manager": cm_stub,
        "cache_manager.cache_facade": cf_stub,
    }
    pre_existing = set(sys.modules)
    with patch.dict(sys.modules, stubs):
        mod = importlib.import_module(module_name)
    for name in list(sys.modules):
        if name not in pre_existing and name.startswith("queries."):
            del sys.modules[name]
    return mod


pr_staleness = _import_viz("pages.contributions.visualizations.pr_staleness")
issue_staleness = _import_viz("pages.contributions.visualizations.issue_staleness")
staleness_utils = importlib.import_module("pages.utils.staleness_utils")


def _old_get_new_staling_stale_up_to(df: pd.DataFrame, date, staling_interval: int, stale_interval: int):
    """Reference copy of the original per-date get_new_staling_stale_up_to helper."""
    df_created = df[df["created_at"] <= date]
    df_in_range = df_created[df_created["closed_at"] > date]
    df_in_range = pd.concat([df_in_range, df_created[df_created.closed_at.isnull()]])

    staling_days = date - relativedelta(days=+staling_interval)
    stale_days = date - relativedelta(days=+stale_interval)

    num_total = df_in_range.shape[0]
    num_new = df_in_range[df_in_range["created_at"] >= staling_days].shape[0]
    staling = df_in_range[df_in_range["created_at"] > stale_days]
    num_staling = staling[staling["created_at"] < staling_days].shape[0]
    num_stale = num_total - (num_new + num_staling)

    return [num_new, num_staling, num_stale]


def _old_pr_staleness_process_data(df: pd.DataFrame, interval: str, staling_interval: int, stale_interval: int):
    """Reference copy of original pr_staleness.process_data."""
    df["created_at"] = pd.to_datetime(df["created_at"], utc=True)
    df["merged_at"] = pd.to_datetime(df["merged_at"], utc=True)
    df["closed_at"] = pd.to_datetime(df["closed_at"], utc=True)
    df = df.sort_values(by="created_at", axis=0, ascending=True)

    earliest = df["created_at"].min()
    latest = max(df["created_at"].max(), df["closed_at"].max())
    dates = pd.date_range(start=earliest, end=latest, freq=interval, inclusive="both")
    df_status = dates.to_frame(index=False, name="Date")
    df_status["New"], df_status["Staling"], df_status["Stale"] = zip(
        *df_status.apply(
            lambda row: _old_get_new_staling_stale_up_to(df, row.Date, staling_interval, stale_interval),
            axis=1,
        )
    )

    if interval == "M":
        df_status["Date"] = df_status["Date"].dt.strftime("%Y-%m")
    elif interval == "Y":
        df_status["Date"] = df_status["Date"].dt.year

    return df_status


def _old_issue_staleness_process_data(
    df: pd.DataFrame, interval: str, staling_interval: int, stale_interval: int, bug_filter: str
):
    """Reference copy of original issue_staleness.process_data."""
    df["created_at"] = pd.to_datetime(df["created_at"], utc=True)
    df["closed_at"] = pd.to_datetime(df["closed_at"], utc=True)

    if bug_filter == "bug" and "labels" in df.columns:
        df = df[df["labels"].str.contains("bug", case=False, na=False)]

    df = df.sort_values(by="created_at", axis=0, ascending=True)

    earliest = df["created_at"].min()
    latest = max(df["created_at"].max(), df["closed_at"].max())
    dates = pd.date_range(start=earliest, end=latest, freq=interval, inclusive="both")
    df_status = dates.to_frame(index=False, name="Date")
    df_status["New"], df_status["Staling"], df_status["Stale"] = zip(
        *df_status.apply(
            lambda row: _old_get_new_staling_stale_up_to(df, row.Date, staling_interval, stale_interval),
            axis=1,
        )
    )

    if interval == "M":
        df_status["Date"] = df_status["Date"].dt.strftime("%Y-%m")
    elif interval == "Y":
        df_status["Date"] = df_status["Date"].dt.year

    return df_status


def _make_staleness_edge_df() -> pd.DataFrame:
    """Synthetic frame with real cache '+00' timestamps, NaTs, and exact staling/stale boundary ties."""
    rows = [
        # Earliest event sets daily tick time-of-day to 12:00:00+00; stays open through all 3 states
        ("2023-12-01 12:00:00+00", None, None, "bug"),
        # Closed exactly at staling boundary (7d after creation -> closed on Dec 8 12:00:00+00)
        ("2023-12-01 12:00:00+00", "2023-12-08 12:00:00+00", "2023-12-08 12:00:00+00", "bug"),
        # Closed 1 second after staling boundary -> still open on Dec 8 (New at exact 7d tie)
        ("2023-12-01 12:00:00+00", "2023-12-08 12:00:01+00", None, "enhancement"),
        # Created 1 second before Dec 2 tick -> on Dec 9 12:00:00+00 age is 7d+1s (Staling)
        ("2023-12-02 11:59:59+00", "2024-01-10 12:00:00+00", None, "Bug, high"),
        # Closed exactly at stale boundary (30d after creation)
        ("2023-12-05 12:00:00+00", "2024-01-04 12:00:00+00", None, "bug"),
        # Closed 1 second after stale boundary -> open & Stale on exact 30d tie
        ("2023-12-05 12:00:00+00", "2024-01-04 12:00:01+00", "2024-01-04 12:00:01+00", "docs"),
        # Instantaneous close at creation -> never open
        ("2023-12-10 12:00:00+00", "2023-12-10 12:00:00+00", None, "bug"),
        # Corrupt row closed before creation -> never open
        ("2023-12-15 12:00:00+00", "2023-12-10 12:00:00+00", None, "bug"),
        # NaT created_at with null and non-null closed_at
        (None, None, None, "bug"),
        (None, "2023-12-03 00:00:00+00", None, "bug"),
        # Spans into 2025 so Y interval has multiple buckets
        ("2025-02-15 08:00:00+00", "2025-03-20 16:00:00+00", "2025-03-20 16:00:00+00", "bug"),
    ]
    return pd.DataFrame(rows, columns=["created_at", "closed_at", "merged_at", "labels"])


def _make_random_df(n: int = 250, seed: int = 77) -> pd.DataFrame:
    """Deterministic synthetic frame spanning >1 year across 2 calendar years with ~20% open rows."""
    rng = np.random.default_rng(seed)
    base = pd.Timestamp("2023-06-01 00:00:00")
    created_offsets = rng.integers(0, 400 * 86400, size=n)
    durations = rng.integers(0, 90 * 86400, size=n)
    created = base + pd.to_timedelta(created_offsets, unit="s")
    closed = created + pd.to_timedelta(durations, unit="s")

    created_str = [t.strftime("%Y-%m-%d %H:%M:%S+00") for t in created]
    closed_str = [
        None if is_open else t.strftime("%Y-%m-%d %H:%M:%S+00") for is_open, t in zip(rng.random(n) < 0.2, closed)
    ]
    merged_str = [None if (c is None or rng.random() < 0.3) else c for c in closed_str]
    labels = rng.choice(["bug", "enhancement", "bug, triage", None], size=n).tolist()
    return pd.DataFrame(
        {
            "created_at": created_str,
            "closed_at": closed_str,
            "merged_at": merged_str,
            "labels": labels,
        }
    )


def test_count_new_staling_stale_helper_directly():
    """Direct unit test of count_new_staling_stale covering boundaries, unsorted rows, NaT, and empties."""
    created = pd.to_datetime(
        [
            "2024-01-03 00:00:00+00",  # unsorted; instantaneous close -> never counted
            "2024-01-01 00:00:00+00",  # stays open: New Jan 1-2, Staling Jan 3, Stale Jan 4
            "2024-01-04 00:00:00+00",  # closed before created -> never counted
            None,  # NaT created with non-null closed -> never counted
        ],
        utc=True,
    )
    closed = pd.to_datetime(
        [
            "2024-01-03 00:00:00+00",
            None,
            "2024-01-01 00:00:00+00",
            "2024-01-02 00:00:00+00",
        ],
        utc=True,
    )
    dates = pd.date_range("2024-01-01", "2024-01-04", freq="D", tz="UTC")
    new, staling, stale = staleness_utils.count_new_staling_stale(pd.Series(created), pd.Series(closed), dates, 1, 3)
    np.testing.assert_array_equal(new, np.array([1, 1, 0, 0], dtype=np.int64))
    np.testing.assert_array_equal(staling, np.array([0, 0, 1, 0], dtype=np.int64))
    np.testing.assert_array_equal(stale, np.array([0, 0, 0, 1], dtype=np.int64))

    # Empty inputs and empty dates return zeroed int64 arrays.
    empty_s = pd.to_datetime(pd.Series([], dtype="object"), utc=True)
    for arr in staleness_utils.count_new_staling_stale(empty_s, empty_s, dates, 7, 30):
        np.testing.assert_array_equal(arr, np.zeros(4, dtype=np.int64))
    empty_dates = pd.DatetimeIndex([], tz="UTC")
    for arr in staleness_utils.count_new_staling_stale(pd.Series(created), pd.Series(closed), empty_dates, 7, 30):
        np.testing.assert_array_equal(arr, np.array([], dtype=np.int64))


def test_pr_staleness_worked_example():
    """Hand-verify New, Staling, and Stale transitions at exact day boundaries (staling=2, stale=4)."""
    df = pd.DataFrame(
        {
            "created_at": [
                "2024-01-01 00:00:00+00",  # stays open: New Jan 1-3, Staling Jan 4, Stale Jan 5-6
                "2024-01-01 00:00:00+00",  # closes on Jan 4 boundary: New Jan 1-3, closed Jan 4+
                "2024-01-05 00:00:00+00",  # closed at creation: never open
                None,  # NaT created with non-null closed: never open
            ],
            "closed_at": [
                None,
                "2024-01-04 00:00:00+00",
                "2024-01-05 00:00:00+00",
                "2024-01-02 00:00:00+00",
            ],
            "merged_at": [None, None, None, None],
        }
    )
    # Add an anchor event on Jan 6 so daily range runs Jan 1..Jan 6 (closed at creation -> 0 contribution)
    anchor = pd.DataFrame(
        {
            "created_at": ["2024-01-06 00:00:00+00"],
            "closed_at": ["2024-01-06 00:00:00+00"],
            "merged_at": [None],
        }
    )
    df = pd.concat([df, anchor], ignore_index=True)

    got = pr_staleness.process_data(df.copy(), "D", staling_interval=2, stale_interval=4)
    expected = pd.DataFrame(
        {
            "Date": pd.date_range("2024-01-01", "2024-01-06", freq="D", tz="UTC"),
            "New": [2, 2, 2, 0, 0, 0],
            "Staling": [0, 0, 0, 1, 0, 0],
            "Stale": [0, 0, 0, 0, 1, 1],
        }
    )
    pd.testing.assert_frame_equal(got, expected, check_dtype=True, check_exact=True)


@pytest.mark.parametrize("interval", ["D", "W", "M", "Y"])
@pytest.mark.parametrize("thresholds", [(7, 30), (1, 7), (7, 7)])
def test_pr_staleness_matches_reference_edge_cases(interval, thresholds):
    staling_days, stale_days = thresholds
    df = _make_staleness_edge_df()
    expected = _old_pr_staleness_process_data(df.copy(), interval, staling_days, stale_days)
    actual = pr_staleness.process_data(df.copy(), interval, staling_days, stale_days)
    pd.testing.assert_frame_equal(actual, expected, check_dtype=True, check_exact=True)


@pytest.mark.parametrize("interval", ["D", "W", "M", "Y"])
def test_pr_staleness_matches_reference_random(interval):
    df = _make_random_df(n=250, seed=303)
    expected = _old_pr_staleness_process_data(df.copy(), interval, 7, 30)
    actual = pr_staleness.process_data(df.copy(), interval, 7, 30)
    pd.testing.assert_frame_equal(actual, expected, check_dtype=True, check_exact=True)


def test_pr_staleness_all_closed_nat():
    df = pd.DataFrame(
        {
            "created_at": ["2024-01-01 00:00:00+00", "2024-02-15 00:00:00+00"],
            "closed_at": [None, None],
            "merged_at": [None, None],
        }
    )
    expected = _old_pr_staleness_process_data(df.copy(), "D", 7, 30)
    actual = pr_staleness.process_data(df.copy(), "D", 7, 30)
    pd.testing.assert_frame_equal(actual, expected, check_dtype=True, check_exact=True)


def test_pr_staleness_empty_frame_matches_reference():
    empty = pd.DataFrame(
        {
            "created_at": pd.Series(dtype="object"),
            "closed_at": pd.Series(dtype="object"),
            "merged_at": pd.Series(dtype="object"),
        }
    )
    with pytest.raises(ValueError):
        _old_pr_staleness_process_data(empty.copy(), "D", 7, 30)
    with pytest.raises(ValueError):
        pr_staleness.process_data(empty.copy(), "D", 7, 30)


@pytest.mark.parametrize("interval", ["D", "W", "M", "Y"])
@pytest.mark.parametrize("bug_filter", ["all", "bug"])
def test_issue_staleness_matches_reference_edge_cases(interval, bug_filter):
    df = _make_staleness_edge_df()
    expected = _old_issue_staleness_process_data(df.copy(), interval, 7, 30, bug_filter)
    actual = issue_staleness.process_data(df.copy(), interval, 7, 30, bug_filter)
    pd.testing.assert_frame_equal(actual, expected, check_dtype=True, check_exact=True)


@pytest.mark.parametrize("interval", ["D", "W", "M", "Y"])
def test_issue_staleness_matches_reference_random(interval):
    df = _make_random_df(n=250, seed=404)
    expected = _old_issue_staleness_process_data(df.copy(), interval, 7, 30, "all")
    actual = issue_staleness.process_data(df.copy(), interval, 7, 30, "all")
    pd.testing.assert_frame_equal(actual, expected, check_dtype=True, check_exact=True)


def test_issue_staleness_empty_frame_matches_reference():
    empty = pd.DataFrame(
        {
            "created_at": pd.Series(dtype="object"),
            "closed_at": pd.Series(dtype="object"),
            "labels": pd.Series(dtype="object"),
        }
    )
    with pytest.raises(ValueError):
        _old_issue_staleness_process_data(empty.copy(), "D", 7, 30, "all")
    with pytest.raises(ValueError):
        issue_staleness.process_data(empty.copy(), "D", 7, 30, "all")
