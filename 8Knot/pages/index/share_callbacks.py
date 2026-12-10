"""
Callbacks for the shareable URL system.

The whole share is carried in the URL: the searchbar selection is packed into a
versioned binary base64url payload under ``?state=`` (see ``url_state``) and the
target graph is the ``#fragment``. No
database — the link is self-contained and survives any cache reset. (A
DB-backed short-URL layer, ``?s=<id>``, is a planned follow-up PR.)

Integration rules (each one prevents a class of Dash breakage):
  * Share UI lives in `share_components.create_share_modal()`, NOT in the
    app stores list.
  * The load path never writes `repo-choices` directly — it populates
    `projects` and bumps `search-button.n_clicks`, reusing the existing
    search pipeline (no `allow_duplicate` races).
  * Only ONE callback reads `url.search`.
  * Pattern-matching share-button IDs are callback INPUTS only; every
    OUTPUT targets a simple string-id modal component.
  * Scrolling to the shared graph is the existing `#fragment` handler
    (assets/scroll_to_anchor.js); this module only writes the fragment.
"""

from __future__ import annotations

import json
import logging

import dash
import redis
from dash import callback, ctx, clientside_callback
from dash.dependencies import Input, Output, State, ALL
from flask_login import current_user
from sqlalchemy.exc import SQLAlchemyError

from app import collectoss
import cache_manager.url_state as url_state
from components.visualization import VisualizationAIO
from pages.utils import url_utils
from models import SearchItem
from .index_callbacks import GROUP_PREFIX, _format_search_option, _users_cache


# -----------------------------------------------------------------------------
# Helpers (pure orchestration — no Dash coupling)
# -----------------------------------------------------------------------------


def _load_user_groups() -> dict:
    """Saved repo groups for the logged-in user (``{}`` when unavailable)."""
    if not current_user.is_authenticated:
        return {}
    try:
        cached = _users_cache().get(f"{current_user.get_id()}_groups")
    except redis.exceptions.RedisError:
        logging.error("SHARE: Could not connect to users-cache for user groups.")
        return {}
    return json.loads(cached) if cached else {}


def _split_selection(selection: list[str] | None) -> tuple[list[int], list[int]]:
    """Split a searchbar selection into ``(repo_ids, org_ids)``.

    Repos are numeric values, orgs are not (see ``SearchItem.from_id``).
    Keeping orgs separate lets a shared link restore the single org pill —
    not its expanded repos — and re-resolve the org's membership on load,
    so the link follows the org as repos move in or out of it. Orgs are
    stored by repo_group_id, not name, so the link survives an org rename.
    ``group:`` names that aren't public orgs are saved user groups, which are
    per-user and can't be re-resolved by anyone else, so they are expanded
    into repo ids here.
    """
    selection = selection or []
    repo_ids = [int(v) for v in selection if SearchItem.from_id(v) == SearchItem.REPO]
    names = [v for v in selection if SearchItem.from_id(v) == SearchItem.ORG]
    org_id_by_key = collectoss.org_keys_to_ids(names)
    org_ids = [org_id_by_key[n] for n in names if n in org_id_by_key]

    group_names = [n[len(GROUP_PREFIX) :] for n in names if n not in org_id_by_key and n.startswith(GROUP_PREFIX)]
    if group_names:
        groups = _load_user_groups()
        repo_ids.extend(int(r) for g in group_names for r in groups.get(g, []) if r is not None)
    return repo_ids, org_ids


def _build_share_url(selection: list[str], pathname: str, href: str, anchor: str | None) -> str | None:
    """Encode the selection into a self-contained share URL.

    ``anchor`` is the card's DOM id as ``VisualizationAIO`` sets it; it travels
    only as the URL fragment. Returns None when the selection is too large to
    fit in a link.
    """
    repo_ids, org_ids = _split_selection(selection)
    base_url = url_utils.extract_base_url(href)
    encoded = url_state.encode_state(repo_ids=repo_ids, org_ids=org_ids)
    if encoded is None or len(encoded) > url_state.MAX_ENCODED_LEN:
        return None
    return url_utils.compose_share_url(base_url, encoded, pathname, anchor)


def _resolve_selection(repo_ids: list[int], org_ids: list[int]) -> tuple[list[dict], list[str], list[int]]:
    """Rebuild searchbar ``(options, values, missing)`` from a decoded payload.

    Each present item needs a matching ``{value, label}`` option because
    dmc.MultiSelect drops values absent from its ``data``. Items unknown to
    this instance go to ``missing`` ("load remaining + warn" behavior).
    """
    options, values, missing = [], [], []

    # dict.fromkeys dedupes a crafted payload while preserving order —
    # duplicate option values break the Mantine MultiSelect.
    repo_ids = list(dict.fromkeys(repo_ids))
    collectoss.repo_ids_to_git(repo_ids)  # loads labels for ids this process hasn't seen
    for rid in repo_ids:
        git_url = collectoss.repo_id_to_repo_git.get(rid)
        if git_url:
            options.append(_format_search_option({"value": str(rid), "label": git_url}))
            values.append(str(rid))
        else:
            missing.append(rid)

    org_ids = list(dict.fromkeys(org_ids))
    org_names = collectoss.org_ids_to_names(org_ids)
    for oid in org_ids:
        name = org_names.get(oid)
        if name and name.lower() in values:
            continue  # orgs differing only by case share one searchbar value
        if name:
            # searchbar org values are the lowercased name (see multiselect_startup)
            options.append(_format_search_option({"value": name.lower(), "label": name}))
            values.append(name.lower())
        else:
            missing.append(oid)

    return options, values, missing


