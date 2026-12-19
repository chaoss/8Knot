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
def pr_response_query(self, repos):
    """
    (Worker Query)
    Caches PR messages (comments and reviews) for the given repos from the CollectOSS database.

    Reads the explorer_pr_response materialized view
    (docs/materialized_views/explorer_pr_reponse.sql); PRs without messages have a null
    msg_timestamp. The view is joined through pull_requests so the query can use the
    view's (pull_request_id, id) index; a filter on the view's repo id alone cannot.

    Args:
        repos ([int]): repo ids to query.
    """
    logging.warning(f"{pr_response_query.__name__}_DATA_QUERY - START")

    if len(repos) == 0:
        return None

    query_string = """
                    SELECT
                        epr.*
                    FROM
                        pull_requests pr
                    JOIN explorer_pr_response epr
                        ON epr.pull_request_id = pr.pull_request_id
                        AND epr.id = pr.repo_id
                    WHERE
                        pr.repo_id in %(repo_ids)s
                """

    func_name = pr_response_query.__name__
    cf.caching_wrapper(func_name=func_name, query=query_string, repolist=repos)

    logging.warning(f"{func_name} COLLECTION - END")
    return 0
