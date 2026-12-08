import dash
import dash_bootstrap_components as dbc
from dash import callback
from dash.dependencies import Input, Output
import plotly.graph_objects as go
import pandas as pd
import numpy as np
import logging
import plotly.express as px
from pages.utils.graph_utils import get_graph_time_values, baby_blue
from pages.utils.job_utils import nodata_graph, POLL_INTERVAL_MS
from queries.prs_query import prs_query as prq
import time
import cache_manager.cache_facade as cf
from components.visualization import VisualizationAIO

PAGE = "contributions"
VIZ_ID = "pr-staleness"

gc_pr_staleness = VisualizationAIO(
    PAGE,
    VIZ_ID,
    title="Pull Request Activity - Staleness",
    graph_info="""
    Visualizes growth of Open Pull Request backlog. Differentiates sub-populations\n
    of PRs by their 'Staleness.'\n
    Please see the definition of 'Staleness' on the Info page.
    """,
    controls=[
        dbc.Row(
            [
                dbc.Label(
                    "Days Until Staling:",
                    html_for=f"staling-days-{PAGE}-{VIZ_ID}",
                    width={"size": "auto"},
                ),
                dbc.Col(
                    dbc.Input(
                        id=f"staling-days-{PAGE}-{VIZ_ID}",
                        type="number",
                        min=1,
                        max=120,
                        step=1,
                        value=7,
                        size="sm",
                        style={"width": "80px"},
                        className="dark-input",
                    ),
                    className="me-2",
                    width=2,
                ),
                dbc.Label(
                    "Days Until Stale:",
                    html_for=f"stale-days-{PAGE}-{VIZ_ID}",
                    width={"size": "auto"},
                ),
                dbc.Col(
                    dbc.Input(
                        id=f"stale-days-{PAGE}-{VIZ_ID}",
                        type="number",
                        min=1,
                        max=120,
                        step=1,
                        value=30,
                        size="sm",
                        style={"width": "80px"},
                        className="dark-input",
                    ),
                    className="me-2",
                    width=2,
                ),
            ],
            align="center",
        ),
        dbc.Alert(
            children="Please ensure that 'Days Until Staling' is less than 'Days Until Stale'",
            id=f"check-alert-{PAGE}-{VIZ_ID}",
            dismissable=True,
            fade=False,
            is_open=False,
            color="warning",
        ),
        dbc.Row(
            [
                dbc.Label(
                    "Date Interval:",
                    html_for=f"date-interval-{PAGE}-{VIZ_ID}",
                    width={"size": "auto"},
                ),
                dbc.Col(
                    dbc.RadioItems(
                        id=f"date-interval-{PAGE}-{VIZ_ID}",
                        options=[
                            {"label": "Trend", "value": "D"},
                            {"label": "Month", "value": "M"},
                            {"label": "Year", "value": "Y"},
                        ],
                        value="M",
                        inline=True,
                        className="custom-radio-buttons",
                    ),
                ),
            ],
            align="center",
        ),
    ],
    class_name="dark-card",
    id="pr-staleness",
)


@callback(
    Output(f"{PAGE}-{VIZ_ID}", "figure"),
    Output(f"check-alert-{PAGE}-{VIZ_ID}", "is_open"),
    [
        Input("repo-choices", "data"),
        Input(f"date-interval-{PAGE}-{VIZ_ID}", "value"),
        Input(f"staling-days-{PAGE}-{VIZ_ID}", "value"),
        Input(f"stale-days-{PAGE}-{VIZ_ID}", "value"),
    ],
    background=True,
    interval=POLL_INTERVAL_MS,
)
def new_staling_prs_graph(repolist, interval, staling_interval, stale_interval):
    # conditional for the intervals to be valid options
    if staling_interval > stale_interval:
        return dash.no_update, True

    if staling_interval is None or stale_interval is None:
        return dash.no_update, dash.no_update

    # wait for data to asynchronously download and become available.
    while not_cached := cf.get_uncached(func_name=prq.__name__, repolist=repolist):
        logging.warning(f"PULL REQUESTS STALENESS - WAITING ON DATA TO BECOME AVAILABLE")
        time.sleep(0.5)

    start = time.perf_counter()
    logging.warning("PULL REQUEST STALENESS - START")

    # GET ALL DATA FROM POSTGRES CACHE
    df = cf.retrieve_from_cache(
        tablename=prq.__name__,
        repolist=repolist,
    )

    # test if there is data
    if df.empty:
        logging.warning("PULL REQUEST STALENESS  - NO DATA AVAILABLE")
        return nodata_graph, False

    # function for all data pre processing
    df_status = process_data(df, interval, staling_interval, stale_interval)

    fig = create_figure(df_status, interval)

    logging.warning(f"PULL REQUEST STALENESS - END - {time.perf_counter() - start}")
    return fig, False


