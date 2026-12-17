import dash_bootstrap_components as dbc
from dash import callback
from dash.dependencies import Input, Output
import polars as pl
import logging
import plotly.express as px
from pages.utils.graph_utils import get_graph_time_values, baby_blue
from queries.contributors_query import contributors_query as ctq
from pages.utils.job_utils import nodata_graph, POLL_INTERVAL_MS
import time
import app
import pages.utils.preprocessing_utils as preproc_utils
import cache_manager.cache_facade as cf
from components.visualization import VisualizationAIO

PAGE = "contributors"
VIZ_ID = "new-contributor"

gc_new_contributor = VisualizationAIO(
    PAGE,
    VIZ_ID,
    title="New Contributors Over Time",
    graph_info="""
    Visualizes the growth of contributor base by tracking the arrival of novel contributors over time.
    """,
    controls=[
        dbc.Label(
            "Date Interval",
            html_for=f"date-interval-{PAGE}-{VIZ_ID}",
            width={"size": "auto"},
        ),
        dbc.Col(
            dbc.RadioItems(
                id=f"date-interval-{PAGE}-{VIZ_ID}",
                options=[
                    {"label": "Day", "value": "D"},
                    {"label": "Week", "value": "W"},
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
    id="new-contributors",
)


@callback(
    Output(f"{PAGE}-{VIZ_ID}", "figure"),
    [
        Input("repo-choices", "data"),
        Input(f"date-interval-{PAGE}-{VIZ_ID}", "value"),
        Input("bot-switch", "value"),
    ],
    background=True,
    interval=POLL_INTERVAL_MS,
)
def new_contributor_graph(repolist, interval, bot_switch):
    # wait for data to asynchronously download and become available.
    while not_cached := cf.get_uncached(func_name=ctq.__name__, repolist=repolist):
        logging.warning(f"{VIZ_ID}- WAITING ON DATA TO BECOME AVAILABLE")
        time.sleep(0.5)

    logging.warning(f"{VIZ_ID} - START")
    start = time.perf_counter()

    # GET ALL DATA FROM POSTGRES CACHE
    df = cf.retrieve_from_cache_pl(
        tablename=ctq.__name__,
        repolist=repolist,
    )

    df = preproc_utils.contributors_df_action_naming_pl(df)

    # test if there is data
    if df.is_empty():
        logging.warning("TOTAL_CONTRIBUTOR_GROWTH_VIZ - NO DATA AVAILABLE")
        return nodata_graph

    # remove bot data
    if bot_switch:
        df = df.filter(~pl.col("cntrb_id").is_in(app.bots_list))

    # function for all data pre processing
    df_contribs = process_data(df, interval)

    fig = create_figure(df_contribs.to_pandas(), interval)

    logging.warning(f"TOTAL_CONTRIBUTOR_GROWTH_VIZ - END - {time.perf_counter() - start}")
    return fig


def process_data(df: pl.DataFrame, interval):
    """New contributors (by first contribution) per interval (D/W/M/Y), oldest first."""
    # first contribution per contributor; ISO text sorts chronologically, so parse only the min
    df = df.group_by("cntrb_id").agg(pl.col("created_at").min())
    df = df.with_columns(preproc_utils.parse_cache_timestamp("created_at"))

    # round each first contribution down to the start of its interval, then count contributors per interval
    period_start = pl.col("created_at").dt.truncate(preproc_utils.TRUNCATE_EVERY[interval]).alias("Date")
    df_contribs = df.group_by(period_start).agg(pl.len().cast(pl.Int64).alias("contribs")).sort("Date")

    # Date format create_figure expects: datetime (D/W), "YYYY-MM" (M), year (Y)
    if interval in {"D", "W"}:
        df_contribs = df_contribs.with_columns(pl.col("Date").cast(pl.Datetime("ns")))
    elif interval == "M":
        df_contribs = df_contribs.with_columns(pl.col("Date").dt.strftime("%Y-%m"))
    else:
        df_contribs = df_contribs.with_columns(pl.col("Date").dt.year())

    return df_contribs


def create_figure(df_contribs, interval):
    # time values for graph
    x_r, x_name, hover, period = get_graph_time_values(interval)

    fig = px.bar(
        df_contribs,
        x="Date",
        y="contribs",
        range_x=x_r,
        labels={"x": x_name, "y": "Contributors"},
        color_discrete_sequence=[baby_blue[8]],
    )
    fig.update_traces(hovertemplate=hover + "<br>Contributors: %{y}<br>")
    fig.update_xaxes(
        showgrid=True,
        ticklabelmode="period",
        dtick=period,
        rangeslider_yaxis_rangemode="match",
        range=x_r,
    )

    fig.update_layout(
        xaxis_title=x_name,
        yaxis_title="Number of Contributors",
        margin_b=40,
        margin_r=20,
        font=dict(size=14),
    )
    return fig
