import importlib
import sys
from types import ModuleType
from unittest.mock import patch

import numpy as np
import pandas as pd
import pytest

from pages.utils.assignment_utils import aggregate_assignment_counts, contributor_assignment_counts


def _load_viz(module_name, query_module, query_name):
    app = ModuleType("app")
    app.bots_list = []
    cache_manager = ModuleType("cache_manager")
    cache_manager.__path__ = []
    cache_facade = ModuleType("cache_manager.cache_facade")
    cache_manager.cache_facade = cache_facade
    queries = ModuleType("queries")
    queries.__path__ = []
    query = ModuleType(query_module)

    def query_function():
        pass

    query_function.__name__ = query_name
    setattr(query, query_name, query_function)
    setattr(queries, query_module.rsplit(".", 1)[-1], query)
    job_utils = ModuleType("pages.utils.job_utils")
    job_utils.nodata_graph = {}
    job_utils.POLL_INTERVAL_MS = 1000
    graph_utils = ModuleType("pages.utils.graph_utils")
    graph_utils.baby_blue = list(range(10))
    graph_utils.get_graph_time_values = lambda interval: (None, None, None, None)
    components = ModuleType("components")
    components.__path__ = []
    visualization = ModuleType("components.visualization")
    visualization.VisualizationAIO = lambda *args, **kwargs: object()
    components.visualization = visualization
    stubs = {
        "app": app,
        "cache_manager": cache_manager,
        "cache_manager.cache_facade": cache_facade,
        "queries": queries,
        query_module: query,
        "pages.utils.job_utils": job_utils,
        "pages.utils.graph_utils": graph_utils,
        "components": components,
        "components.visualization": visualization,
    }
    with patch.dict(sys.modules, stubs):
        return importlib.import_module(f"pages.contributions.visualizations.{module_name}")


pr_assignment = _load_viz("pr_assignment", "queries.pr_assignee_query", "pr_assignee_query")
issue_assignment = _load_viz("issue_assignment", "queries.issue_assignee_query", "issue_assignee_query")
cntrb_pr_assignment = _load_viz("cntrb_pr_assignment", "queries.pr_assignee_query", "pr_assignee_query")
cntrib_issue_assignment = _load_viz("cntrib_issue_assignment", "queries.issue_assignee_query", "issue_assignee_query")

MODULES = [
    (pr_assignment, "pull_request_id", False),
    (issue_assignment, "issue_id", False),
    (cntrb_pr_assignment, "pull_request_id", True),
    (cntrib_issue_assignment, "issue_id", True),
]


def _old_assignment(df, start_date, end_date, item_column, contrib=None):
    if contrib is not None:
        df = df[df["assignee"] == contrib]
    df_created = df[df["created_at"] <= end_date]
    df_in_range = df_created[(df_created["closed_at"] > start_date) | df_created["closed_at"].isnull()]
    assigned = df_in_range[
        (df_in_range["assignment_action"] == "assigned") & (df_in_range["assign_date"] <= end_date)
    ].shape[0]
    unassigned = df_in_range[
        (df_in_range["assignment_action"] == "unassigned") & (df_in_range["assign_date"] <= end_date)
    ].shape[0]
    value = assigned - unassigned
    if contrib is not None:
        return max(value, 0)
    return value, df_in_range[item_column].nunique() - value


def _old_process_data(df, interval, item_column, contributor, assign_req=2, start_date=None, end_date=None):
    for column in ("created_at", "closed_at", "assign_date"):
        df[column] = pd.to_datetime(df[column], utc=True)
    df = df.sort_values(by="created_at", axis=0, ascending=True)
    if contributor:
        df = df[~df.assignment_action.isnull()]
        df_contrib = df[df["assignment_action"] == "assigned"]
        df_contrib = df_contrib["assignee"].value_counts().to_frame().reset_index()
        contributors = df_contrib["assignee"][df_contrib["count"] >= assign_req].to_list()
        if start_date is not None:
            df = df[df.created_at >= start_date]
        if end_date is not None:
            df = df[df.created_at <= end_date]
        df = df.loc[df["assignee"].isin(contributors)]
        if df.empty:
            return pd.DataFrame()
    earliest = df["created_at"].min()
    latest = max(df["created_at"].max(), df["closed_at"].max())
    dates = pd.date_range(start=earliest, end=latest, freq=interval, inclusive="both")
    result = dates.to_frame(index=False, name="start_date")
    offset = {"D": {"days": 1}, "W": {"weeks": 1}, "M": {"months": 1}}.get(interval, {"years": 1})
    result["end_date"] = result.start_date + pd.DateOffset(**offset)
    if contributor:
        for contrib in contributors:
            result[contrib] = result.apply(
                lambda row: _old_assignment(df, row.start_date, row.end_date, item_column, contrib), axis=1
            )
    else:
        result["Assigned"], result["Unassigned"] = zip(
            *result.apply(lambda row: _old_assignment(df, row.start_date, row.end_date, item_column), axis=1)
        )
    if interval == "M":
        result["start_date"] = result["start_date"].dt.strftime("%Y-%m")
    elif interval == "Y":
        result["start_date"] = result["start_date"].dt.year
    return result