def process_data(df: pd.DataFrame, interval, staling_interval, stale_interval):
    """Count new, staling, and stale open PRs across time buckets."""
    # convert to datetime objects rather than strings
    df["created_at"] = pd.to_datetime(df["created_at"], utc=True)
    df["merged_at"] = pd.to_datetime(df["merged_at"], utc=True)
    df["closed_at"] = pd.to_datetime(df["closed_at"], utc=True)

    # order values chronologically by creation date
    df = df.sort_values(by="created_at", axis=0, ascending=True)

    # first and last elements of the dataframe are the
    # earliest and latest events respectively
    earliest = df["created_at"].min()
    latest = max(df["created_at"].max(), df["closed_at"].max())

    # generating buckets beginning to the end of time by the specified interval
    dates = pd.date_range(start=earliest, end=latest, freq=interval, inclusive="both")

    # df for new, staling, and stale prs for time interval
    df_status = dates.to_frame(index=False, name="Date")

    # number of New, Staling and Stale open PRs on each date
    df_status["New"], df_status["Staling"], df_status["Stale"] = count_new_staling_stale(
        df["created_at"], df["closed_at"], dates, staling_interval, stale_interval
    )

    # formatting for graph generation
    if interval == "M":
        df_status["Date"] = df_status["Date"].dt.strftime("%Y-%m")
    elif interval == "Y":
        df_status["Date"] = df_status["Date"].dt.year

    return df_status


def create_figure(df_status: pd.DataFrame, interval):
    # time values for graph
    x_r, x_name, hover, period = get_graph_time_values(interval)

    # making a line graph if the bin-size is small enough.
    if interval == "D":
        fig = go.Figure(
            [
                go.Scatter(
                    name="New",
                    x=df_status["Date"],
                    y=df_status["New"],
                    mode="lines",
                    showlegend=True,
                    hovertemplate="PRs New: %{y}<br>%{x|%b %d, %Y} <extra></extra>",
                    marker=dict(color=baby_blue[0]),
                ),
                go.Scatter(
                    name="Staling",
                    x=df_status["Date"],
                    y=df_status["Staling"],
                    mode="lines",
                    showlegend=True,
                    hovertemplate="PRs Staling: %{y}<br>%{x|%b %d, %Y} <extra></extra>",
                    marker=dict(color=baby_blue[2]),
                ),
                go.Scatter(
                    name="Stale",
                    x=df_status["Date"],
                    y=df_status["Stale"],
                    mode="lines",
                    showlegend=True,
                    hovertemplate="PRs Stale: %{y}<br>%{x|%b %d, %Y} <extra></extra>",
                    marker=dict(color=baby_blue[6]),
                ),
            ]
        )
    else:
        fig = px.bar(
            df_status,
            x="Date",
            y=["New", "Staling", "Stale"],
            color_discrete_sequence=[baby_blue[0], baby_blue[2], baby_blue[6]],
        )

        # edit hover values
        fig.update_traces(hovertemplate=hover + "<br>PRs: %{y}<br>" + "<extra></extra>")

    fig.update_layout(
        xaxis_title="Time",
        yaxis_title="Pull Requests",
        legend_title="Type",
        font=dict(size=14),
    )

    return fig


def count_new_staling_stale(
    created: pd.Series,
    closed: pd.Series,
    dates: pd.DatetimeIndex,
    staling_interval: int,
    stale_interval: int,
):
    """
    Count open items by age on each date. Used by the PR and issue staleness views.

    On a date, an open item is New if it is at most staling_interval days old,
    Stale if it is at least stale_interval days old, and Staling in between.

    Args:
        created (pd.Series): creation time per item; items without one are skipped.
        closed (pd.Series): close time per item, NaT if still open.
        dates (pd.DatetimeIndex): dates to count on.
        staling_interval (int): age in days after which an item is no longer New.
        stale_interval (int): age in days from which an item is Stale.

    Returns:
        (new, staling, stale): arrays with one count per date.
    """
    # work in int64 nanoseconds
    valid_created = created.notna().to_numpy()
    created_ns = created.dt.as_unit("ns").astype("int64").to_numpy()[valid_created]
    has_closed = closed.notna().to_numpy()[valid_created]
    # an item closed before it was created is never open: treat it as closed at creation
    closed_valid = np.maximum(
        closed.dt.as_unit("ns").astype("int64").to_numpy()[valid_created][has_closed],
        created_ns[has_closed],
    )

    ns_per_day = 86_400_000_000_000
    # when each item stops being New and stops being Staling (earlier if it closes first);
    # the +1 ns keeps an item New on the date it is exactly staling_interval days old
    new_end = created_ns + int(staling_interval) * ns_per_day + 1
    new_end[has_closed] = np.minimum(new_end[has_closed], closed_valid)

    if staling_interval < stale_interval:
        staling_end = created_ns + int(stale_interval) * ns_per_day
        staling_end[has_closed] = np.minimum(staling_end[has_closed], closed_valid)
    else:
        # no Staling window: items go straight from New to Stale
        staling_end = new_end

    # per date, how many items have been created / left New / left Staling / closed so far;
    # the differences give how many are currently in each state
    dates_ns = dates.as_unit("ns").asi8
    created_cum = np.searchsorted(np.sort(created_ns), dates_ns, side="right")
    new_end_cum = np.searchsorted(np.sort(new_end), dates_ns, side="right")
    staling_end_cum = np.searchsorted(np.sort(staling_end), dates_ns, side="right")
    closed_cum = np.searchsorted(np.sort(closed_valid), dates_ns, side="right")

    return created_cum - new_end_cum, new_end_cum - staling_end_cum, staling_end_cum - closed_cum
