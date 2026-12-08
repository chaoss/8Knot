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
    """Author and committer activity per hour of day ("H") or per weekday ("D")."""
    # timestamps are local-time text "YYYY-MM-DD HH:MM:SS"; keep the first 13 chars, "YYYY-MM-DD HH",
    # so no timezone conversion happens (same as the previous str[:-6] trick)
    author_hour = pl.col("author_timestamp").str.slice(0, 13)
    committer_hour = pl.col("committer_timestamp").str.slice(0, 13)

    # each commit is one author activity plus one committer activity;
    # if both happened in the same hour (usually the same person), count it once
    hours = df.select(
        pl.when(author_hour == committer_hour).then(None).otherwise(author_hour).alias("author_hour"),
        committer_hour.alias("committer_hour"),
    )
    # stack author and committer hours into one list of activities
    activity = pl.concat([hours["author_hour"], hours["committer_hour"]]).drop_nulls()

    if interval == "H":
        # hour of day: "HH" at chars 11-12
        column, values = "Hour", activity.str.slice(11, 2).cast(pl.Int8)
    else:
        # weekday of the date part, Monday=1 ... Sunday=7
        column, values = "Weekday", activity.str.slice(0, 10).str.to_date("%Y-%m-%d").dt.weekday()

    # number of activities per hour or weekday
    counts = values.alias(column).to_frame().group_by(column).agg(pl.len().cast(pl.Int64).alias("count"))
    if column == "Weekday":
        # weekday numbers to names; create_figure sets the Monday-to-Sunday order
        days = {1: "Monday", 2: "Tuesday", 3: "Wednesday", 4: "Thursday", 5: "Friday", 6: "Saturday", 7: "Sunday"}
        counts = counts.with_columns(pl.col("Weekday").replace_strict(days, return_dtype=pl.String))
    return counts.sort(column)


def to_figure_series(df: pl.DataFrame) -> pd.Series:
    """Counts as a pandas Series indexed by Hour/Weekday, as create_figure expects."""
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