def _assignment_frame(item_column):
    rows = [
        (1, "alice", "assigned", "2020-01-01 00:00:00+00", "2020-01-20 00:00:00+00", "2020-01-02 00:00:00+00"),
        (1, "alice", "assigned", "2020-01-01 00:00:00+00", "2020-01-20 00:00:00+00", "2020-01-03 00:00:00+00"),
        (1, "alice", "unassigned", "2020-01-01 00:00:00+00", "2020-01-20 00:00:00+00", "2020-01-04 00:00:00+00"),
        (1, "alice", "assigned", "2020-01-01 00:00:00+00", "2020-01-20 00:00:00+00", "2020-01-05 00:00:00+00"),
        (2, "bob", "unassigned", "2020-01-01 00:00:00+00", "2020-01-10 00:00:00+00", "2020-01-02 00:00:00+00"),
        (2, "bob", "assigned", "2020-01-01 00:00:00+00", "2020-01-10 00:00:00+00", "2020-01-03 00:00:00+00"),
        (2, "bob", "unassigned", "2020-01-01 00:00:00+00", "2020-01-10 00:00:00+00", "2020-01-04 00:00:00+00"),
        (3, "alice", "assigned", "2020-01-31 00:00:00+00", None, "2020-02-01 00:00:00+00"),
        (3, "alice", "unassigned", "2020-01-31 00:00:00+00", None, None),
        (4, "carol", "assigned", "2020-01-01 00:00:00+00", "2020-01-01 00:00:00+00", "2020-01-01 00:00:00+00"),
        (5, "bob", "assigned", "2020-01-02 00:00:00+00", "2020-01-15 00:00:00+00", "2020-01-15 00:00:00+00"),
        (6, "carol", "assigned", "2021-02-01 00:00:00+00", None, "2021-02-01 00:00:00+00"),
    ]
    return pd.DataFrame(
        rows, columns=[item_column, "assignee", "assignment_action", "created_at", "closed_at", "assign_date"]
    )


@pytest.mark.parametrize("module,item_column,contributor", MODULES)
@pytest.mark.parametrize("interval", ["D", "W", "M", "Y"])
def test_assignment_counts_match_old_algorithm(module, item_column, contributor, interval):
    df = _assignment_frame(item_column)
    expected = _old_process_data(df.copy(deep=True), interval, item_column, contributor)
    args = (interval, 2, None, None) if contributor else (interval,)
    actual = module.process_data(df.copy(deep=True), *args)
    pd.testing.assert_frame_equal(actual, expected)


@pytest.mark.parametrize(
    "module,item_column", [(cntrb_pr_assignment, "pull_request_id"), (cntrib_issue_assignment, "issue_id")]
)
def test_contributor_date_window_matches_old_algorithm(module, item_column):
    df = _assignment_frame(item_column)
    args = ("D", 2, "2020-01-02", "2020-02-01")
    expected = _old_process_data(df.copy(deep=True), "D", item_column, True, 2, "2020-01-02", "2020-02-01")
    actual = module.process_data(df.copy(deep=True), *args)
    pd.testing.assert_frame_equal(actual, expected)


@pytest.mark.parametrize("module,item_column,contributor", MODULES)
def test_empty_assignment_frame_matches_old_algorithm(module, item_column, contributor):
    df = _assignment_frame(item_column).iloc[0:0]
    args = ("W", 2, None, None) if contributor else ("W",)
    if contributor:
        expected = _old_process_data(df.copy(deep=True), "W", item_column, True)
        actual = module.process_data(df.copy(deep=True), *args)
        pd.testing.assert_frame_equal(actual, expected)
    else:
        with pytest.raises(ValueError) as expected:
            _old_process_data(df.copy(deep=True), "W", item_column, False)
        with pytest.raises(ValueError) as actual:
            module.process_data(df.copy(deep=True), *args)
        assert str(actual.value) == str(expected.value)


def _helper_inputs():
    df = _assignment_frame("pull_request_id")
    for column in ("created_at", "closed_at", "assign_date"):
        df[column] = pd.to_datetime(df[column], utc=True)
    dates = pd.date_range("2020-01-01", "2020-01-20", freq="D", tz="UTC")
    df_assign = dates.to_frame(index=False, name="start_date")
    df_assign["end_date"] = df_assign.start_date + pd.DateOffset(days=1)
    return df, df_assign


def test_aggregate_assignment_helper():
    df, df_assign = _helper_inputs()
    open_counts, assigned_counts = aggregate_assignment_counts(df, df_assign, "pull_request_id")
    expected = [_old_assignment(df, row.start_date, row.end_date, "pull_request_id") for row in df_assign.itertuples()]
    np.testing.assert_array_equal(assigned_counts, [value[0] for value in expected])
    np.testing.assert_array_equal(open_counts, [value[0] + value[1] for value in expected])


def test_contributor_assignment_helper():
    df, df_assign = _helper_inputs()
    contributors = ["alice", "bob"]
    df = df[df["assignee"].isin(contributors)]
    counts = contributor_assignment_counts(df, df_assign, contributors)
    expected = [
        [
            _old_assignment(df, row.start_date, row.end_date, "pull_request_id", contrib)
            for row in df_assign.itertuples()
        ]
        for contrib in contributors
    ]
    np.testing.assert_array_equal(counts, expected)
