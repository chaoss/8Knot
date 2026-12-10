import numpy as np
import pandas as pd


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