# -----------------------------------------------------------------------------
# Callbacks
# -----------------------------------------------------------------------------


@callback(
    Output("share-modal", "is_open"),
    Output("share-url-display", "value"),
    Output("share-warning-text", "children"),
    Output("share-status-message", "children"),
    Input({"type": "share-btn", "anchor": ALL}, "n_clicks"),
    Input("share-modal-close", "n_clicks"),
    State("projects", "value"),
    State("url", "pathname"),
    State("url", "href"),
    prevent_initial_call=True,
)
def manage_share_modal(share_clicks, close_clicks, selection, pathname, href):
    """Open the share modal with a generated link, or close it.

    Shares the searchbar *selection* (not the resolved ``repo-choices``) so an
    org stays an org. The clicked graph comes from ``ctx.triggered_id``.
    """
    triggered = ctx.triggered_id

    if triggered == "share-modal-close":
        return False, "", "", ""

    # Pattern inputs can fire with all-None on layout changes; ignore those.
    if not isinstance(triggered, dict) or not any(c for c in (share_clicks or []) if c):
        raise dash.exceptions.PreventUpdate

    if not selection:
        return True, "", "Run a search (select repositories) before sharing.", ""

    try:
        url = _build_share_url(selection, pathname, href, triggered.get("anchor"))
    except SQLAlchemyError:
        logging.exception("SHARE: Could not resolve organizations from CollectOSS")
        return True, "", "Unable to create a share link right now. Please retry.", ""
    if url is None:
        return True, "", "This selection is too large to share as a link. Try fewer repositories.", ""
    return True, url, "", ""


# Clipboard copy runs client-side (dcc.Clipboard has render quirks). Returning
# the writeText promise reports the true outcome instead of assuming success;
# navigator.clipboard is undefined on insecure (HTTP) contexts.
clientside_callback(
    """
    function(n_clicks, url) {
        if (!n_clicks || !url) { return window.dash_clientside.no_update; }
        var fallback = "Copy failed — press Ctrl/Cmd+C to copy the selected link.";
        if (!navigator.clipboard) { return fallback; }
        return navigator.clipboard.writeText(url)
            .then(function () { return "Link copied to clipboard!"; })
            .catch(function () { return fallback; });
    }
    """,
    Output("share-status-message", "children", allow_duplicate=True),
    Input("share-copy-button", "n_clicks"),
    State("share-url-display", "value"),
    prevent_initial_call=True,
)


@callback(
    Output("share-loaded-state", "data"),
    Output("share-load-alert", "is_open"),
    Output("share-load-alert", "children"),
    Input("url", "search"),
    State("url", "hash"),
    prevent_initial_call=False,
)
def handle_share_url(search, url_hash):
    """Resolve a ``?state=`` URL into a payload for the load pipeline.

    The only callback reading ``url.search``; it writes only to its own store
    and alert, so it is safe to run alongside Dash's page routing on load.
    """
    raw_state = url_utils.extract_url_params(search).get("state")
    if not raw_state:
        raise dash.exceptions.PreventUpdate  # normal navigation, no share params

    state = url_state.decode_state(raw_state)
    if state is None:
        return None, True, "This shared link is in an outdated or invalid format."

    repo_ids = state.get("repo_ids", [])
    org_ids = state.get("org_ids", [])
    try:
        options, values, missing = _resolve_selection(repo_ids, org_ids)
    except SQLAlchemyError:
        logging.exception("SHARE: Could not resolve organizations from CollectOSS")
        return None, True, "Unable to open this shared link right now. Please reload to retry."

    if not values:
        return None, True, "None of the repositories/organizations in this link are available on this instance."

    payload = {"options": options, "values": values}
    warnings = []

    # A renamed/removed graph still loads the shared selection; only the
    # scroll target is gone.
    anchor = (url_hash or "").lstrip("#")
    if anchor and anchor not in VisualizationAIO.anchors:
        warnings.append("The graph referenced by this link no longer exists.")

    if missing:
        total = len(repo_ids) + len(org_ids)
        warnings.append(
            f"Loaded {len(values)} of {total} selections. {len(missing)} are no longer available on this instance."
        )

    return payload, bool(warnings), " ".join(warnings)


@callback(
    Output("projects", "data", allow_duplicate=True),
    Output("projects", "value"),
    Output("search-button", "n_clicks"),
    Input("share-loaded-state", "data"),
    State("search-button", "n_clicks"),
    prevent_initial_call=True,
)
def apply_share_state(loaded, current_clicks):
    """Feed a loaded share payload into the existing search pipeline.

    Sets the searchbar selection and bumps ``search-button.n_clicks`` so
    ``multiselect_values_to_repo_ids`` populates ``repo-choices`` exactly as a
    manual search would. ``projects.data`` needs ``allow_duplicate=True``; its
    base writer fires on a disjoint trigger (``searchValue``), so no race.
    """
    if not loaded or not loaded.get("values"):
        raise dash.exceptions.PreventUpdate

    return loaded["options"], loaded["values"], (current_clicks or 0) + 1
