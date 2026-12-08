"""Golden equivalence tests for vectorized open-count processing in pr_over_time and issues_over_time."""

import importlib
import sys
import types
from unittest.mock import patch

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
    # Drop query modules imported against our stubbed app so DB tests import the real ones cleanly.
    for name in list(sys.modules):
        if name not in pre_existing and name.startswith("queries."):
            del sys.modules[name]
    return mod


from pages.utils.preprocessing_utils import open_counts

pr_over_time = _import_viz("pages.contributions.visualizations.pr_over_time")
issues_over_time = _import_viz("pages.contributions.visualizations.issues_over_time")


def _old_get_open(df: pd.DataFrame, date) -> int:
    """Reference copy of the original per-day get_open loop body."""
    df_created = df[df["created_at"] <= date]
    df_open = df_created[df_created["closed_at"] > date]
    df_open = pd.concat([df_open, df_created[df_created.closed_at.isnull()]])
    return df_open.shape[0]


def _old_pr_process_data(df: pd.DataFrame, interval: str):
    """Reference copy of original pr_over_time.process_data."""
    df["created_at"] = pd.to_datetime(df["created_at"], utc=True)
    df["merged_at"] = pd.to_datetime(df["merged_at"], utc=True)
    df["closed_at"] = pd.to_datetime(df["closed_at"], utc=True)
    df = df.sort_values(by="created_at", axis=0, ascending=True)

    period_slice = 10 if interval == "W" else None

    created_range = df["created_at"].dt.to_period(interval).value_counts().sort_index()
    df_created = created_range.to_frame().reset_index().rename(columns={"created_at": "Date", "count": "created_at"})
    df_created["Date"] = pd.to_datetime(df_created["Date"].astype(str).str[:period_slice])

    merged_range = pd.to_datetime(df["merged_at"]).dt.to_period(interval).value_counts().sort_index()
    df_merged = merged_range.to_frame().reset_index().rename(columns={"merged_at": "Date", "count": "merged_at"})
    df_merged["Date"] = pd.to_datetime(df_merged["Date"].astype(str).str[:period_slice])

    closed_range = pd.to_datetime(df["closed_at"]).dt.to_period(interval).value_counts().sort_index()
    df_closed = closed_range.to_frame().reset_index().rename(columns={"closed_at": "Date", "count": "closed_at"})
    df_closed["Date"] = pd.to_datetime(df_closed["Date"].astype(str).str[:period_slice])

    df_closed_merged = pd.merge(df_merged, df_closed, on="Date", how="outer")

    if interval == "M":
        df_created["Date"] = df_created["Date"].dt.strftime("%Y-%m-01")
        df_closed_merged["Date"] = df_closed_merged["Date"].dt.strftime("%Y-%m-01")
    elif interval == "Y":
        df_created["Date"] = df_created["Date"].dt.strftime("%Y-01-01")
        df_closed_merged["Date"] = df_closed_merged["Date"].dt.strftime("%Y-01-01")

    df_closed_merged["closed_at"] = df_closed_merged["closed_at"] - df_closed_merged["merged_at"]

    earliest = df["created_at"].min()
    latest = max(df["created_at"].max(), df["closed_at"].max())
    dates = pd.date_range(start=earliest, end=latest, freq="D", inclusive="both")
    df_open = dates.to_frame(index=False, name="Date")
    df_open["Open"] = df_open.apply(lambda row: _old_get_open(df, row.Date), axis=1)
    df_open["Date"] = df_open["Date"].dt.strftime("%Y-%m-%d")

    return df_created, df_closed_merged, df_open


