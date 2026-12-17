"""
Recorder for query timings and search counts (issue #1247).

Off unless QUERY_METRICS_TOKEN is set. A call only puts an event on a queue;
a daemon thread sends the events to the users Redis, so recording never
slows or breaks a request or a Celery task. Timings land in per-stage
histograms and searches in per-kind counters; prometheus_text() renders both.
"""

import logging
import math
import os
import queue
import threading
import time

import redis

# histogram upper bounds in seconds, ascending; the +Inf bucket holds every sample
BUCKETS = (0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10, 30, 60, 120, 300, 600, math.inf)
# searches exposed per kind by prometheus_text, to cap label cardinality
TOP_N = 50
# events dropped on the floor when the writer cannot keep up
QUEUE_SIZE = 10000
# events sent to Redis per pipeline
BATCH_SIZE = 500
# a failed batch is dropped and the next one tried this many seconds later
RETRY_SECONDS = 5
# minimum seconds between "dropped events" log lines
LOG_INTERVAL_SECONDS = 60
# SCAN page size for the metrics scrape; big pages keep a scrape of the
# shared users keyspace to a few round trips instead of one page per key
SCAN_COUNT = 1000

_lock = threading.Lock()
_queue = None
_pid = None


def timing(stage: str, query: str, seconds: float) -> None:
    """Records that one run of {query}'s {stage} took {seconds} seconds."""
    _record(("timing", stage, query, seconds))


def search(kind: str, name: str) -> None:
    """Records that {name}, a repo URL or org, was searched for."""
    _record(("search", kind, name))


def prometheus_text() -> str:
    """Renders the recorded metrics in Prometheus text format: histograms
    sorted by stage then query, searches by kind then all-time count.

    Raises redis.exceptions.RedisError when the users Redis is unreachable,
    so the /metrics route can answer 503 instead of empty metrics.
    """
    client = _client()
    histogram_keys = list(client.scan_iter(match="qm:h:*", count=SCAN_COUNT))
    search_keys = list(client.scan_iter(match="qm:search:*", count=SCAN_COUNT))
    # one round trip for every hash and zset the scrape reads; reading key
    # by key could outlast a scrape of the shared users keyspace
    pipe = client.pipeline(transaction=False)
    for key in histogram_keys:
        pipe.hgetall(key)
    for key in search_keys:
        pipe.zrevrange(key, 0, TOP_N - 1, withscores=True)
    replies = pipe.execute()
    split = len(histogram_keys)
    histograms = {}
    for key, fields in zip(histogram_keys, replies[:split]):
        stage, query = key.removeprefix("qm:h:").split(":", 1)
        histograms[(stage, query)] = fields
    searches = {}
    for key, top in zip(search_keys, replies[split:]):
        searches[key.removeprefix("qm:search:")] = top
    lines = [
        "# HELP eightknot_query_stage_seconds Time spent in each 8Knot query pipeline stage.",
        "# TYPE eightknot_query_stage_seconds histogram",
    ]
    for stage, query in sorted(histograms):
        fields = histograms[(stage, query)]
        labels = f'stage="{_escape(stage)}",query="{_escape(query)}"'
        for bound in BUCKETS:
            le = _le_label(bound)
            count = int(fields.get("le:" + le, 0))
            lines.append(f'eightknot_query_stage_seconds_bucket{{{labels},le="{le}"}} {count}')
        lines.append(f"eightknot_query_stage_seconds_sum{{{labels}}} {fields.get('sum', 0)}")
        lines.append(f"eightknot_query_stage_seconds_count{{{labels}}} {int(fields.get('count', 0))}")
    lines.append("# HELP eightknot_searches_total Searches per repo or org (top 50 per kind by all-time count).")
    lines.append("# TYPE eightknot_searches_total counter")
    for kind in sorted(searches):
        for name, count in searches[kind]:
            lines.append(f'eightknot_searches_total{{kind="{_escape(kind)}",name="{_escape(name)}"}} {int(count)}')
    return "\n".join(lines) + "\n"


def _record(event: tuple) -> None:
    """Puts one event on this process's queue, if recording is on."""
    try:
        if not os.getenv("QUERY_METRICS_TOKEN"):
            return
        _events().put_nowait(event)
    except Exception:
        # recording must never break a request or task; a dropped event costs a sample, not a page
        pass  # nosec B110


def _events() -> queue.Queue:
    """Returns this process's event queue, starting the writer thread on first use.

    A forked child gets a fresh lock, queue and writer thread through
    _reset_after_fork, so it never waits on the lock of a thread that
    did not survive the fork.
    """
    global _queue, _pid
    pid = os.getpid()
    if _pid == pid:
        return _queue
    with _lock:
        if _pid != pid:
            events = queue.Queue(maxsize=QUEUE_SIZE)
            threading.Thread(target=_writer, args=(events,), daemon=True).start()
            _queue = events
            _pid = pid
        return _queue


def _reset_after_fork() -> None:
    """Gives a forked child a fresh lock, queue and PID: the writer thread
    does not survive a fork, and a lock held at fork time by another thread
    would otherwise never be released in the child."""
    global _lock, _queue, _pid
    _lock = threading.Lock()
    _queue = None
    _pid = None


os.register_at_fork(after_in_child=_reset_after_fork)


def _writer(events: queue.Queue) -> None:
    """Drains the queue into the users Redis. Runs forever; a failed batch
    is dropped and the next one is tried RETRY_SECONDS later."""
    client = None
    last_log = 0.0
    while True:
        batch = [events.get()]
        while len(batch) < BATCH_SIZE:
            try:
                batch.append(events.get_nowait())
            except queue.Empty:
                break
        try:
            # created here, not above the loop, so that a bad host/port
            # config is dropped-and-warned like any other failure instead
            # of killing the writer thread
            if client is None:
                client = _client()
            pipe = client.pipeline(transaction=True)
            for event in batch:
                _encode(pipe, event)
            pipe.execute()
        except Exception as error:
            now = time.time()
            if now - last_log >= LOG_INTERVAL_SECONDS:
                last_log = now
                logging.warning(f"query_metrics: dropped {len(batch)} events: {error}")
            time.sleep(RETRY_SECONDS)


def _encode(pipe, event: tuple) -> None:
    """Turns one event into Redis commands on {pipe}."""
    if event[0] == "timing":
        _, stage, query, seconds = event
        if not seconds >= 0:  # NaN or a clock-skewed negative would corrupt the histogram
            return
        key = f"qm:h:{stage}:{query}"
        for bound in BUCKETS:
            if bound >= seconds:
                pipe.hincrby(key, "le:" + _le_label(bound), 1)
        pipe.hincrbyfloat(key, "sum", seconds)
        pipe.hincrby(key, "count", 1)
    else:
        _, kind, name = event
        pipe.zincrby(f"qm:search:{kind}", 1, name)


def _client() -> redis.StrictRedis:
    """Returns a client for the users Redis, configured like _login.py's."""
    return redis.StrictRedis(
        host=os.getenv("REDIS_SERVICE_USERS_HOST", "redis-users"),
        port=6379,
        password=os.getenv("REDIS_PASSWORD", ""),
        socket_connect_timeout=1,
        socket_timeout=1,
        decode_responses=True,
    )


def _le_label(bound: float) -> str:
    """Renders a bucket bound as the le label: 0.05, 1, 600, +Inf."""
    return "+Inf" if bound == math.inf else f"{bound:g}"


def _escape(value: str) -> str:
    """Escapes a label value per the Prometheus text format."""
    return value.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n")
