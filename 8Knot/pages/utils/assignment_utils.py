import numpy as np
import pandas as pd


def _assignment_events(df, df_assign):
    """Map assignment events to the buckets where they count."""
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
    event_starts = np.maximum(created_buckets, assign_buckets)
    action = df["assignment_action"]
    valid = action.isin(["assigned", "unassigned"]).to_numpy() & ~pd.isna(assign_date)
    valid &= event_starts < closed_buckets
    signs = np.where(action.eq("assigned").fillna(False).to_numpy(), 1, -1)
    events = (valid, event_starts[valid], closed_buckets[valid], signs[valid])
    return starts, ends, created, closed, events


def _assignment_diff(rows, row_count, n, events):
    valid, event_starts, event_ends, signs = events
    diff = np.zeros((row_count, n + 1), dtype=np.int64)
    event_rows = rows[valid]
    np.add.at(diff, (event_rows, event_starts), signs)
    np.add.at(diff, (event_rows, event_ends), -signs)
    return diff


def _distinct_assigned_counts(item_ids, n, events):
    valid, event_starts, event_ends, signs = events
    event_ids = item_ids[valid]
    changes = pd.DataFrame(
        {
            "item": np.concatenate((event_ids, event_ids)),
            "bucket": np.concatenate((event_starts, event_ends)),
            "delta": np.concatenate((signs, -signs)),
        }
    ).groupby(["item", "bucket"])["delta"].sum()

    # Record only the buckets where a PR changes state to avoid a dense PR-by-bucket array.
    active = changes.groupby(level="item").cumsum().gt(0).astype(np.int8)
    previous = active.groupby(level="item").shift(fill_value=0)
    assigned_diff = np.zeros(n + 1, dtype=np.int64)
    buckets = active.index.get_level_values("bucket").to_numpy()
    np.add.at(assigned_diff, buckets, (active - previous).to_numpy())
    return np.cumsum(assigned_diff[:-1])


def aggregate_assignment_counts(df, df_assign, item_column, *, distinct_items=False):
    """Count open items and either net assignments or items with an active assignment."""
    starts, ends, created, closed, events = _assignment_events(df, df_assign)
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

    if distinct_items:
        assigned = _distinct_assigned_counts(df[item_column].to_numpy(), n, events)
    else:
        assignee_rows, assignees = pd.factorize(df["assignee"], use_na_sentinel=False)
        diff = _assignment_diff(assignee_rows, len(assignees), n, events)
        assigned = np.cumsum(diff[:, :-1], axis=1).sum(axis=0)
    return np.cumsum(open_diff[:-1]), assigned


def contributor_assignment_counts(df, df_assign, contributors):
    """Count clamped assignments with a contributor-by-bucket difference array."""
    # One diff row per contributor, in the order of `contributors`.
    contributor_index = {contrib: index for index, contrib in enumerate(contributors)}
    contributor_rows = df["assignee"].map(contributor_index).to_numpy()
    *_, events = _assignment_events(df, df_assign)
    diff = _assignment_diff(contributor_rows, len(contributors), len(df_assign), events)
    # Clamp at 0 per contributor and bucket, as the old per-contributor count did.
    return np.maximum(np.cumsum(diff[:, :-1], axis=1), 0)
