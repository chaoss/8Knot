import numpy as np
import pandas as pd


def _assignment_diff(df, df_assign, rows, row_count):
    """Return bucket bounds, timestamps and a row-by-bucket diff of assign (+1) / unassign (-1) events."""
    # Compare as naive UTC nanoseconds so searchsorted works on plain arrays.
    starts = df_assign["start_date"].dt.tz_convert(None).to_numpy(dtype="datetime64[ns]")
    ends = df_assign["end_date"].dt.tz_convert(None).to_numpy(dtype="datetime64[ns]")
    created = df["created_at"].dt.tz_convert(None).to_numpy(dtype="datetime64[ns]")
    closed = df["closed_at"].dt.tz_convert(None).to_numpy(dtype="datetime64[ns]")
    assign_date = df["assign_date"].dt.tz_convert(None).to_numpy(dtype="datetime64[ns]")
    n = len(starts)

    # Map each timestamp to a bucket index once. Same rules as the old per-bucket filter:
    # created <= end, assign_date <= end, closed > start; never closed maps to n (past the last bucket).
    created_buckets = np.searchsorted(ends, created, side="left")
    closed_buckets = np.full(len(df), n, dtype=np.int64)
    closed_notna = ~pd.isna(closed)
    closed_buckets[closed_notna] = np.searchsorted(starts, closed[closed_notna], side="left")
    assign_buckets = np.searchsorted(ends, assign_date, side="left")
    action = df["assignment_action"].to_numpy()
    diff = np.zeros((row_count, n + 1), dtype=np.int64)

    # Each event counts from max(created_at, assign_date) through the last bucket before closure.
    for event_action, sign in (("assigned", 1), ("unassigned", -1)):
        events = (action == event_action) & ~pd.isna(assign_date)
        event_starts = np.maximum(created_buckets[events], assign_buckets[events])
        event_ends = closed_buckets[events]
        valid = event_starts < event_ends
        event_rows = rows[events]
        np.add.at(diff, (event_rows[valid], event_starts[valid]), sign)
        np.add.at(diff, (event_rows[valid], event_ends[valid]), -sign)

    return starts, ends, created, closed, diff


def aggregate_assignment_counts(df, df_assign, item_column):
    """Count open items and net assignments with an assignee-by-bucket difference array."""
    # Net assignments: one diff row per assignee, summed over assignees per bucket.
    assignee_rows, assignees = pd.factorize(df["assignee"], use_na_sentinel=False)
    starts, ends, created, closed, diff = _assignment_diff(df, df_assign, assignee_rows, len(assignees))
    n = len(starts)

    # Open items: count each item once (its first row), open from creation until closure.
    first_items = ~df.duplicated(subset=item_column).to_numpy() & df[item_column].notna().to_numpy()
    open_starts = np.searchsorted(ends, created[first_items], side="left")
    item_closed = closed[first_items]
    open_ends = np.full(len(open_starts), n, dtype=np.int64)
    closed_notna = ~pd.isna(item_closed)
    open_ends[closed_notna] = np.searchsorted(starts, item_closed[closed_notna], side="left")
    valid = open_starts < open_ends
    open_diff = np.zeros(n + 1, dtype=np.int64)
    np.add.at(open_diff, open_starts[valid], 1)
    np.add.at(open_diff, open_ends[valid], -1)

    # cumsum turns +1/-1 markers into per-bucket counts; the last column only absorbs open-ended spans.
    return np.cumsum(open_diff[:-1]), np.cumsum(diff[:, :-1], axis=1).sum(axis=0)


def contributor_assignment_counts(df, df_assign, contributors):
    """Count clamped assignments with a contributor-by-bucket difference array."""
    # One diff row per contributor, in the order of `contributors`.
    contributor_index = {contrib: index for index, contrib in enumerate(contributors)}
    contributor_rows = df["assignee"].map(contributor_index).to_numpy()
    *_, diff = _assignment_diff(df, df_assign, contributor_rows, len(contributors))
    # Clamp at 0 per contributor and bucket, as the old per-contributor count did.
    return np.maximum(np.cumsum(diff[:, :-1], axis=1), 0)
