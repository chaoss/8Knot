"""SQL contract tests for affiliation_query: placeholder count and output columns.

The query module is imported with the Celery app and the cache facade stubbed,
so the exact query string handed to cf.caching_wrapper can be checked without a
database. The expected column list is the contract of the existing
affiliation_query cache table: names, order, and count must not change.
"""

import importlib
import sys
import types


def _load_query_module(name):
    """Import a worker query module with app/celery and the cache stubbed.

    Returns (module, captured) where captured holds the kwargs passed to
    cf.caching_wrapper when the task runs.
    """
    app_stub = types.ModuleType("app")
    app_stub.celery_app = types.SimpleNamespace(task=lambda **kwargs: (lambda func: func))

    cache_pkg = types.ModuleType("cache_manager")
    cache_facade = types.ModuleType("cache_manager.cache_facade")
    captured = {}

    def _caching_wrapper(func_name, query, repolist, n_repolist_uses=1):
        captured.update(
            func_name=func_name,
            query=query,
            repolist=repolist,
            n_repolist_uses=n_repolist_uses,
        )

    cache_facade.caching_wrapper = _caching_wrapper
    cache_pkg.cache_facade = cache_facade

    names = ("app", "cache_manager", "cache_manager.cache_facade")
    saved = {stub_name: sys.modules.get(stub_name) for stub_name in names}
    # drop a cached import so the module re-executes against these stubs
    saved_module = sys.modules.pop(name, None)
    for stub_name, stub in zip(names, (app_stub, cache_pkg, cache_facade)):
        sys.modules[stub_name] = stub
    try:
        module = importlib.import_module(name)
        task = getattr(module, name.rsplit(".", 1)[-1])
        task(None, [1])
    finally:
        for stub_name, previous in saved.items():
            if previous is None:
                del sys.modules[stub_name]
            else:
                sys.modules[stub_name] = previous
        if saved_module is not None:
            sys.modules[name] = saved_module
        else:
            sys.modules.pop(name, None)
    return module, captured


def _scan(sql):
    """Yield (kind, value, depth, start, end) tokens for identifiers and depth-0 commas.

    Skips -- comments and single-quoted strings; depth counts parentheses.
    """
    depth = 0
    i = 0
    n = len(sql)
    while i < n:
        if sql[i : i + 2] == "--":
            end = sql.find("\n", i)
            i = n if end == -1 else end + 1
        elif sql[i] == "'":
            i += 1
            while i < n and sql[i] != "'":
                i += 2 if sql[i : i + 2] == "''" else 1
            i += 1
        elif sql[i] == "(":
            depth += 1
            i += 1
        elif sql[i] == ")":
            depth -= 1
            i += 1
        elif sql[i].isalpha() or sql[i] == "_":
            start = i
            while i < n and (sql[i].isalnum() or sql[i] == "_"):
                i += 1
            yield ("ident", sql[start:i], depth, start, i)
        else:
            if sql[i] == "," and depth == 0:
                yield ("comma", ",", 0, i, i + 1)
            i += 1


def _final_select_columns(query):
    """Return the output column aliases of the last top-level SELECT."""
    tokens = list(_scan(query))
    selects = [t for t in tokens if t[0] == "ident" and t[1].lower() == "select" and t[2] == 0]
    assert selects, "no top-level SELECT found"
    select = selects[-1]
    froms = [t for t in tokens if t[0] == "ident" and t[1].lower() == "from" and t[2] == 0 and t[3] > select[4]]
    assert froms, "no top-level FROM after the final SELECT"
    from_token = froms[0]

    commas = [t for t in tokens if t[0] == "comma" and select[4] <= t[3] < from_token[3]]
    bounds = [select[4]] + [c[3] for c in commas] + [from_token[3]]
    columns = []
    for seg_start, seg_end in zip(bounds, bounds[1:]):
        idents = [t for t in tokens if t[0] == "ident" and t[2] == 0 and seg_start <= t[3] < seg_end]
        if not idents:
            continue
        if len(idents) >= 2 and idents[-2][1].lower() == "as":
            columns.append(idents[-1][1])
        else:
            columns.append(idents[-1][1])
    return columns


EXPECTED_COLUMNS = [
    "cntrb_id",
    "created_at",
    "repo_id",
    "login",
    "action",
    "cntrb_company",
    "email_list",
]


def test_placeholder_count_matches_n_repolist_uses():
    _, captured = _load_query_module("queries.affiliation_query")
    placeholders = captured["query"].count("%s")
    assert placeholders == 1
    assert captured["n_repolist_uses"] == placeholders


def test_output_columns_unchanged():
    _, captured = _load_query_module("queries.affiliation_query")
    assert _final_select_columns(captured["query"]) == EXPECTED_COLUMNS
