from dash import callback
import dash
from dash import dcc
import dash_bootstrap_components as dbc
from dash.dependencies import Input, Output
import pandas as pd
import polars as pl
import logging
from dateutil.relativedelta import *  # type: ignore
import plotly.express as px
from pages.utils.graph_utils import baby_blue
from queries.contributors_query import contributors_query as ctq
from pages.utils.job_utils import nodata_graph, POLL_INTERVAL_MS
import time
import datetime as dt
import app
import pages.utils.preprocessing_utils as preproc_utils
import cache_manager.cache_facade as cf
from components.visualization import VisualizationAIO

PAGE = "contributors"
VIZ_ID = "contrib-importance-pie"

gc_contrib_importance_pie = VisualizationAIO(
    PAGE,
    VIZ_ID,
    graph_info="""
    AKA Bus factor. For a given action type, this visualizes the proportional share of the top k anonymous
    contributors, aggregating the remaining contributors as "Other". Suppose Contributor A
    opens the most PRs of all contributors, accounting for 1/5 of all PRs. If k = 1,
    then the chart will have one slice for Contributor A accounting for 1/5 of the area,
    with the remaining 4/5 representing all other contributors. Note: Some commits may have a
    Contributor ID of 'None' if there is no Github account is associated with the email that
    the contributor committed as.
    """,
    controls=[
        dbc.Row(
            [
                dbc.Label(
                    "Action Type:",
                    html_for=f"action-type-{PAGE}-{VIZ_ID}",
                    width={"size": "auto"},
                ),
                dbc.Col(
                    dcc.Dropdown(
                        id=f"action-type-{PAGE}-{VIZ_ID}",
                        options=[
                            {
                                "label": "Issue Opened",
                                "value": "Issue Opened",
                            },
                            {
                                "label": "Issue Comment",
                                "value": "Issue Comment",
                            },
                            {
                                "label": "Issue Closed",
                                "value": "Issue Closed",
                            },
                            {
                                "label": "PR Open",
                                "value": "PR Open",
                            },
                            {
                                "label": "PR Review",
                                "value": "PR Review",
                            },
                            {
                                "label": "PR Comment",
                                "value": "PR Comment",
                            },
                            {
                                "label": "PR Merged",
                                "value": "PR Merged",
                            },
                        ],
                        value="PR Review",
                        clearable=False,
                        className="dark-dropdown",
                    ),
                    className="me-2",
                    width=3,
                ),
                dbc.Alert(
                    children="""No contributions of this type have been made.\n
                Please select a different contribution type.""",
                    id=f"check-alert-{PAGE}-{VIZ_ID}",
                    dismissable=True,
                    fade=False,
                    is_open=False,
                    color="warning",
                ),
                dbc.Label(
                    "Top K Contributors:",
                    html_for=f"top-k-contributors-{PAGE}-{VIZ_ID}",
                    width={"size": "auto"},
                ),
                dbc.Col(
                    dbc.Input(
                        id=f"top-k-contributors-{PAGE}-{VIZ_ID}",
                        type="number",
                        min=2,
                        max=100,
                        step=1,
                        value=10,
                        size="sm",
                        className="dark-input",
                    ),
                    className="me-2",
                    width=2,
                ),
            ],
            align="center",
            justify="start",
        ),
        dbc.Row(
            dbc.Col(
                dcc.DatePickerRange(
                    id=f"date-picker-range-{PAGE}-{VIZ_ID}",
                    min_date_allowed=dt.date(2005, 1, 1),
                    max_date_allowed=dt.date.today(),
                    initial_visible_month=dt.date(dt.date.today().year, 1, 1),
                    clearable=True,
                    start_date=dt.date(
                        dt.date.today().year - 2,
                        dt.date.today().month,
                        dt.date.today().day,
                    ),
                    className="dark-date-picker",
                ),
                width=7,
            )
        ),
    ],
    class_name="dark-card",
    id="lottery-factor-snapshot",
)


# callback for dynamically changing the graph title
@callback(
    Output(f"graph-title-{PAGE}-{VIZ_ID}", "children"),
    Input(f"top-k-contributors-{PAGE}-{VIZ_ID}", "value"),
    Input(f"action-type-{PAGE}-{VIZ_ID}", "value"),
)
def graph_title(k, action_type):
    title = f"Lottery Factor: Top {k} Contributors by {action_type}"
    return title


# callback for contrib-importance graph
@callback(
    Output(f"{PAGE}-{VIZ_ID}", "figure"),
    Output(f"check-alert-{PAGE}-{VIZ_ID}", "is_open"),
    [
        Input("repo-choices", "data"),
        Input(f"action-type-{PAGE}-{VIZ_ID}", "value"),
        Input(f"top-k-contributors-{PAGE}-{VIZ_ID}", "value"),
        Input(f"date-picker-range-{PAGE}-{VIZ_ID}", "start_date"),
        Input(f"date-picker-range-{PAGE}-{VIZ_ID}", "end_date"),
        Input("bot-switch", "value"),
    ],
    background=True,
    interval=POLL_INTERVAL_MS,
)
def create_top_k_cntrbs_graph(repolist, action_type, top_k, start_date, end_date, bot_switch):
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
        logging.warning(f"{VIZ_ID} - NO DATA AVAILABLE")
        return nodata_graph, False

    # remove bot data
    if bot_switch:
        bots_list = app.bots_list
        df = df.filter(~pl.col("cntrb_id").is_in(bots_list))

    # checks if there is a contribution of a specfic action type in repo set
    if not df.select(pl.col("Action").str.contains(action_type).any()).item():
        return dash.no_update, True

    # function for all data pre processing
    df = process_data(df, action_type, top_k, start_date, end_date)

    fig = create_figure(df.to_pandas(), action_type)

    logging.warning(f"{VIZ_ID} - END - {time.perf_counter() - start}")
    return fig, False


def process_data(df: pl.DataFrame, action_type, top_k, start_date, end_date):
    """Contributions of one action type by the top k contributors, plus an "Other" row."""
    # filter by action first so fewer rows need date parsing
    df = df.filter(pl.col("Action").str.contains(action_type))
    # keep contributions within the date picker range, bounds included
    df = preproc_utils.filter_date_range(df, "created_at", start_date, end_date)

    # contributions per contributor, largest first; ties broken by cntrb_id so the top k is stable
    df = df.group_by("cntrb_id").agg(pl.len().cast(pl.Int64).alias(action_type))
    df = df.sort([action_type, "cntrb_id"], descending=[True, False])

    # keep the top k; everyone else's contributions go into one "Other" row
    t_sum = df[action_type].sum()
    df = df.head(top_k)
    other = pl.DataFrame({"cntrb_id": ["Other"], action_type: [t_sum - df[action_type].sum()]})
    return pl.concat([df, other])


def create_figure(df: pd.DataFrame, action_type):
    # create plotly express pie chart
    fig = px.pie(
        df,
        names="cntrb_id",  # can be replaced with login to unanonymize
        values=action_type,
        color_discrete_sequence=baby_blue,
    )

    # display percent contributions and cntrb_id in each wedge
    # format hover template to display cntrb_id and the number of their contributions according to the action_type
    fig.update_traces(
        textinfo="percent+label",
        textposition="inside",
        hovertemplate="Contributor ID: %{label} <br>Contributions: %{value}<br><extra></extra>",
    )

    return fig
