import importlib
import sys
from types import ModuleType
from unittest.mock import patch

import pandas as pd
import pytest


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


pr_first_response = _load_viz("pr_first_response", "queries.pr_response_query", "pr_response_query")
pr_review_response = _load_viz("pr_review_response", "queries.pr_response_query", "pr_response_query")


def _old_first_response(df, date, num_days):
    df_created = df[df["pr_created_at"] <= date]
    df_open = df_created[df_created["pr_closed_at"] > date]
    df_open = pd.concat([df_open, df_created[df_created.pr_closed_at.isnull()]])
    df_open["response_by"] = df_open["pr_created_at"] + pd.DateOffset(days=num_days)
    df_response = df_open[df_open["msg_timestamp"] < df_open["response_by"]]
    return df_open.shape[0], df_response.shape[0]


def _old_review_response(df, date, num_days):
    df_created = df[df["pr_created_at"] <= date]
    df_open_at_date = df_created[df_created["pr_closed_at"] > date]
    df_open_at_date = pd.concat([df_open_at_date, df_created[df_created.pr_closed_at.isnull()]])
    num_open = df_open_at_date.shape[0]
    df_response = df_open_at_date[df_open_at_date["msg_timestamp"].notnull()]
    if len(df_response.index) == 0:
        return num_open, 0
    df_messages_in_range = df_open_at_date[df_open_at_date["msg_timestamp"] < date]
    df_messages_in_range = df_messages_in_range.sort_values(by="msg_timestamp", axis=0, ascending=True)
    before_date_by_num_days = date - pd.DateOffset(days=num_days)
    df_responded_to_by_deadline = df_messages_in_range[
        (df_messages_in_range["msg_timestamp"] > before_date_by_num_days)
        | (df_messages_in_range["msg_cntrb_id"] != df_messages_in_range["cntrb_id"])
    ]
    return num_open, df_responded_to_by_deadline.shape[0]


def _old_process_data(df, num_days, review):
    for column in ("msg_timestamp", "pr_created_at", "pr_closed_at"):
        df[column] = pd.to_datetime(df[column], utc=True)
    if not review:
        df = df[df["cntrb_id"] != df["msg_cntrb_id"]]
    df = df.sort_values(by="msg_timestamp", axis=0, ascending=True)
    df = df.drop_duplicates(subset="pull_request_id", keep="last" if review else "first")
    earliest = df["pr_created_at"].min()
    latest = max(df["pr_created_at"].max(), df["pr_closed_at"].max())
    dates = pd.date_range(start=earliest, end=latest, freq="D", inclusive="both")
    result = dates.to_frame(index=False, name="Date")
    helper = _old_review_response if review else _old_first_response
    result["Open"], result["Response"] = zip(*result.apply(lambda row: helper(df, row.Date, num_days), axis=1))
    result["Date"] = result["Date"].dt.strftime("%Y-%m-%d")
    return result


def _response_frame():
    rows = [
        (
            1,
            "creator-1",
            "other-1",
            "2020-01-01 00:00:00+00",
            "2020-01-20 00:00:00+00",
            "2020-01-10 00:00:00+00",
        ),
        (
            1,
            "creator-1",
            "other-1",
            "2020-01-01 00:00:00+00",
            "2020-01-20 00:00:00+00",
            "2020-01-01 12:00:00+00",
        ),
        (
            2,
            "creator-2",
            "creator-2",
            "2020-01-01 00:00:00+00",
            "2020-01-10 00:00:00+00",
            "2020-01-03 00:00:00+00",
        ),
        (
            2,
            "creator-2",
            "other-2",
            "2020-01-01 00:00:00+00",
            "2020-01-10 00:00:00+00",
            "2020-01-02 00:00:00+00",
        ),
        (
            3,
            "creator-3",
            "other-3",
            "2020-01-02 00:00:00+00",
            "2020-01-05 00:00:00+00",
            "2020-01-04 00:00:00+00",
        ),
        (
            4,
            "creator-4",
            "other-4",
            "2020-01-02 00:00:00+00",
            "2020-01-05 00:00:00+00",
            "2020-01-03 23:59:59+00",
        ),
        (5, "creator-5", None, "2020-01-03 00:00:00+00", None, None),
        (
            6,
            "creator-6",
            "other-6",
            "2020-01-06 00:00:00+00",
            "2020-01-07 00:00:00+00",
            "2020-01-07 00:00:00+00",
        ),
    ]
    return pd.DataFrame(
        rows,
        columns=[
            "pull_request_id",
            "cntrb_id",
            "msg_cntrb_id",
            "pr_created_at",
            "pr_closed_at",
            "msg_timestamp",
        ],
    )


@pytest.mark.parametrize("module,review", [(pr_first_response, False), (pr_review_response, True)])
@pytest.mark.parametrize("num_days", [1, 2, 7, 120])
def test_response_counts_match_old_algorithm(module, review, num_days):
    df = _response_frame()
    expected = _old_process_data(df.copy(deep=True), num_days, review)
    actual = module.process_data(df.copy(deep=True), num_days)
    pd.testing.assert_frame_equal(actual, expected)


@pytest.mark.parametrize("module,review", [(pr_first_response, False), (pr_review_response, True)])
def test_empty_response_frame_matches_old_algorithm(module, review):
    df = _response_frame().iloc[0:0]
    with pytest.raises(ValueError) as expected:
        _old_process_data(df.copy(deep=True), 2, review)
    with pytest.raises(ValueError) as actual:
        module.process_data(df.copy(deep=True), 2)
    assert str(actual.value) == str(expected.value)
