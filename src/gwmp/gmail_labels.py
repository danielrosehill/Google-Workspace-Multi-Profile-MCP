"""Gmail labels, filters, message label changes and batch thread reads (direct Gmail API).

Ported from the previous server (taylorwilsdon/google_workspace_mcp fork, `gmail/gmail_tools.py` and
`gmail_helpers.py`) with the same tool names and parameters. Results are JSON objects, not text.

Scopes: labels need gmail.labels or gmail.modify; message label changes need gmail.modify; filters
need gmail.settings.basic, and `manage_gmail_filter(action="apply")` also gmail.modify.
"""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
from typing import Any

from . import gmail_read

# Gmail accepts label colours only from this palette (users.labels LabelColor, synchronised with the
# previous server's set, Gmail discovery revision 20260824) and answers anything else with a bare 400.
GMAIL_LABEL_COLORS = frozenset({
    "#000000", "#007286", "#04502e", "#076239", "#083018", "#094228", "#0b4f30", "#0b804b", "#0d3472", "#0d3b44",
    "#149e60", "#16a765", "#16a766", "#1a764d", "#1c4587", "#1e53b8", "#202124", "#285bac", "#2a9c68", "#2da2bb",
    "#3c78d8", "#3d188e", "#3dc789", "#41236d", "#42d692", "#434343", "#43d692", "#44b984", "#464646", "#4986e7",
    "#4a86e8", "#521d28", "#54240e", "#594c05", "#633e04", "#653e9b", "#662e37", "#666666", "#684e07", "#68dfa9",
    "#6d9eeb", "#711a36", "#757575", "#7858c3", "#7a2e0b", "#7a4706", "#822111", "#83334c", "#89d3b2", "#8a1c0a",
    "#8e63ce", "#98d7e4", "#994a64", "#999999", "#a0eac9", "#a2dcc1", "#a46a21", "#a479e2", "#a4c2f4", "#aa8831",
    "#ac2b16", "#b3efd3", "#b65775", "#b694e8", "#b6cff5", "#b99aff", "#b9e4d0", "#c2185b", "#c2c2c2", "#c6f3de",
    "#c9daf8", "#cc3a21", "#cca6ac", "#cccccc", "#cf8933", "#d0bcf1", "#d5ae49", "#d93025", "#e07798", "#e3d7ff",
    "#e4d7f5", "#e66550", "#e7e7e7", "#eaa041", "#ebdbde", "#efa093", "#efefef", "#f2b2a8", "#f2c960", "#f3f3f3",
    "#f691b2", "#f691b3", "#f6c5be", "#f7a7c0", "#fad165", "#fb4c2f", "#fbc8d9", "#fbd3e0", "#fbe983", "#fcda83",
    "#fcdee8", "#fce8b3", "#fdedc1", "#fef1d1", "#ff7537", "#ffad46", "#ffad47", "#ffbc6b", "#ffc8af", "#ffd6a2",
    "#ffdeb5", "#ffe6c7", "#ffffff",
})
BATCH_MODIFY_LIMIT = 1000  # users.messages.batchModify
FILTER_APPLY_DEFAULT_MAX_MESSAGES = 5000
THREAD_BATCH_LIMIT = 100
GMAIL_MODIFY_SCOPE = "https://www.googleapis.com/auth/gmail.modify"
GMAIL_FULL_SCOPE = "https://mail.google.com/"


async def _x(req: Any) -> Any:
    return await asyncio.to_thread(req.execute)


# ---------------------------------------------------------------- labels


def _validate_color(field: str, value: str) -> str:
    v = value.strip().lower()
    if v not in GMAIL_LABEL_COLORS:
        raise ValueError(f"{field} {value!r} is not a Gmail label color. Gmail accepts only its own palette of "
                         f"{len(GMAIL_LABEL_COLORS)} colors: "
                         "https://developers.google.com/gmail/api/reference/rest/v1/users.labels#Label")
    return v


def build_label_color(background_color: str | None, text_color: str | None) -> dict[str, str] | None:
    if background_color is None and text_color is None:
        return None
    if background_color is None or text_color is None:
        raise ValueError("background_color and text_color must be set together (Gmail requires both).")
    return {"backgroundColor": _validate_color("background_color", background_color),
            "textColor": _validate_color("text_color", text_color)}


def _label_out(lab: Mapping[str, Any]) -> dict[str, Any]:
    out = {"id": lab.get("id"), "name": lab.get("name"), "type": lab.get("type")}
    for k_api, k_out in (("labelListVisibility", "label_list_visibility"),
                         ("messageListVisibility", "message_list_visibility"),
                         ("color", "color"), ("messagesTotal", "messages_total"),
                         ("messagesUnread", "messages_unread")):
        if lab.get(k_api) is not None:
            out[k_out] = lab[k_api]
    return out


