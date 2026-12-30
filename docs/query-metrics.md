# Query metrics

8Knot can record query pipeline timings and searched repos and orgs in the existing
`redis-users` instance. The data is exposed by `GET /metrics` in Prometheus text format.
Recording is off by default.

## What is recorded

Timing samples are stored in Redis hashes named `qm:h:<stage>:<query>`. Search counts
are stored in sorted sets named `qm:search:repo` and `qm:search:org`; members are repo
URLs or org names, and scores are all-time search counts. There are no day keys or TTLs.
Prometheus provides time-windowed rates and increases.

| Stage | Process | Meaning |
| --- | --- | --- |
| `source_sql` | `worker-query` | Source database time: `exec_driver_sql()` plus every `fetchmany()` |
| `cache_write` | `worker-query` | PostgreSQL cache time: row inserts, the bookkeeping insert, and the commit |
| `cache_read` | `app-server` and `worker-callback` | One `retrieve_from_cache()` call |
| `queue_wait` | `worker-query` | Dispatch in `run_queries()` until the task starts, first attempt only |
| `e2e` | `worker-query` | Dispatch in `run_queries()` until the task succeeds, retries included |

## Enabling the endpoint

Set `QUERY_METRICS_TOKEN` to a long random token in `.env` and recreate the services that
use it:

```sh
docker compose up -d --force-recreate app-server worker-query worker-callback
```

When the variable is unset or empty, recording is disabled and `/metrics` returns 404.
When it is set, every scrape must send `Authorization: Bearer <token>`; missing or wrong tokens
receive 401. If Redis cannot be read during a scrape, the endpoint returns 503.

## Production deployment on OpenShift

The app-server and both workers read their environment from the `augur-config` secret, so
the token goes there. The commands below use the production namespace, `prod-eightknot`; for
the development deployment use `dev-eightknot`.

1. Add a random token to the secret:

   ```sh
   oc -n prod-eightknot patch secret augur-config \
     -p "{\"stringData\":{\"QUERY_METRICS_TOKEN\":\"$(openssl rand -hex 32)\"}}"
   ```

2. Restart the three deployments. Running pods do not pick up changes to a secret:

   ```sh
   oc -n prod-eightknot rollout restart deployment/eightknot-app-server \
     deployment/eightknot-worker-query deployment/eightknot-worker-callback
   ```

3. Check the endpoint. This prints metrics in Prometheus text format:

   ```sh
   TOKEN="$(oc -n prod-eightknot get secret augur-config \
     -o jsonpath='{.data.QUERY_METRICS_TOKEN}' | base64 -d)"
   curl -H "Authorization: Bearer $TOKEN" https://eightknot.osci.io/metrics
   ```

4. Give Prometheus the same token, as shown in the next section. From inside the cluster the
   target is `eightknot-app-server.prod-eightknot.svc:8080`. Scrape the service, not each
   pod: all replicas read the same Redis data, so scraping every pod counts it several times.

The route also makes `/metrics` reachable from outside the cluster, so the token is what
protects it. To turn recording off, remove the key and repeat step 2:

```sh
oc -n prod-eightknot patch secret augur-config --type=json \
  -p '[{"op":"remove","path":"/data/QUERY_METRICS_TOKEN"}]'
```

## Prometheus scrape configuration

The Prometheus instance in `chaoss/collectoss-monitoring` scrapes the endpoint. Adapt the
target to the network that instance uses:

```yaml
scrape_configs:
  - job_name: eightknot
    authorization:
      type: Bearer
      credentials_file: /run/secrets/eightknot_query_metrics_token
    static_configs:
      - targets: ["app-server:8080"]
```

`credentials` may be used instead of `credentials_file` for a token stored directly in
the Prometheus configuration.

## Exposed metrics

`eightknot_query_stage_seconds` is a histogram with `stage` and `query` labels. Its
`_bucket`, `_sum`, and `_count` series use buckets from 0.05 seconds through 600 seconds,
plus `+Inf`.

`eightknot_searches_total` is a counter with `kind` (`repo` or `org`) and `name` labels.
Only the top 50 repos and top 50 orgs by all-time count are exposed, capping label
cardinality; the full counts remain in Redis.

## Reading search counts for pre-warm

Pre-warm reads the sorted sets directly from `redis-users` with `ZRANGE ... WITHSCORES`.
Because scores are ascending, the top entries are at the end of the range:

```sh
docker compose exec -T redis-users redis-cli -a "$REDIS_PASSWORD" --no-auth-warning \
  ZRANGE qm:search:repo -50 -1 WITHSCORES

docker compose exec -T redis-users redis-cli -a "$REDIS_PASSWORD" --no-auth-warning \
  ZRANGE qm:search:org -50 -1 WITHSCORES
```

A pre-warm job can resolve repo URLs and org names with `augur.repo_git_to_id(url)` and
`augur.org_to_repos(org)`.

## Dashboard

The Grafana dashboard is maintained in `chaoss/collectoss-monitoring`, not in this
repository.
