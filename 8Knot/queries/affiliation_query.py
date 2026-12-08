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
def affiliation_query(self, repos):
    """
    (Worker Query)
    Caches contributor actions with company and emails for the given repos from the CollectOSS database.

    Reads the explorer_contributor_actions materialized view
    (docs/materialized_views/explorer_contributor_actions.sql). Contributor emails are
    aggregated only for contributors of the requested repos, not for every contributor.
    No ORDER BY: cache reads are unordered and the views sort in pandas.

    Args:
        repos ([int]): repo ids to query.
    """
    logging.warning(f"{affiliation_query.__name__} COLLECTION - START")

    if len(repos) == 0:
        return None

    query_string = f"""
                    WITH repo_actions AS MATERIALIZED (
                        -- the requested repos' actions, read once
                        -- MATERIALIZED keeps the fast bitmap scan under the server-side cursor
                        SELECT DISTINCT
                            c.cntrb_id,
                            timezone('utc', c.created_at) AS created_at,
                            c.repo_id,
                            c.login,
                            c.action
                        FROM explorer_contributor_actions c
                        WHERE
                            c.repo_id IN %s
                            -- same as timezone('utc', created_at) < now(), without converting every row
                            AND c.created_at < (now() AT TIME ZONE 'utc')
                    ),
                    repo_contributors AS (
                        -- contributors of the requested repos
                        SELECT DISTINCT cntrb_id FROM repo_actions
                    ),
                    contributor_emails AS (
                        -- one email list per contributor, so the final join stays one row per action
                        SELECT
                            con.cntrb_id,
                            con.cntrb_company,
                            COALESCE(
                                array_to_string(
                                    array_agg(DISTINCT e) FILTER (WHERE e IS NOT NULL AND e != ''),
                                    ' , '
                                ),
                                ''
                            ) AS email_list
                        FROM repo_contributors rc
                        JOIN contributors con ON con.cntrb_id = rc.cntrb_id
                        JOIN contributors_aliases ca ON con.cntrb_id = ca.cntrb_id,
                        LATERAL unnest(ARRAY[ca.alias_email, con.cntrb_email, con.cntrb_canonical]) AS e
                        GROUP BY con.cntrb_id, con.cntrb_company
                    )
                    SELECT DISTINCT
                        left(ra.cntrb_id::text, 15) AS cntrb_id,
                        ra.created_at,
                        ra.repo_id,
                        ra.login,
                        ra.action,
                        ce.cntrb_company,
                        ce.email_list
                    FROM repo_actions ra
                    JOIN contributor_emails ce ON ra.cntrb_id = ce.cntrb_id
                    """

    # used for caching
    func_name = affiliation_query.__name__

    # raises Exception on failure. Returns nothing.
    cf.caching_wrapper(
        func_name=func_name,
        query=query_string,
        repolist=repos,
    )
    """
    Old post-processing steps:

    # reformat cntrb_id
    df["cntrb_id"] = df["cntrb_id"].astype(str)
    df["cntrb_id"] = df["cntrb_id"].str[:15]

    df = df.sort_values(by="created")

    # change to compatible type and remove all data that has been incorrectly formatted
    df["created"] = pd.to_datetime(df["created"], utc=True).dt.date
    df = df[df.created < dt.date.today()]

    """
    logging.warning(f"{affiliation_query.__name__} COLLECTION - END")