async def list_gmail_labels(*, gmail_service: Any, prefix: str | None = None, compact: bool = False,
                            include_system: bool = True) -> dict:
    labels = (await _x(gmail_service.users().labels().list(userId="me"))).get("labels", []) or []
    if not include_system:
        labels = [lab for lab in labels if lab.get("type") != "system"]
    if prefix:
        labels = [lab for lab in labels if (lab.get("name") or "").startswith(prefix)]
    labels = sorted(labels, key=lambda lab: (lab.get("type") != "system", lab.get("name") or ""))
    if compact:
        return {"count": len(labels), "labels": [{"id": lab.get("id"), "name": lab.get("name")}
                                                 for lab in sorted(labels, key=lambda lab: lab.get("name") or "")]}
    return {"count": len(labels), "labels": [_label_out(lab) for lab in labels]}


async def manage_gmail_label(*, gmail_service: Any, action: str, name: str | None = None,
                             label_id: str | None = None, label_list_visibility: str | None = None,
                             message_list_visibility: str | None = None, background_color: str | None = None,
                             text_color: str | None = None, clear_color: bool = False) -> dict:
    labels = gmail_service.users().labels()
    if action == "create" and not name:
        raise ValueError("Label name is required for create.")
    if action in ("update", "delete") and not label_id:
        raise ValueError("label_id is required for update and delete.")
    if clear_color and (background_color or text_color):
        raise ValueError("clear_color cannot be combined with background_color or text_color.")
    if clear_color and action != "update":
        raise ValueError("clear_color applies to update only.")
    color = build_label_color(background_color, text_color) if action in ("create", "update") else None

    if action == "create":
        body: dict[str, Any] = {"name": name,
                                "labelListVisibility": label_list_visibility or "labelShow",
                                "messageListVisibility": message_list_visibility or "show"}
        if color:
            body["color"] = color
        created = await _x(labels.create(userId="me", body=body))
        return {"action": "create", "label": _label_out(created)}
    if action == "update":
        cur = await _x(labels.get(userId="me", id=label_id))
        body = {"id": label_id, "name": name or cur.get("name"),
                "labelListVisibility": label_list_visibility or cur.get("labelListVisibility"),
                "messageListVisibility": message_list_visibility or cur.get("messageListVisibility")}
        body = {k: v for k, v in body.items() if v is not None}
        if color:
            body["color"] = color
        elif not clear_color and cur.get("color"):
            body["color"] = cur["color"]
        # labels.update replaces the label, so an omitted color is removed: that is how clear_color works.
        updated = await _x(labels.update(userId="me", id=label_id, body=body))
        return {"action": "update", "label": _label_out(updated)}
    if action == "delete":
        cur = await _x(labels.get(userId="me", id=label_id))
        await _x(labels.delete(userId="me", id=label_id))
        return {"action": "delete", "deleted": {"id": label_id, "name": cur.get("name")}}
    raise ValueError(f"Invalid action {action!r}: create, update or delete.")


# ---------------------------------------------------------------- message labels


def _require_changes(add: list[str] | None, remove: list[str] | None) -> None:
    if not add and not remove:
        raise ValueError("At least one of add_label_ids or remove_label_ids must be provided.")


async def modify_gmail_message_labels(*, gmail_service: Any, message_id: str, add_label_ids: list[str] | None = None,
                                      remove_label_ids: list[str] | None = None) -> dict:
    _require_changes(add_label_ids, remove_label_ids)
    body: dict[str, Any] = {}
    if add_label_ids:
        body["addLabelIds"] = list(add_label_ids)
    if remove_label_ids:
        body["removeLabelIds"] = list(remove_label_ids)
    res = await _x(gmail_service.users().messages().modify(userId="me", id=message_id, body=body))
    return {"message_id": message_id, "added": add_label_ids or [], "removed": remove_label_ids or [],
            "label_ids": res.get("labelIds", [])}


