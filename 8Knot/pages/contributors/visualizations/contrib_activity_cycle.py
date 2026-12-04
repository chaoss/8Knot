from dash import callback
import dash_bootstrap_components as dbc
from dash.dependencies import Input, Output
import pandas as pd
import polars as pl
import logging
from dateutil.relativedelta import *  # type: ignore
import plotly.express as px
from pages.utils.graph_utils import baby_blue
from queries.commits_query import commits_query as cmq
import cache_manager.cache_facade as cf
from pages.utils.job_utils import nodata_graph, POLL_INTERVAL_MS
import time
from components.visualization import VisualizationAIO

PAGE = "contributors"
VIZ_ID = "contrib-activity-cycle"


gc_contrib_activity_cycle = VisualizationAIO(
    PAGE,
    VIZ_ID,
    title="Contributor Activity Cycle",
    graph_info="""
    Visualizes the distribution of Commit timestamps by Weekday or Hour.\n
    Helps to describe operating-hours of community code contributions.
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
                        "label": "Weekday",
                        "value": "D",
                    },
                    {"label": "Hourly", "value": "H"},
                ],
                value="D",
                inline=True,
                className="custom-radio-buttons",
            ),
            className="me-2",
            width=4,
        ),
    ],
    class_name="dark-card",
    id="contributor-activity-cycle",
)


# callback for VIZ TITLE graph
@callback(
    Output(f"{PAGE}-{VIZ_ID}", "figure"),
    [
        Input("repo-choices", "data"),
        Input(f"date-interval-{PAGE}-{VIZ_ID}", "value"),
    ],
    background=True,
    interval=POLL_INTERVAL_MS,
)
def contrib_activity_cycle_graph(repolist, interval):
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
    df = process_data(df, interval)

    fig = create_figure(to_figure_series(df), interval)

    logging.warning(f"{VIZ_ID} - END - {time.perf_counter() - start}")
    return fig


def process_data(df: pl.DataFrame, interval):
    # count a commit once when author and committer times fall in the same hour
    author_hour = pl.col("author_timestamp").str.slice(0, 13)
    committer_hour = pl.col("committer_timestamp").str.slice(0, 13)
    hour_text = df.select(
        pl.when(author_hour == committer_hour).then(None).otherwise(author_hour).alias("author_hour"),
        committer_hour.alias("committer_hour"),
    )
    if interval == "H":
        hours = (
            pl.concat(
                [
                    hour_text["author_hour"].str.slice(11, 2).cast(pl.Int8),
                    hour_text["committer_hour"].str.slice(11, 2).cast(pl.Int8),
                ]
            )
            .drop_nulls()
            .alias("Hour")
        )
        return hours.to_frame().group_by("Hour").agg(pl.len().cast(pl.Int64).alias("count")).sort("Hour")
    days = {1: "Monday", 2: "Tuesday", 3: "Wednesday", 4: "Thursday", 5: "Friday", 6: "Saturday", 7: "Sunday"}
    weekdays = (
        pl.concat(
            [
                hour_text["author_hour"].str.slice(0, 10).str.to_date("%Y-%m-%d").dt.weekday(),
                hour_text["committer_hour"].str.slice(0, 10).str.to_date("%Y-%m-%d").dt.weekday(),
            ]
        )
        .drop_nulls()
        .alias("Weekday")
    )
    return (
        weekdays.to_frame()
        .group_by("Weekday")
        .agg(pl.len().cast(pl.Int64).alias("count"))
        .with_columns(pl.col("Weekday").replace_strict(days, return_dtype=pl.String))
        .sort("Weekday")
    )


def to_figure_series(df: pl.DataFrame) -> pd.Series:
    column = df.columns[0]
    return df.to_pandas().set_index(column)["count"].rename(column)


def create_figure(df: pd.DataFrame, interval):
    column = "Weekday"
    order = [
        "Monday",
        "Tuesday",
        "Wednesday",
        "Thursday",
        "Friday",
        "Saturday",
        "Sunday",
    ]
    if interval == "H":
        column = "Hour"

    fig = px.bar(df, y=column, color_discrete_sequence=[baby_blue[3]])
    hover = "%{x} Activity Count: %{y}<br>"
    if interval == "H":
        hover = "Hour: %{x}:00 Activity Count: %{y}<br>"
    fig.update_traces(hovertemplate=hover)
    fig.update_xaxes(
        categoryorder="array",
        categoryarray=order,
    )
    fig.update_layout(
        yaxis_title="Activity Count",
        xaxis_title=column,
        font=dict(size=14),
    )

    return fig