def _old_issues_process_data(df: pd.DataFrame, interval: str, start_date, end_date, label_filter: str):
    """Reference copy of original issues_over_time.process_data."""
    df["created_at"] = pd.to_datetime(df["created_at"], utc=False)
    df["closed_at"] = pd.to_datetime(df["closed_at"], utc=False)

    if label_filter == "bug" and "labels" in df.columns:
        df = df[df["labels"].str.contains("bug", case=False, na=False)]

    df = df.sort_values(by="created_at", axis=0, ascending=True)

    period_slice = 10 if interval == "W" else None

    created_range = pd.to_datetime(df["created_at"]).dt.to_period(interval).value_counts().sort_index()
    df_created = created_range.to_frame().reset_index().rename(columns={"created_at": "Date", "count": "created_at"})
    df_created["Date"] = pd.to_datetime(df_created["Date"].astype(str).str[:period_slice])

    closed_range = pd.to_datetime(df["closed_at"]).dt.to_period(interval).value_counts().sort_index()
    df_closed = closed_range.to_frame().reset_index().rename(columns={"closed_at": "Date", "count": "closed_at"})
    df_closed["Date"] = pd.to_datetime(df_closed["Date"].astype(str).str[:period_slice])

    earliest = df["created_at"].min()
    latest = max(df["created_at"].max(), df["closed_at"].max())

    if start_date is not None:
        df_created = df_created[df_created.Date >= start_date]
        df_closed = df_closed[df_closed.Date >= start_date]
        earliest = start_date
    if end_date is not None:
        df_created = df_created[df_created.Date <= end_date]
        df_closed = df_closed[df_closed.Date <= end_date]
        latest = end_date

    dates = pd.date_range(start=earliest, end=latest, freq="D", inclusive="both")
    df_open = dates.to_frame(index=False, name="Date")
    df_open["Open"] = df_open.apply(lambda row: _old_get_open(df, row.Date), axis=1)

    if interval == "M":
        df_created["Date"] = df_created["Date"].dt.strftime("%Y-%m-01")
        df_closed["Date"] = df_closed["Date"].dt.strftime("%Y-%m-01")
    elif interval == "Y":
        df_created["Date"] = df_created["Date"].dt.strftime("%Y-01-01")
        df_closed["Date"] = df_closed["Date"].dt.strftime("%Y-01-01")

    df_open["Date"] = df_open["Date"].dt.strftime("%Y-%m-%d")

    return df_created, df_closed, df_open


def _make_pr_edge_df() -> pd.DataFrame:
    """Synthetic PR frame using the real cache string format with NaT and boundary-day ties."""
    rows = [
        # Earliest event sets the daily grid time-of-day to 12:00:00+00
        ("2024-01-01 12:00:00+00", "2024-01-05 12:00:00+00", "2024-01-05 12:00:00+00"),
        # Closed exactly on a grid tick (2024-01-03 12:00:00+00) -> open on Jan 1-2, closed on Jan 3
        ("2024-01-01 12:00:00+00", "2024-01-03 12:00:00+00", None),
        # Closed 1 second after a grid tick -> still open on Jan 3, closed on Jan 4
        ("2024-01-02 12:00:00+00", "2024-01-03 12:00:01+00", "2024-01-03 12:00:01+00"),
        # Instantaneous open+close at exact grid tick -> never open
        ("2024-01-04 12:00:00+00", "2024-01-04 12:00:00+00", None),
        # Corrupt row closed before creation -> never open
        ("2024-01-06 12:00:00+00", "2024-01-02 12:00:00+00", None),
        # Still open (closed_at is NaT)
        ("2024-01-03 06:00:00+00", None, None),
        # NaT created_at with null closed_at
        (None, None, None),
        # NaT created_at with non-null closed_at (must not subtract from open count)
        (None, "2024-01-02 00:00:00+00", None),
        # Multi-year span for M/W/Y intervals
        ("2025-03-15 18:30:00+00", "2025-04-02 09:15:00+00", "2025-04-02 09:15:00+00"),
    ]
    return pd.DataFrame(rows, columns=["created_at", "closed_at", "merged_at"])


def _make_issues_edge_df(tz_suffix: str = "+00") -> pd.DataFrame:
    """Synthetic issues frame with labels, NaTs, boundary ties, and configurable TZ suffix."""

    def ts(val):
        return None if val is None else f"{val}{tz_suffix}"

    rows = [
        (ts("2024-01-01 12:00:00"), ts("2024-01-05 12:00:00"), "bug, high"),
        (ts("2024-01-01 12:00:00"), ts("2024-01-03 12:00:00"), "enhancement"),
        (ts("2024-01-02 12:00:00"), ts("2024-01-03 12:00:01"), "Bug"),
        (ts("2024-01-04 12:00:00"), ts("2024-01-04 12:00:00"), "bug"),
        (ts("2024-01-06 12:00:00"), ts("2024-01-02 12:00:00"), "bug"),
        (ts("2024-01-03 06:00:00"), None, None),
        (None, None, "bug"),
        (None, ts("2024-01-02 00:00:00"), "bug"),
        (ts("2025-03-15 18:30:00"), ts("2025-04-02 09:15:00"), "docs"),
    ]
    return pd.DataFrame(rows, columns=["created_at", "closed_at", "labels"])


