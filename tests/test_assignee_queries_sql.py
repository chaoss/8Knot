"""SQL contract tests for the assignee queries: placeholder count and output columns."""

import importlib
import re
import sys
import types
from pathlib import Path
from unittest.mock import MagicMock

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "8Knot"))

# (module, matview alias, parent alias, id column)
CASES = [
    ("pr_assignee_query", "pa", "pr", "pull_request_id"),
    ("issue_assignee_query", "ia", "i", "issue_id"),
]
# SELECT output order; db_init.py's cache tables insert positionally, so order and count must not change.
CACHE_COLUMNS = {
    "pr_assignee_query": ["pull_request_id", "id", "created", "closed", "assign_date", "assignment_action", "assignee"],
    "issue_assignee_query": ["issue_id", "id", "created", "closed", "assign_date", "assignment_action", "assignee"],
}


def _capture_query(name):
    """Run the query task with the cache stubbed and return (sql, n_repolist_uses)."""
    app = types.ModuleType("app")
    app.celery_app = MagicMock()
    app.celery_app.task = lambda **kw: (lambda f: f)
    facade = MagicMock()
    package = MagicMock(cache_facade=facade)
    stubs = {"app": app, "cache_manager": package, "cache_manager.cache_facade": facade}
    module_name = f"queries.{name}"
    saved = {k: sys.modules.get(k) for k in [*stubs, module_name]}
    sys.modules.update(stubs)
    sys.modules.pop(module_name, None)
    try:
        module = importlib.import_module(module_name)
        getattr(module, name)(None, [1])
    finally:
        for k, v in saved.items():
            sys.modules.pop(k, None)
            if v is not None:
                sys.modules[k] = v
    kwargs = facade.caching_wrapper.call_args.kwargs
    return kwargs["query"], kwargs.get("n_repolist_uses", 1)


def _output_names(query):
    """Return the SELECT list's output names, ignoring comments."""
    text = " ".join(line.split("--")[0] for line in query.splitlines())
    select = text[text.index("SELECT") + 6 : text.index(" FROM ")]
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
    return [re.split(r"\s+as\s+", c, flags=re.I)[-1].split(".")[-1].strip() for c in cols]


@pytest.mark.parametrize("name,alias,parent,key", CASES)
def test_placeholders_match_repolist_uses(name, alias, parent, key):
    query, uses = _capture_query(name)
    assert query.count("%s") == uses


@pytest.mark.parametrize("name,alias,parent,key", CASES)
def test_output_columns_unchanged(name, alias, parent, key):
    query, _ = _capture_query(name)
    assert _output_names(query) == CACHE_COLUMNS[name]


@pytest.mark.parametrize("name,alias,parent,key", CASES)
def test_joins_parent_on_matview_leading_key(name, alias, parent, key):
    """The matview's only index leads with the parent id; joining on it avoids a full scan."""
    query, _ = _capture_query(name)
    flat = " ".join(query.split())
    assert f"{alias}.{key} = {parent}.{key}" in flat
    assert f"{alias}.id = {parent}.repo_id" in flat
    assert f"{parent}.repo_id in %s" in flat