async def batch_modify_gmail_message_labels(*, gmail_service: Any, message_ids: list[str],
                                            add_label_ids: list[str] | None = None,
                                            remove_label_ids: list[str] | None = None, verify: bool = True) -> dict:
    """MESSAGE ids. Gmail's batchModify returns nothing and silently skips unknown ids, so with verify=True
    each message is read back and reported as changed, unchanged or not_found."""
    _require_changes(add_label_ids, remove_label_ids)
    ids = [m for m in dict.fromkeys(message_ids or []) if m]
    if not ids:
        raise ValueError("No message IDs provided.")
    add, remove = list(add_label_ids or []), list(remove_label_ids or [])
    body: dict[str, Any] = {}
    if add:
        body["addLabelIds"] = add
    if remove:
        body["removeLabelIds"] = remove
    msgs = gmail_service.users().messages()
    for i in range(0, len(ids), BATCH_MODIFY_LIMIT):
        await _x(msgs.batchModify(userId="me", body={"ids": ids[i:i + BATCH_MODIFY_LIMIT], **body}))
    out: dict[str, Any] = {"requested": len(ids), "added": add, "removed": remove, "verified": verify}
    if not verify:
        return out
    changed, unchanged, not_found = [], [], []
    for mid in ids:
        try:
            m = await _x(msgs.get(userId="me", id=mid, format="minimal"))
        except Exception as e:  # 404 for an unknown id
            if getattr(getattr(e, "resp", None), "status", None) in (400, 404):
                not_found.append(mid)
                continue
            raise
        have = set(m.get("labelIds") or [])
        ok = all(a in have for a in add) and not any(r in have for r in remove)
        (changed if ok else unchanged).append(mid)
    out.update({"changed": changed, "unchanged": unchanged, "not_found": not_found})
    return out


# ---------------------------------------------------------------- filters


def _quote_term(value: Any) -> str:
    text = str(value).strip()
    return f"({text})" if " " in text else text


def filter_criteria_to_query(criteria: Mapping[str, Any]) -> str:
    """Gmail filter criteria -> the equivalent search query (from, to, subject, query, negatedQuery,
    hasAttachment, size). excludeChats has no operator and is ignored (reported by the caller)."""
    parts: list[str] = []
    for key in ("from", "to", "subject"):
        if criteria.get(key):
            parts.append(f"{key}:{_quote_term(criteria[key])}")
    if criteria.get("query"):
        parts.append(f"({criteria['query']})")
    if criteria.get("negatedQuery"):
        parts.append(f"-({criteria['negatedQuery']})")
    if criteria.get("hasAttachment"):
        parts.append("has:attachment")
    if criteria.get("size"):
        op = criteria.get("sizeComparison")
        if op not in ("larger", "smaller"):
            raise ValueError(f"size criteria need sizeComparison 'larger' or 'smaller' (got {op!r})")
        parts.append(f"{op}:{int(criteria['size'])}")
    return " ".join(parts)


async def list_gmail_filters(*, gmail_service: Any, labels_by_id: Mapping[str, str] | None = None) -> dict:
    res = await _x(gmail_service.users().settings().filters().list(userId="me"))
    filters = res.get("filter", []) or []
    out = []
    for f in filters:
        item = {"id": f.get("id"), "criteria": f.get("criteria", {}), "action": f.get("action", {})}
        if labels_by_id:
            act = item["action"]
            names = {k: [labels_by_id.get(i, i) for i in act.get(k, [])]
                     for k in ("addLabelIds", "removeLabelIds") if act.get(k)}
            if names:
                item["label_names"] = names
        out.append(item)
    return {"count": len(out), "filters": out}


async def apply_filter_to_existing(gmail_service: Any, criteria: Mapping[str, Any], filter_action: Mapping[str, Any],
                                   dry_run: bool, max_messages: int) -> dict:
    query = filter_criteria_to_query(criteria)
    if not query:
        raise ValueError("Filter criteria produce an empty search query; refusing.")
    add = list(filter_action.get("addLabelIds") or [])
    remove = list(filter_action.get("removeLabelIds") or [])
    notes: list[str] = []
    if filter_action.get("forward"):
        notes.append("Forwarding is not applied to existing mail.")
    if criteria.get("excludeChats"):
        notes.append("excludeChats has no search equivalent and was ignored.")
    if not add and not remove:
        notes.append("The filter has no label actions; nothing to apply.")
    msgs = gmail_service.users().messages()
    ids: list[str] = []
    page: str | None = None
    while len(ids) < max_messages:
        params: dict[str, Any] = {"userId": "me", "q": query, "maxResults": 500}
        if page:
            params["pageToken"] = page
        r = await _x(msgs.list(**params))
        ids.extend(m["id"] for m in r.get("messages") or [])
        page = r.get("nextPageToken")
        if not page:
            break
    truncated = len(ids) > max_messages or bool(page)
    ids = ids[:max_messages]
    applied = 0
    if not dry_run and ids and (add or remove):
        body: dict[str, Any] = {}
        if add:
            body["addLabelIds"] = add
        if remove:
            body["removeLabelIds"] = remove
        for i in range(0, len(ids), BATCH_MODIFY_LIMIT):
            chunk = ids[i:i + BATCH_MODIFY_LIMIT]
            await _x(msgs.batchModify(userId="me", body={"ids": chunk, **body}))
            applied += len(chunk)
    return {"query": query, "matched": len(ids), "truncated": truncated, "applied": applied, "dry_run": dry_run,
            "add": add, "remove": remove, "notes": notes}


