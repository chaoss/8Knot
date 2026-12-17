import importlib
import sys
import types

import pandas as pd
import pytest


class FakeCelery:
    def task(self, *args, **kwargs):
        def decorator(func):
            return func

        return decorator


@pytest.fixture(scope="module")
def heatmap_modules():
    stub_names = [
        "app",
        "cache_manager.cache_facade",
        "queries.contributors_query",
        "queries.cntrb_per_file_query",
        "queries.repo_files_query",
    ]
    previous = {name: sys.modules.get(name) for name in stub_names}

    app = types.ModuleType("app")
    app.celery_app = FakeCelery()
    app.bots_list = set()
    app.augur = types.SimpleNamespace(repo_id_to_git=lambda repo_id: str(repo_id))
    sys.modules["app"] = app

    cf = types.ModuleType("cache_manager.cache_facade")
    cf.get_uncached = lambda *args, **kwargs: []
    cf.retrieve_from_cache = lambda *args, **kwargs: pd.DataFrame()
    sys.modules["cache_manager.cache_facade"] = cf

    for module_name, function_name in [
        ("queries.contributors_query", "contributors_query"),
        ("queries.cntrb_per_file_query", "cntrb_per_file_query"),
        ("queries.repo_files_query", "repo_files_query"),
    ]:
        query_module = types.ModuleType(module_name)

        def query(self=None, repos=None):
            return None

        query.__name__ = function_name
        setattr(query_module, function_name, query)
        sys.modules[module_name] = query_module

    try:
        yield {
            name: importlib.import_module(f"pages.codebase.visualizations.{name}")
            for name in ["cntrb_file_heatmap", "reviewer_file_heatmap"]
        }
    finally:
        for name, module in previous.items():
            if module is None:
                sys.modules.pop(name, None)
            else:
                sys.modules[name] = module


@pytest.mark.parametrize(
    "module_name,id_column",
    [
        ("cntrb_file_heatmap", "cntrb_ids"),
        ("reviewer_file_heatmap", "reviewer_ids"),
    ],
)
def test_missing_contributor_id_does_not_erase_known_contributor(heatmap_modules, module_name, id_column):
    df_actions = pd.DataFrame(
        {
            "created_at": ["2024-01-15 00:00:00+00", "2024-01-02 00:00:00+00", "2024-03-01 00:00:00+00"],
            "cntrb_id": ["known", "other", "other"],
            "repo_id": [1, 1, 1],
            "repo_name": ["repo", "repo", "repo"],
            "login": ["login", "other", "other"],
            "Action": ["Commit", "PR Opened", "PR Opened"],
        }
    )
    df_dynamic_directory = pd.DataFrame({"directory_value": ["dir"], id_column: [["known", "missing"]]})
    module = heatmap_modules[module_name]

    activity = module.cntrb_to_last_activity(df_actions.copy(), df_dynamic_directory)
    result = module.file_cntrb_activity_by_month(activity, df_actions.copy())

    assert result.loc["dir", pd.Timestamp("2024-01-31 00:00:00+00")] == 1
