import numpy as np
import pandas as pd

ACTION_NAMES = {
    "pull_request_open": "PR Opened",
    "pull_request_comment": "PR Comment",
    "pull_request_closed": "PR Closed",
    "pull_request_merged": "PR Merged",
    "pull_request_review_COMMENTED": "PR Review",
    "pull_request_review_APPROVED": "PR Review",
    "pull_request_review_CHANGES_REQUESTED": "PR Review",
    "pull_request_review_DISMISSED": "PR Review",
    "issue_opened": "Issue Opened",
    "issue_closed": "Issue Closed",
    "issue_comment": "Issue Comment",
    "commit": "Commit",
}


def contributors_df_action_naming(df):
    """Renames verbs in 'Action' column

    Args:
        df (pd.DataFrame): contributors code table

    Returns:
        pd.DataFrame: processed dataframe
    """
    df = df.copy()
    # rename known actions in one pass; unknown actions keep their value
    renamed = df["action"].map(ACTION_NAMES)
    df["action"] = renamed.where(renamed.notna(), df["action"])
    df["cntrb_id"] = df["cntrb_id"].astype(str)  # contributor ids to strings
    df.rename(columns={"action": "Action"}, inplace=True)
    return df


def cntrb_per_file(df):
    # pandas column and format updates
    df["cntrb_ids"] = df["cntrb_ids"].str.split(",")
    df["reviewer_ids"] = df["reviewer_ids"].str.split(",")
    df = df.reset_index()
    df.drop("index", axis=1, inplace=True)
    return df


def open_counts(created: pd.Series, closed: pd.Series, dates: pd.DatetimeIndex) -> np.ndarray:
    """
    Count items open on each date: created on or before it and not closed by it.

    Args:
        created (pd.Series): creation time per item; items without one are skipped.
        closed (pd.Series): close time per item, NaT if still open.
        dates (pd.DatetimeIndex): dates to count on.

    Returns:
        np.ndarray: number of open items on each date.
    """
    # work in int64 nanoseconds
    valid_created = created.notna().to_numpy()
    created_ns = created.dt.as_unit("ns").astype("int64").to_numpy()[valid_created]
    valid_closed = closed.notna().to_numpy()[valid_created]
    closed_ns = closed.dt.as_unit("ns").astype("int64").to_numpy()[valid_created][valid_closed]
    # an item closed before it was created is never open: treat it as closed at creation
    closed_ns = np.sort(np.maximum(closed_ns, created_ns[valid_closed]))
    dates_ns = dates.as_unit("ns").asi8
    # open on a date = created on or before it, minus closed on or before it
    return np.searchsorted(np.sort(created_ns), dates_ns, side="right") - np.searchsorted(
        closed_ns, dates_ns, side="right"
    )