async def manage_gmail_filter(*, gmail_service: Any, scopes: list[str], action: str,
                              criteria: dict[str, Any] | None = None, filter_action: dict[str, Any] | None = None,
                              filter_id: str | None = None, dry_run: bool = False,
                              max_messages: int = FILTER_APPLY_DEFAULT_MAX_MESSAGES) -> dict:
    act = (action or "").lower().strip()
    filters = gmail_service.users().settings().filters()
    if act == "create":
        if not criteria or not filter_action:
            raise ValueError("criteria and filter_action are required for create.")
        created = await _x(filters.create(userId="me", body={"criteria": criteria, "action": filter_action}))
        return {"action": "create", "filter": created}
    if act == "delete":
        if not filter_id:
            raise ValueError("filter_id is required for delete.")
        old = await _x(filters.get(userId="me", id=filter_id))
        await _x(filters.delete(userId="me", id=filter_id))
        return {"action": "delete", "deleted": old}
    if act == "update":
        if not filter_id:
            raise ValueError("filter_id is required for update.")
        if not criteria and not filter_action:
            raise ValueError("criteria and/or filter_action are required for update.")
        # No update endpoint: create the new filter FIRST, then delete the old one, so a failure never leaves
        # the mailbox without the rule.
        old = await _x(filters.get(userId="me", id=filter_id))
        body = {"criteria": dict(criteria) if criteria else old.get("criteria", {}),
                "action": dict(filter_action) if filter_action else old.get("action", {})}
        created = await _x(filters.create(userId="me", body=body))
        try:
            await _x(filters.delete(userId="me", id=filter_id))
        except Exception as e:
            raise RuntimeError(f"Created the new filter {created.get('id')} but could not delete the old filter "
                               f"{filter_id}: both are active now. Delete {filter_id} manually. Cause: {e}") from e
        created.setdefault("criteria", body["criteria"])
        created.setdefault("action", body["action"])
        return {"action": "update", "old_filter_id": filter_id, "filter": created,
                "note": "Gmail has no filter update API: the filter was recreated and its ID changed."}
    if act == "apply":
        if GMAIL_MODIFY_SCOPE not in scopes and GMAIL_FULL_SCOPE not in scopes:
            raise PermissionError("apply needs the gmail.modify scope to change existing messages; add it to the "
                                  "account's scopes and re-run `gwmp auth`.")
        if max_messages < 1:
            raise ValueError("max_messages must be at least 1.")
        if filter_id:
            existing = await _x(filters.get(userId="me", id=filter_id))
            criteria, filter_action = existing.get("criteria", {}), existing.get("action", {})
        if not criteria or not filter_action:
            raise ValueError("apply needs filter_id, or both criteria and filter_action.")
        res = await apply_filter_to_existing(gmail_service, criteria, filter_action, dry_run, max_messages)
        return {"action": "apply", "filter_id": filter_id, **res}
    raise ValueError(f"Invalid action {action!r}: create, delete, update or apply.")


# ---------------------------------------------------------------- threads


async def get_gmail_threads_content_batch(*, gmail_service: Any, thread_ids: list[str],
                                          body_format: str = "text") -> dict:
    """Several threads by ID. A failing ID is reported in `errors`; the others are still returned.
    body_format 'raw' returns each message's decoded raw MIME (as get_gmail_message_content does)."""
    ids = [t for t in dict.fromkeys(thread_ids or []) if t]
    if not ids:
        raise ValueError("No thread IDs provided")
    if len(ids) > THREAD_BATCH_LIMIT:
        raise ValueError(f"At most {THREAD_BATCH_LIMIT} thread IDs per call (got {len(ids)}).")
    threads, errors = [], []
    for tid in ids:
        try:
            t = await _x(gmail_service.users().threads().get(userId="me", id=tid, format="full"))
            msgs = []
            for m in t.get("messages", []) or []:
                if body_format == "raw":
                    # Reuse the single-message reader so raw output is identical to get_gmail_message_content.
                    from .gmail_native import get_gmail_message_content
                    msgs.append(await get_gmail_message_content(gmail_service=gmail_service, message_id=m["id"],
                                                                body_format="raw"))
                else:
                    msgs.append(gmail_read.message_result(m, body_format="html" if body_format == "html" else "text"))
            threads.append({"thread_id": tid, "subject": msgs[0].get("subject") if msgs else None,
                            "message_count": len(msgs), "messages": msgs})
        except Exception as e:
            errors.append({"thread_id": tid, "error": str(e)})
    return {"count": len(threads), "threads": threads, "errors": errors}
