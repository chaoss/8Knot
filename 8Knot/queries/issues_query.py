import logging
from app import celery_app
import cache_manager.cache_facade as cf


@celery_app.task(
    bind=True,
    autoretry_for=(Exception,),
    exponential_backoff=2,
    retry_kwargs={"max_retries": 5},
    retry_jitter=True,
)
def issues_query(self, repos):
    """
    (Worker Query)
    Caches issues (excluding PRs) with their labels for the given repos from the CollectOSS database.

    Labels are aggregated per issue in a CTE filtered by repo, so issue_labels is read
    through its repo_id index instead of scanned in full. Label order within the
    labels string is unspecified; the views only test it with str.contains.

    Args:
        repos ([int]): repo ids to query.
    """

    logging.warning(f"{issues_query.__name__} COLLECTION - START")

    if len(repos) == 0:
        return None

    query_string = f"""
                    WITH labels_agg AS (
                        -- one comma-separated label string per issue in the requested repos
                        SELECT
                            issue_id,
                            STRING_AGG(label_text, ', ') AS labels
                        FROM issue_labels
                        WHERE repo_id IN %s
                        GROUP BY issue_id
                    )
                    SELECT
                        r.repo_id,
                        r.repo_name,
                        i.issue_id AS issue,
                        i.gh_issue_number AS issue_number,
                        i.gh_issue_id AS gh_issue,
                        left(i.reporter_id::text, 15) as reporter_id,
                        left(i.cntrb_id::text, 15) as issue_closer,
                        -- timestamp, not timestamptz
                        i.created_at,
                        i.closed_at,
                        la.labels
                    FROM
                        repo r
                        JOIN issues i ON r.repo_id = i.repo_id
                        LEFT JOIN labels_agg la ON i.issue_id = la.issue_id
                    WHERE
                        r.repo_id in %s
                        and i.pull_request_id is null
                        and i.created_at < now()
                        -- NULL closed_at means still open
                        and (i.closed_at < now() or i.closed_at IS NULL)
                    """

    # used for caching
    func_name = issues_query.__name__

    # raises Exception on failure. Returns nothing.
    cf.caching_wrapper(
        func_name=func_name,
        query=query_string,
        repolist=repos,
        n_repolist_uses=2,
    )

    """
    Old post-processing steps:

    df = df[df["pull_request_id"].isnull()]
    df = df.drop(columns="pull_request_id")
    df = df.sort_values(by="created")

    # change to compatible type and remove all data that has been incorrectly formated
    df["created"] = pd.to_datetime(df["created"], utc=True).dt.date
    df = df[df.created < dt.date.today()]

    # reformat reporter_id and issue_closer
    df["reporter_id"] = df["reporter_id"].astype(str)
    df["reporter_id"] = df["reporter_id"].str[:15]

    df["issue_closer"] = df["issue_closer"].astype(str)
    df["issue_closer"] = df["issue_closer"].str[:15]
    """

    logging.warning(f"{issues_query.__name__} COLLECTION - END")
