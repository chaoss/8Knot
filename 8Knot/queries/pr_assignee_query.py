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
def pr_assignee_query(self, repos):
    """
    (Worker Query)
    Caches PR assignment events for the given repos from the CollectOSS database.

    Reads the explorer_pr_assignments materialized view
    (docs/materialized_views/explorer_pr_assignments.sql). The view is joined through
    pull_requests so the query can use the view's pull_request_id index; a filter
    on the view's repo id alone cannot.

    Args:
        repos ([int]): repo ids to query.
    """
    logging.warning(f"{pr_assignee_query.__name__} COLLECTION - START")

    if len(repos) == 0:
        return None

    query_string = f"""
                    SELECT
                        pa.pull_request_id,
                        pa.id,
                        -- timestamp, not timestamptz
                        pa.created,
                        pa.closed,
                        pa.assign_date,
                        pa.assignment_action,
                        left(pa.assignee::text, 15) as assignee
                    FROM
                        pull_requests pr
                    JOIN explorer_pr_assignments pa
                        ON pa.pull_request_id = pr.pull_request_id
                        AND pa.id = pr.repo_id
                    WHERE
                        pr.repo_id in %s
                        and pa.created < now()
                        -- NULL means still open or never assigned
                        and (pa.closed < now() or pa.closed IS NULL)
                        and (pa.assign_date < now() or pa.assign_date IS NULL)
                """

    # used for caching
    func_name = pr_assignee_query.__name__

    # raises Exception on failure. Returns nothing.
    cf.caching_wrapper(
        func_name=func_name,
        query=query_string,
        repolist=repos,
    )

    """
    Old post-processing steps:

    # id as string and slice to remove excess 0s
    df["assignee"] = df["assignee"].astype(str)
    df["assignee"] = df["assignee"].str[:15]

    # change to compatible type and remove all data that has been incorrectly formated
    df["created"] = pd.to_datetime(df["created"], utc=True).dt.date
    df = df[df.created < dt.date.today()]
    """

    logging.warning(f"{pr_assignee_query.__name__} COLLECTION - END")
