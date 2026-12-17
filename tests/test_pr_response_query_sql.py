"""SQL contract tests for pr_response_query: placeholder count and output columns."""

import importlib
import re
import sys
import types
from pathlib import Path
from unittest.mock import MagicMock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "8Knot"))


def _capture_query():
    """Run pr_response_query with the cache stubbed and return (sql, n_repolist_uses)."""
    app = types.ModuleType("app")
    app.celery_app = MagicMock()
    app.celery_app.task = lambda **kw: (lambda f: f)
    facade = MagicMock()
    package = MagicMock(cache_facade=facade)
    stubs = {"app": app, "cache_manager": package, "cache_manager.cache_facade": facade}
    saved = {k: sys.modules.get(k) for k in [*stubs, "queries.pr_response_query"]}
    sys.modules.update(stubs)
    sys.modules.pop("queries.pr_response_query", None)
    try:
        module = importlib.import_module("queries.pr_response_query")
        module.pr_response_query(None, [1])
    finally:
        for k, v in saved.items():
            sys.modules.pop(k, None)
            if v is not None:
                sys.modules[k] = v
    kwargs = facade.caching_wrapper.call_args.kwargs
    return kwargs["query"], kwargs.get("n_repolist_uses", 1)


def test_placeholders_match_repolist_uses():
    query, uses = _capture_query()
    assert query.count("%s") == uses


def test_selects_all_matview_columns_only():
    """The cache table mirrors explorer_pr_response, so only epr.* may be selected."""
    query, _ = _capture_query()
    select = re.search(r"SELECT(.*?)FROM", query, re.DOTALL).group(1)
    assert select.split() == ["epr.*"]


def test_joins_pull_requests_on_matview_leading_key():
    """pull_request_id is the matview index's leading column; joining on it avoids a full scan."""
    query, _ = _capture_query()
    flat = " ".join(query.split())
    assert "epr.pull_request_id = pr.pull_request_id" in flat
    assert "epr.id = pr.repo_id" in flat
