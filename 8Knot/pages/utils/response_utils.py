import numpy as np
import pandas as pd


def _response_intervals(df, dates):
    """
    Shared setup for the response counts.

    Returns:
        days, created, msg: days and row timestamps as timezone-naive datetime64.
        open_counts: rows open on each day (created on or before it, not closed by it).
        open_starts, open_ends: per row, the day indexes [start, end) on which it is open.
    """
    # drop the timezone so numpy can compare timestamps directly
    days = dates.tz_convert(None).to_numpy(dtype="datetime64[ns]")
    created = df["pr_created_at"].dt.tz_convert(None).to_numpy(dtype="datetime64[ns]")
    closed = df["pr_closed_at"].dt.tz_convert(None).to_numpy(dtype="datetime64[ns]")
    msg = df["msg_timestamp"].dt.tz_convert(None).to_numpy(dtype="datetime64[ns]")
    # open on a day = created on or before it, minus closed on or before it
    open_counts = np.searchsorted(np.sort(created), days, side="right") - np.searchsorted(
        np.sort(closed[~pd.isna(closed)]), days, side="right"
    )
    # first day on or after creation, and first day on or after closing (len(days) if never closed)
    open_starts = np.searchsorted(days, created, side="left")
    open_ends = np.full(len(df), len(days), dtype=np.int64)
    closed_notna = ~pd.isna(closed)
    open_ends[closed_notna] = np.searchsorted(days, closed[closed_notna], side="left")
    return days, created, msg, open_counts, open_starts, open_ends


def first_response_counts(df, dates, num_days):
    """
    Count, per day, open PRs and open PRs that got a response within num_days of opening.

    Args:
        df (pd.DataFrame): PR response rows with pr_created_at, pr_closed_at and msg_timestamp.
        dates (pd.DatetimeIndex): days to count on.
        num_days (int): days within which a response counts.

    Returns:
        (open, responded): arrays with one count per day.
    """
    days, created, msg, open_counts, open_starts, open_ends = _response_intervals(df, dates)

    # a promptly answered row counts on every day it is open
    response_by = created + np.timedelta64(num_days, "D")
    responded = ~pd.isna(msg) & (msg < response_by)
    starts = open_starts[responded]
    ends = open_ends[responded]
    valid = starts < ends
    # +1 on the first open day and -1 after the last; the running sum gives the count per day
    diff = np.zeros(len(days) + 1, dtype=np.int64)
    np.add.at(diff, starts[valid], 1)
    np.add.at(diff, ends[valid], -1)
    return open_counts, np.cumsum(diff[:-1])


def review_response_counts(df, dates, num_days):
    """
    Count, per day, open PRs and open PRs that are not waiting on a response.

    On a day, a row counts if its message was sent before that day and either came from
    someone other than the PR author, or is the author's own message from the last num_days.

    Args:
        df (pd.DataFrame): PR response rows with pr_created_at, pr_closed_at, msg_timestamp,
            msg_cntrb_id and cntrb_id.
        dates (pd.DatetimeIndex): days to count on.
        num_days (int): days an author's own message counts for.

    Returns:
        (open, responded): arrays with one count per day.
    """
    days, _, msg, open_counts, open_starts, open_ends = _response_intervals(df, dates)
    msg_notna = ~pd.isna(msg)
    different_author = (df["msg_cntrb_id"] != df["cntrb_id"]).to_numpy()
    response_diff = np.zeros(len(days) + 1, dtype=np.int64)

    # a row counts from the first day after its message until the PR closes;
    # the author's own messages also stop counting num_days after they were sent
    for mask, expires in ((msg_notna & different_author, False), (msg_notna & ~different_author, True)):
        starts = np.maximum(open_starts[mask], np.searchsorted(days, msg[mask], side="right"))
        ends = open_ends[mask]
        if expires:
            response_by = msg[mask] + np.timedelta64(num_days, "D")
            ends = np.minimum(ends, np.searchsorted(days, response_by, side="left"))
        valid = starts < ends
        np.add.at(response_diff, starts[valid], 1)
        np.add.at(response_diff, ends[valid], -1)
    # running sum of the +1/-1 markers gives the count per day
    return open_counts, np.cumsum(response_diff[:-1])
