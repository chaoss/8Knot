import numpy as np
import pandas as pd


def _response_intervals(df, dates):
    """Return naive timestamps, open PRs per day, and each PR's open day span [start, end)."""
    days = dates.tz_convert(None).to_numpy(dtype="datetime64[ns]")
    created = df["pr_created_at"].dt.tz_convert(None).to_numpy(dtype="datetime64[ns]")
    closed = df["pr_closed_at"].dt.tz_convert(None).to_numpy(dtype="datetime64[ns]")
    msg = df["msg_timestamp"].dt.tz_convert(None).to_numpy(dtype="datetime64[ns]")
    open_counts = np.searchsorted(np.sort(created), days, side="right") - np.searchsorted(
        np.sort(closed[~pd.isna(closed)]), days, side="right"
    )
    open_starts = np.searchsorted(days, created, side="left")
    open_ends = np.full(len(df), len(days), dtype=np.int64)
    closed_notna = ~pd.isna(closed)
    open_ends[closed_notna] = np.searchsorted(days, closed[closed_notna], side="left")
    return days, created, msg, open_counts, open_starts, open_ends


def first_response_counts(df, dates, num_days):
    """Count open PRs and PRs whose first response arrived within num_days."""
    days, created, msg, open_counts, open_starts, open_ends = _response_intervals(df, dates)

    # A PR contributes from creation through the day before closure when its first response is prompt.
    response_by = created + np.timedelta64(num_days, "D")
    responded = ~pd.isna(msg) & (msg < response_by)
    starts = open_starts[responded]
    ends = open_ends[responded]
    valid = starts < ends
    diff = np.zeros(len(days) + 1, dtype=np.int64)
    np.add.at(diff, starts[valid], 1)
    np.add.at(diff, ends[valid], -1)
    return open_counts, np.cumsum(diff[:-1])


def review_response_counts(df, dates, num_days):
    """Count open PRs and both persistent other-author and expiring self-response classes."""
    days, _, msg, open_counts, open_starts, open_ends = _response_intervals(df, dates)
    msg_notna = ~pd.isna(msg)
    different_author = (df["msg_cntrb_id"] != df["cntrb_id"]).to_numpy()
    response_diff = np.zeros(len(days) + 1, dtype=np.int64)

    # Other-author responses remain eligible; self-responses expire after num_days.
    for mask, expires in ((msg_notna & different_author, False), (msg_notna & ~different_author, True)):
        starts = np.maximum(open_starts[mask], np.searchsorted(days, msg[mask], side="right"))
        ends = open_ends[mask]
        if expires:
            response_by = msg[mask] + np.timedelta64(num_days, "D")
            ends = np.minimum(ends, np.searchsorted(days, response_by, side="left"))
        valid = starts < ends
        np.add.at(response_diff, starts[valid], 1)
        np.add.at(response_diff, ends[valid], -1)
    return open_counts, np.cumsum(response_diff[:-1])
