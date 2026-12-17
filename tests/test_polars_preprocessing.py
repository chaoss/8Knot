"""Golden-output tests for the Polars preprocessing.

Expected outputs were recorded from the previous pandas implementation (weekly new contributors, which crashed
there, is checked against Monday week starts instead).
"""

import importlib
import sys
from pathlib import Path
from unittest.mock import MagicMock

import pandas as pd
import polars as pl
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "8Knot"))
# these modules connect to databases on import; the processing functions don't need them
for name in ["app", "cache_manager.cache_facade", "queries.commits_query", "queries.contributors_query"]:
    sys.modules.setdefault(name, MagicMock())

preproc = importlib.import_module("pages.utils.preprocessing_utils")
commits_over_time = importlib.import_module("pages.contributions.visualizations.commits_over_time")
commit_domains = importlib.import_module("pages.affiliation.visualizations.commit_domains")
activity_cycle = importlib.import_module("pages.contributors.visualizations.contrib_activity_cycle")
new_contributor = importlib.import_module("pages.contributors.visualizations.new_contributor")
importance_pie = importlib.import_module("pages.contributors.visualizations.contrib_importance_pie")

# real cache formats: commit timestamps are naive text, contributor timestamps end in "+00"
COMMITS = pl.DataFrame(
    [
        ("h1", "a@Org.io", "2024-01-01 09:15:00", "2024-01-01 09:15:00"),  # same time: counted once
        ("h2", "b@org.io", "2024-01-01 09:20:00", "2024-01-01 09:59:00"),  # same hour: counted once
        ("h3", "c@CORP.com", "2024-01-03 14:00:00", "2024-01-04 08:00:00"),
        ("h3", "c@corp.com", "2024-01-03 14:00:00", "2024-01-03 15:00:00"),  # duplicate hash
        ("h4", "multi@foo@Ex.com", "2024-02-10 23:30:00", "2024-02-11 00:10:00"),
        ("h5", "no-at-sign", "2024-02-11 07:00:00", "2024-02-11 07:30:00"),
        ("h6", "user@", "2024-03-05 18:45:00", "2024-03-06 18:45:00"),  # empty domain
        ("h7", "d@org.io", "2025-06-01 12:00:00", "2025-06-01 13:00:00"),
    ],
    schema=["commit_hash", "author_email", "author_timestamp", "committer_timestamp"],
    orient="row",
).with_columns(pl.col("author_timestamp").str.slice(0, 10).alias("author_date"))

CONTRIBUTORS = pl.DataFrame(
    [
        ("c1", "2023-12-30 10:00:00+00", "commit"),
        ("c1", "2024-01-02 11:00:00+00", "pull_request_open"),
        ("c2", "2024-01-01 08:00:00+00", "commit"),
        ("c2", "2024-01-08 09:00:00+00", "commit"),
        ("c3", "2024-01-09 10:00:00+00", "pull_request_open"),
        (None, "2024-02-01 12:00:00+00", "commit"),
        ("c4", "2024-02-15 13:00:00+00", "unknown_action"),
        ("c5", "2024-03-01 14:00:00+00", "commit"),
        ("c3", "2024-03-02 15:00:00+00", "commit"),
    ],
    schema=["cntrb_id", "created_at", "action"],
    orient="row",
)
NAMED = preproc.contributors_df_action_naming_pl(CONTRIBUTORS)


def dates(*values):
    return pd.to_datetime(list(values)).astype("datetime64[ns]")


def frame(columns, *rows):
    return pd.DataFrame(list(rows), columns=columns)


def test_action_naming():
    actions = ["Commit", "PR Opened", "Commit", "Commit", "PR Opened", "Commit", "unknown_action", "Commit", "Commit"]
    assert NAMED["Action"].to_list() == actions
    assert NAMED["cntrb_id"][5] == "None"


@pytest.mark.parametrize(
    "interval, expected_dates, counts",
    [
        ("D", ["2024-01-01", "2024-01-03", "2024-02-10", "2024-02-11", "2024-03-05", "2025-06-01"], [2, 1, 1, 1, 1, 1]),
        ("W", ["2024-01-01", "2024-02-05", "2024-03-04", "2025-05-26"], [3, 2, 1, 1]),
        ("M", ["2024-01-01", "2024-02-01", "2024-03-01", "2025-06-01"], [3, 2, 1, 1]),
        ("Y", ["2024-01-01", "2025-01-01"], [6, 1]),
    ],
)
def test_commits_over_time(interval, expected_dates, counts):
    expected = pd.DataFrame({"Date": dates(*expected_dates), "commit_hash": counts})
    pd.testing.assert_frame_equal(commits_over_time.process_data(COMMITS, interval).to_pandas(), expected)


@pytest.mark.parametrize(
    "num, start, end, rows",
    [
        (1, None, None, [("org.io", 3), ("Other", 2), ("corp.com", 2)]),
        (0, "2024-01-02", "2024-03-05 18:45:00", [("corp.com", 2), ("", 1), ("ex.com", 1)]),  # end bound inclusive
    ],
)
def test_commit_domains(num, start, end, rows):
    expected = frame(["domains", "occurrences"], *rows)
    pd.testing.assert_frame_equal(commit_domains.process_data(COMMITS, num, start, end).to_pandas(), expected)


@pytest.mark.parametrize(
    "interval, index, counts",
    [
        (
            "H",
            pd.Index([0, 7, 8, 9, 12, 13, 14, 15, 18, 23], dtype="int8", name="Hour"),
            [1, 1, 1, 2, 1, 1, 2, 1, 2, 1],
        ),
        (
            "D",
            pd.Index(["Monday", "Saturday", "Sunday", "Thursday", "Tuesday", "Wednesday"], name="Weekday"),
            [2, 1, 4, 1, 1, 4],
        ),
    ],
)
def test_activity_cycle(interval, index, counts):
    expected = pd.Series(counts, index=index, name=index.name)
    result = activity_cycle.to_figure_series(activity_cycle.process_data(COMMITS, interval))
    pd.testing.assert_series_equal(result, expected)


@pytest.mark.parametrize(
    "interval, expected_dates, counts",
    [
        ("D", dates("2023-12-30", "2024-01-01", "2024-01-09", "2024-02-01", "2024-02-15", "2024-03-01"), [1] * 6),
        ("W", dates("2023-12-25", "2024-01-01", "2024-01-08", "2024-01-29", "2024-02-12", "2024-02-26"), [1] * 6),
        ("M", ["2023-12", "2024-01", "2024-02", "2024-03"], [1, 2, 2, 1]),
        ("Y", pd.Series([2023, 2024], dtype="int32"), [1, 5]),
    ],
)
def test_new_contributor(interval, expected_dates, counts):
    expected = pd.DataFrame({"Date": expected_dates, "contribs": counts})
    pd.testing.assert_frame_equal(new_contributor.process_data(NAMED, interval).to_pandas(), expected)


@pytest.mark.parametrize(
    "start, rows",
    [
        (None, [("c2", 2), ("None", 1), ("Other", 3)]),  # ties at the cut broken by cntrb_id
        ("2024-01-08 09:00:00", [("None", 1), ("c2", 1), ("Other", 2)]),  # start bound inclusive
    ],
)
def test_importance_pie(start, rows):
    expected = frame(["cntrb_id", "Commit"], *rows)
    pd.testing.assert_frame_equal(importance_pie.process_data(NAMED, "Commit", 2, start, None).to_pandas(), expected)
