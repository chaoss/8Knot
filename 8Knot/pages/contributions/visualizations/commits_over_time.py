import dash_bootstrap_components as dbc
from dash import callback
from dash.dependencies import Input, Output
import pandas as pd
import polars as pl
import logging
import plotly.express as px
from pages.utils.graph_utils import get_graph_time_values, baby_blue
from queries.commits_query import commits_query as cmq
from pages.utils.job_utils import nodata_graph, POLL_INTERVAL_MS
import time
import pages.utils.preprocessing_utils as preproc_utils
import cache_manager.cache_facade as cf
from components.visualization import VisualizationAIO

PAGE = "contributions"
VIZ_ID = "commits-over-time"

gc_commits_over_time = VisualizationAIO(
    PAGE,
    VIZ_ID,
    title="Commits Over Time",
    graph_info="""
    Visualizes the number of commits added to the project.\n
    Commits are counted relative to a user-selected time window.
    """,
    controls=[
        dbc.Label(
            "Date Interval:",
            html_for=f"date-interval-{PAGE}-{VIZ_ID}",
            width={"size": "auto"},
        ),
        dbc.Col(
            dbc.RadioItems(
                id=f"date-interval-{PAGE}-{VIZ_ID}",
                options=[
                    {
                        "label": "Day",
                        "value": "D",
                    },
                    {
                        "label": "Week",
                        "value": "W",
                    },
                    {"label": "Month", "value": "M"},
                    {"label": "Year", "value": "Y"},
                ],
                value="M",
                inline=True,
                className="custom-radio-buttons",
            ),
            className="me-2",
            width=4,
        ),
    ],
    class_name="dark-card",
    id="commits-over-time",
)


# callback for commits over time graph
@callback(
    Output(f"{PAGE}-{VIZ_ID}", "figure"),
    [
        Input("repo-choices", "data"),
        Input(f"date-interval-{PAGE}-{VIZ_ID}", "value"),
    ],
    background=True,
    interval=POLL_INTERVAL_MS,
)
def commits_over_time_graph(repolist, interval):
    # wait for data to asynchronously download and become available.
    while not_cached := cf.get_uncached(func_name=cmq.__name__, repolist=repolist):
        logging.warning(f"COMMITS_OVER_TIME_VIZ - WAITING ON DATA TO BECOME AVAILABLE")
        time.sleep(0.5)

    # data ready.
    start = time.perf_counter()
    logging.warning("COMMITS_OVER_TIME_VIZ - START")

    # GET ALL DATA FROM POSTGRES CACHE
    df = cf.retrieve_from_cache_pl(
        tablename=cmq.__name__,
        repolist=repolist,
    )

    # test if there is data
    if df.is_empty():
        logging.warning("COMMITS OVER TIME - NO DATA AVAILABLE")
        return nodata_graph

    # function for all data pre processing
    df_created = process_data(df, interval)

    fig = create_figure(df_created.to_pandas(), interval)

    logging.warning(f"COMMITS_OVER_TIME_VIZ - END - {time.perf_counter() - start}")
    return fig


def process_data(df: pl.DataFrame, interval):
    """Distinct commits per interval (D/W/M/Y), oldest first."""
    # round each commit date down to the start of its interval
    interval_length = preproc_utils.TRUNCATE_EVERY[interval]  # e.g. "M" -> "1mo"
    period_start = pl.col("author_date").str.to_date("%Y-%m-%d").dt.truncate(interval_length).alias("Date")
    df = df.select(period_start, pl.col("commit_hash")).drop_nulls("Date")

    # count each commit hash once per interval, even if it appears in several rows
    df = df.group_by("Date").agg(pl.col("commit_hash").drop_nulls().n_unique().cast(pl.Int64))
    return df.with_columns(pl.col("Date").cast(pl.Datetime("ns"))).sort("Date")


def create_figure(df_created: pd.DataFrame, interval):
    # time values for graph
    x_r, x_name, hover, period = get_graph_time_values(interval)

    # graph geration
    fig = px.bar(
        df_created,
        x="Date",
        y="commit_hash",
        range_x=x_r,
        labels={"x": x_name, "y": "Commits"},
        color_discrete_sequence=[baby_blue[3]],
    )
    fig.update_traces(hovertemplate=hover + "<br>Commits: %{y}<br>")
    fig.update_xaxes(
        showgrid=True,
        ticklabelmode="period",
        dtick=period,
        rangeslider_yaxis_rangemode="match",
        range=x_r,
    )
    fig.update_layout(
        xaxis_title=x_name,
        yaxis_title="Number of Commits",
        margin_b=40,
        margin_r=20,
        font=dict(size=14),
    )

    return fig
