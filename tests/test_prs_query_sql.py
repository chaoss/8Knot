"""SQL contract tests for prs_query: placeholder count and output columns."""

import importlib
import re
import sys
import types
from pathlib import Path
from unittest.mock import MagicMock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "8Knot"))

# db_init.py: prs_query cache table columns, in insertion order.
CACHE_COLUMNS = [
    "repo_id",
    "repo_name",
    "pull_request_id",
    "pr_src_number",
    "cntrb_id",
    "created_at",
    "closed_at",
    "merged_at",
    "merger_cntrb_id",
]


def _capture_query():
    """Run prs_query with the cache stubbed and return (sql, n_repolist_uses)."""
    app = types.ModuleType("app")
    app.celery_app = MagicMock()
    app.celery_app.task = lambda **kw: (lambda f: f)
    facade = MagicMock()
    package = MagicMock(cache_facade=facade)
    stubs = {"app": app, "cache_manager": package, "cache_manager.cache_facade": facade}
    saved = {k: sys.modules.get(k) for k in [*stubs, "queries.prs_query"]}
    sys.modules.update(stubs)
    sys.modules.pop("queries.prs_query", None)
    try:
        module = importlib.import_module("queries.prs_query")
        module.prs_query(None, [1])
    finally:
        for k, v in saved.items():
            sys.modules.pop(k, None)
            if v is not None:
                sys.modules[k] = v
    kwargs = facade.caching_wrapper.call_args.kwargs
    return kwargs["query"], kwargs.get("n_repolist_uses", 1)


def _output_aliases(query):
    """Return the final SELECT's output names, ignoring CTEs and comments."""
    lines = [ln.split("--")[0] for ln in query.splitlines()]
    text = " ".join(lines)
    final = re.sub(r"^\s*WITH\s+\w+\s+AS\s*\(.*?\)\s*(?=SELECT)", "", text, flags=re.DOTALL)
    select = final[final.index("SELECT") + 6 : final.index(" FROM ")]
    cols, depth, cur = [], 0, ""
    for ch in select:
        depth += ch == "("
        depth -= ch == ")"
        if ch == "," and depth == 0:
            cols.append(cur)
            cur = ""
        else:
            cur += ch
    cols.append(cur)
    return [c.split(" AS ")[-1].split(" as ")[-1].split(".")[-1].strip() for c in cols]


def test_placeholders_match_repolist_uses():
    query, uses = _capture_query()
    assert query.count("%s") == uses


def test_output_columns_match_cache_table():
    query, _ = _capture_query()
    assert _output_aliases(query) == CACHE_COLUMNS