def _make_random_df(n: int = 250, seed: int = 42, tz_suffix: str = "+00") -> pd.DataFrame:
    """Generate a deterministic synthetic frame spanning >1 year across 2 calendar years with ~20% open rows."""
    rng = np.random.default_rng(seed)
    base = pd.Timestamp("2023-06-01 00:00:00")
    created_offsets = rng.integers(0, 400 * 86400, size=n)
    durations = rng.integers(0, 90 * 86400, size=n)
    created = base + pd.to_timedelta(created_offsets, unit="s")
    closed = created + pd.to_timedelta(durations, unit="s")

    created_str = [t.strftime(f"%Y-%m-%d %H:%M:%S{tz_suffix}") for t in created]
    closed_str = [
        None if is_open else t.strftime(f"%Y-%m-%d %H:%M:%S{tz_suffix}")
        for is_open, t in zip(rng.random(n) < 0.2, closed)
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


def test_open_counts_helper_directly():
    """Direct unit test of open_counts covering ties, unsorted rows, NaT, closed<created, and empties."""
    created = pd.to_datetime(
        [
            "2024-01-03 00:00:00+00",  # unsorted; instantaneous close -> never open
            "2024-01-01 00:00:00+00",  # open Jan 1..2; closed on Jan 3 boundary
            "2024-01-02 00:00:00+00",  # still open (NaT closed)
            "2024-01-04 00:00:00+00",  # closed before created -> never open
            None,  # NaT created with non-null closed -> never open, must not subtract
        ],
        utc=True,
    )
    closed = pd.to_datetime(
        [
            "2024-01-03 00:00:00+00",
            "2024-01-03 00:00:00+00",
            None,
            "2024-01-01 12:00:00+00",
            "2024-01-01 00:00:00+00",
        ],
        utc=True,
    )
    dates = pd.date_range("2024-01-01", "2024-01-04", freq="D", tz="UTC")
    got = open_counts(pd.Series(created), pd.Series(closed), dates)
    np.testing.assert_array_equal(got, np.array([1, 2, 1, 1], dtype=np.int64))
    assert got.dtype == np.int64

    # Empty inputs and empty dates return zeroed int64 arrays of matching length.
    empty_s = pd.to_datetime(pd.Series([], dtype="object"), utc=True)
    np.testing.assert_array_equal(open_counts(empty_s, empty_s, dates), np.zeros(4, dtype=np.int64))
    empty_dates = pd.DatetimeIndex([], tz="UTC")
    np.testing.assert_array_equal(
        open_counts(pd.Series(created), pd.Series(closed), empty_dates),
        np.array([], dtype=np.int64),
    )


def test_pr_over_time_worked_example():
    """Verify exact open counts by hand on boundary ties, NaTs, and still-open PRs."""
    df = pd.DataFrame(
        {
            "created_at": [
                "2024-01-01 00:00:00+00",  # open Jan 1, Jan 2; closed on Jan 3 boundary
                "2024-01-02 00:00:00+00",  # open Jan 2..Jan 4 (still open)
                "2024-01-03 00:00:00+00",  # closed at exact creation timestamp -> never open
                None,  # NaT created with valid closed -> never open, must not subtract
            ],
            "closed_at": [
                "2024-01-03 00:00:00+00",
                None,
                "2024-01-03 00:00:00+00",
                "2024-01-02 00:00:00+00",
            ],
            "merged_at": [None, None, None, None],
        }
    )
    _, _, df_open = pr_over_time.process_data(df.copy(), "D")
    expected = pd.DataFrame(
        {
            "Date": ["2024-01-01", "2024-01-02", "2024-01-03"],
            "Open": [1, 2, 1],
        }
    )
    pd.testing.assert_frame_equal(df_open, expected, check_dtype=True, check_exact=True)


@pytest.mark.parametrize("interval", ["D", "W", "M", "Y"])
def test_pr_over_time_matches_reference_edge_cases(interval):
    df = _make_pr_edge_df()
    expected = _old_pr_process_data(df.copy(), interval)
    actual = pr_over_time.process_data(df.copy(), interval)
    for got, want in zip(actual, expected):
        pd.testing.assert_frame_equal(got, want, check_dtype=True, check_exact=True)


@pytest.mark.parametrize("interval", ["D", "W", "M", "Y"])
def test_pr_over_time_matches_reference_random(interval):
    df = _make_random_df(n=400, seed=101, tz_suffix="+00")
    expected = _old_pr_process_data(df.copy(), interval)
    actual = pr_over_time.process_data(df.copy(), interval)
    for got, want in zip(actual, expected):
        pd.testing.assert_frame_equal(got, want, check_dtype=True, check_exact=True)


def test_pr_over_time_all_closed_nat():
    """All PRs still open (every closed_at is NaT)."""
    df = pd.DataFrame(
        {
            "created_at": ["2024-01-01 00:00:00+00", "2024-01-03 00:00:00+00"],
            "closed_at": [None, None],
            "merged_at": [None, None],
        }
    )
    expected = _old_pr_process_data(df.copy(), "D")
    actual = pr_over_time.process_data(df.copy(), "D")
    for got, want in zip(actual, expected):
        pd.testing.assert_frame_equal(got, want, check_dtype=True, check_exact=True)


def test_pr_over_time_empty_frame_matches_reference():
    empty = pd.DataFrame(
        {
            "created_at": pd.Series(dtype="object"),
            "closed_at": pd.Series(dtype="object"),
            "merged_at": pd.Series(dtype="object"),
        }
    )
    with pytest.raises(ValueError):
        _old_pr_process_data(empty.copy(), "D")
    with pytest.raises(ValueError):
        pr_over_time.process_data(empty.copy(), "D")


@pytest.mark.parametrize("interval", ["D", "W", "M", "Y"])
@pytest.mark.parametrize("label_filter", ["all", "bug"])
def test_issues_over_time_matches_reference_utc_strings(interval, label_filter):
    df = _make_issues_edge_df(tz_suffix="+00")
    expected = _old_issues_process_data(df.copy(), interval, None, None, label_filter)
    actual = issues_over_time.process_data(df.copy(), interval, None, None, label_filter)
    for got, want in zip(actual, expected):
        pd.testing.assert_frame_equal(got, want, check_dtype=True, check_exact=True)


@pytest.mark.parametrize("interval", ["D", "W", "M", "Y"])
@pytest.mark.parametrize(
    "start_date,end_date",
    [
        (None, None),
        ("2024-01-02", None),
        (None, "2024-01-05"),
        ("2024-01-02", "2024-01-05"),
    ],
)
def test_issues_over_time_matches_reference_date_bounds(interval, start_date, end_date):
    df = _make_issues_edge_df(tz_suffix="")
    expected = _old_issues_process_data(df.copy(), interval, start_date, end_date, "all")
    actual = issues_over_time.process_data(df.copy(), interval, start_date, end_date, "all")
    for got, want in zip(actual, expected):
        pd.testing.assert_frame_equal(got, want, check_dtype=True, check_exact=True)


@pytest.mark.parametrize("interval", ["D", "W", "M", "Y"])
def test_issues_over_time_matches_reference_random(interval):
    df = _make_random_df(n=400, seed=202, tz_suffix="+00")
    expected = _old_issues_process_data(df.copy(), interval, None, None, "all")
    actual = issues_over_time.process_data(df.copy(), interval, None, None, "all")
    for got, want in zip(actual, expected):
        pd.testing.assert_frame_equal(got, want, check_dtype=True, check_exact=True)


def test_issues_over_time_empty_frame_with_date_bounds():
    """Empty frame (or bug filter dropping all rows) with explicit start/end dates produces 0 open."""
    empty = pd.DataFrame(
        {
            "created_at": pd.Series(dtype="object"),
            "closed_at": pd.Series(dtype="object"),
            "labels": pd.Series(dtype="object"),
        }
    )
    expected = _old_issues_process_data(empty.copy(), "D", "2024-01-01", "2024-01-04", "all")
    actual = issues_over_time.process_data(empty.copy(), "D", "2024-01-01", "2024-01-04", "all")
    for got, want in zip(actual, expected):
        pd.testing.assert_frame_equal(got, want, check_dtype=True, check_exact=True)
    assert actual[2]["Open"].tolist() == [0, 0, 0, 0]
