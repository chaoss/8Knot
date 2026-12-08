from dash import dcc, callback
import dash_bootstrap_components as dbc
from dash.dependencies import Input, Output
import pandas as pd
import polars as pl
import logging
from dateutil.relativedelta import *  # type: ignore
import plotly.express as px
from pages.utils.graph_utils import baby_blue
from queries.commits_query import commits_query as cmq
from pages.utils.job_utils import nodata_graph, POLL_INTERVAL_MS
import time
import datetime as dt
import pages.utils.preprocessing_utils as preproc_utils
import cache_manager.cache_facade as cf
from components.visualization import VisualizationAIO

PAGE = "affiliation"
VIZ_ID = "commit-domains"

gc_commit_domains = VisualizationAIO(
    PAGE,
    VIZ_ID,
    title="Commit Activity by Domain",
    graph_info="""
    Visualizes the proportion of commit activity done by specific email domains.\n
    e.g. if there are 100 commits and 75 commits were authored by a contributor with a\n
    '@gmail.com' email address, 75 percent of the chart will be represented '@gmail.com.'\n
    This can help to capture the relative magnitude of commit contribution by various corporate\n
    or institutional entities.
    """,
    controls=[
        dbc.Label(
            "Contributions Required:",
            html_for=f"company-contributions-required-{PAGE}-{VIZ_ID}",
            width={"size": "auto"},
        ),
        dbc.Col(
            dbc.Input(
                id=f"company-contributions-required-{PAGE}-{VIZ_ID}",
                type="number",
                min=1,
                max=100,
                step=1,
                value=10,
                size="sm",
                className="dark-input",
            ),
            className="me-2",
            width=2,
        ),
        dbc.Col(
            dcc.DatePickerRange(
                id=f"date-picker-range-{PAGE}-{VIZ_ID}",
                min_date_allowed=dt.date(2005, 1, 1),
                max_date_allowed=dt.date.today(),
                initial_visible_month=dt.date(dt.date.today().year, 1, 1),
                clearable=True,
                className="dark-date-picker",
            ),
            width=7,
        ),
    ],
    class_name="dark-card",
    id="commits-by-domain",
)


# callback for Company Affiliation by Github Account Info graph
@callback(
    Output(f"{PAGE}-{VIZ_ID}", "figure"),
    [
        Input("repo-choices", "data"),
        Input(f"company-contributions-required-{PAGE}-{VIZ_ID}", "value"),
        Input(f"date-picker-range-{PAGE}-{VIZ_ID}", "start_date"),
        Input(f"date-picker-range-{PAGE}-{VIZ_ID}", "end_date"),
    ],
    background=True,
    interval=POLL_INTERVAL_MS,
)
def commit_domains_graph(repolist, num, start_date, end_date):
    # wait for data to asynchronously download and become available.
    while not_cached := cf.get_uncached(func_name=cmq.__name__, repolist=repolist):
        logging.warning(f"COMMITS_OVER_TIME_VIZ - WAITING ON DATA TO BECOME AVAILABLE")
        time.sleep(0.5)

    start = time.perf_counter()
    logging.warning(f"{VIZ_ID}- START")

    # GET ALL DATA FROM POSTGRES CACHE
    df = cf.retrieve_from_cache_pl(
        tablename=cmq.__name__,
        repolist=repolist,
    )

    # test if there is data
    if df.is_empty():
        logging.warning(f"{VIZ_ID} - NO DATA AVAILABLE")
        return nodata_graph

    # function for all data pre processing, COULD HAVE ADDITIONAL INPUTS AND OUTPUTS
    df = process_data(df, num, start_date, end_date)

    fig = create_figure(df.to_pandas())

    logging.warning(f"{VIZ_ID} - END - {time.perf_counter() - start}")
    return fig


def process_data(df: pl.DataFrame, num, start_date, end_date):
    """Commits per email domain; domains with <= num commits are grouped into "Other"."""
    # keep commits whose author_timestamp is within the date picker range, bounds included;
    # a missing start or end date leaves that side open, as before
    df = preproc_utils.filter_date_range(df, "author_timestamp", start_date, end_date)

    # domain = lowercased text after the last "@"; non-emails become null and are dropped
    domains = df.select(pl.col("author_email").str.extract(r"@([^@]*)$").str.to_lowercase().alias("domains"))
    df = domains.drop_nulls().group_by("domains").agg(pl.len().cast(pl.Int64).alias("occurrences"))

    # merge small domains into a single "Other" row
    is_small = pl.col("occurrences") <= num
    df = df.with_columns(pl.when(is_small).then(pl.lit("Other")).otherwise(pl.col("domains")).alias("domains"))
    df = df.group_by("domains").agg(pl.col("occurrences").sum())

    # ties broken by domain so the order is stable
    return df.sort(["occurrences", "domains"], descending=[True, False])


def create_figure(df: pd.DataFrame):
    # graph generation
    fig = px.pie(df, names="domains", values="occurrences", color_discrete_sequence=baby_blue)
    fig.update_traces(
        textposition="inside",
        textinfo="percent+label",
        hovertemplate="%{label} <br>Commits: %{value}<br><extra></extra>",
    )

    return fig
