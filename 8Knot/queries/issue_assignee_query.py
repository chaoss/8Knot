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
def issue_assignee_query(self, repos):
    """
    (Worker Query)
    Caches issue assignment events for the given repos from the CollectOSS database.

    Reads the explorer_issue_assignments materialized view
    (docs/materialized_views/explorer_issue_assignments.sql). The view is joined through
    issues so the query can use the view's issue_id index; a filter
    on the view's repo id alone cannot.

    Args:
        repos ([int]): repo ids to query.
    """
    logging.warning(f"{issue_assignee_query.__name__} COLLECTION - START")

    if len(repos) == 0:
        return None

    query_string = f"""
                    SELECT
                        ia.issue_id,
                        ia.id,
                        -- timestamp, not timestamptz
                        ia.created,
                        ia.closed,
                        ia.assign_date,
                        ia.assignment_action,
                        left(ia.assignee::text, 15) as assignee
                    FROM
                        issues i
                    JOIN explorer_issue_assignments ia
                        ON ia.issue_id = i.issue_id
                        AND ia.id = i.repo_id
                    WHERE
                        i.repo_id in %s
                        and ia.created < now()
                        -- NULL means still open or never assigned
                        and (ia.closed < now() or ia.closed IS NULL)
                        and (ia.assign_date < now() or ia.assign_date IS NULL)
                """

    # used for caching
    func_name = issue_assignee_query.__name__

    # raises Exception on failure. Returns nothing.
    cf.caching_wrapper(
        func_name=func_name,
        query=query_string,
        repolist=repos,
    )

    """
    Old post-processing steps:

    #id as string and slice to remove excess 0s
    df["assignee"] = df["assignee"].astype(str)
    df["assignee"] = df["assignee"].str[:15]

    # change to compatible type and remove all data that has been incorrectly formated
    df["created"] = pd.to_datetime(df["created"], utc=True).dt.date
    df = df[df.created < dt.date.today()]
    """

    logging.warning(f"{issue_assignee_query.__name__} COLLECTION - END")
