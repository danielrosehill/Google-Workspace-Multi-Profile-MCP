"""Live acceptance check for phase 3 Gmail tools: labels, filters, label changes and batch threads.

    GWMP_CONFIG_DIR=... uv run python scripts/live_check_phase3.py --profile personal

Self-contained and self-cleaning. It sends nothing: it labels the newest message the account sent to
itself, and creates only objects named after the run tag, which it deletes at the end.

1. list_profiles; list_gmail_labels (full, compact, user-only).
2. manage_gmail_label: create `gwmp-live/<tag>` with a palette color, then update the name (the color is
   kept), then clear_color.
3. modify_gmail_message_labels and batch_modify_gmail_message_labels (verify=true, plus one bogus id ->
   not_found) on the newest self-sent message, then remove the label again.
4. get_gmail_threads_content_batch on that message's thread, plus one bogus thread id -> errors.
5. manage_gmail_filter: create (from an .invalid address -> add the test label), list (the label name is
   resolved), update (new id, old one gone), apply dry_run (0 matched), delete.
6. Cleanup: delete the test label. Cleanup also runs on failure.
Prints one JSON object; exit code 0 only if every check passed.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import time
from pathlib import Path

from live_check_phase2 import _is_error, _payload
from mcp import Client

from gwmp.server import App, create_server

TAG = time.strftime("%Y%m%d%H%M%S")
LABEL = f"gwmp-live/{TAG}"
FILTER_FROM = f"gwmp-live-{TAG}@example.invalid"


async def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--profile", required=True)
    args = ap.parse_args()

    app = App()
    prof = app.router.profile(args.profile)
    gmail = app.service(prof, "gmail", "v1")
    report: dict = {"profile": prof.name, "tag": TAG, "steps": {}, "checks": {}}
    checks = report["checks"]
    server = create_server(app)
    label_id = None
    filter_ids: list[str] = []

    async def call(client, name: str, arguments: dict, profile: bool = True) -> dict:
        res = await client.call_tool(name, ({"profile": prof.name} if profile else {}) | arguments)
        out = _payload(res)
        # Keep the report readable: thread bodies and full label lists are summarised, not dumped.
        report["steps"][f"{name}#{len(report['steps'])}"] = (
            {k: (f"<{len(v)} items>" if isinstance(v, list) and len(v) > 5 else v) for k, v in out.items()}
            if isinstance(out, dict) else out)
        if _is_error(res):
            raise RuntimeError(f"{name} failed: {out}")
        return out

    async with Client(server) as client:
        try:
            lp = await call(client, "list_profiles", {}, profile=False)
            checks["list_profiles_has_profile"] = prof.name in [p["profile"] for p in lp["profiles"]]

            full = await call(client, "list_gmail_labels", {})
            compact = await call(client, "list_gmail_labels", {"compact": True})
            user_only = await call(client, "list_gmail_labels", {"include_system": False})
            ids = {lab["id"] for lab in full["labels"]}
            checks["labels_list_has_inbox"] = "INBOX" in ids
            checks["labels_compact_shape"] = all(set(lab) == {"id", "name"} for lab in compact["labels"])
            checks["labels_user_only"] = all(lab["type"] == "user" for lab in user_only["labels"])

            cr = await call(client, "manage_gmail_label", {"action": "create", "name": LABEL,
                                                           "background_color": "#16a765", "text_color": "#ffffff"})
            label_id = cr["label"]["id"]
            checks["label_created_with_color"] = cr["label"].get("color", {}).get("backgroundColor") == "#16a765"
            up = await call(client, "manage_gmail_label", {"action": "update", "label_id": label_id,
                                                           "name": LABEL + "-renamed"})
            checks["label_rename_keeps_color"] = (up["label"]["name"] == LABEL + "-renamed"
                                                  and up["label"].get("color", {}).get("backgroundColor") == "#16a765")
            cl = await call(client, "manage_gmail_label", {"action": "update", "label_id": label_id,
                                                           "clear_color": True})
            checks["label_clear_color"] = "color" not in cl["label"]

            found = gmail.users().messages().list(userId="me", q=f"from:me to:{prof.email}", maxResults=1).execute()
            mid = found["messages"][0]["id"]
            tid = found["messages"][0]["threadId"]
            one = await call(client, "modify_gmail_message_labels", {"message_id": mid, "add_label_ids": [label_id]})
            checks["modify_adds_label"] = label_id in one["label_ids"]
            batch = await call(client, "batch_modify_gmail_message_labels", {
                "message_ids": [mid, "0000000000000000"], "remove_label_ids": [label_id]})
            checks["batch_modify_verified"] = batch["changed"] == [mid] and batch["not_found"] == ["0000000000000000"]

            th = await call(client, "get_gmail_threads_content_batch", {"thread_ids": [tid, "0000000000000000"]})
            checks["threads_batch"] = (th["count"] == 1 and th["threads"][0]["message_count"] >= 1
                                       and len(th["errors"]) == 1)

            fc = await call(client, "manage_gmail_filter", {"action": "create", "criteria": {"from": FILTER_FROM},
                                                            "filter_action": {"addLabelIds": [label_id]}})
            fid = fc["filter"]["id"]
            filter_ids.append(fid)
            fl = await call(client, "list_gmail_filters", {})
            mine = [f for f in fl["filters"] if f["id"] == fid]
            checks["filter_listed_with_label_name"] = bool(mine) and mine[0].get("label_names", {}).get(
                "addLabelIds") == [LABEL + "-renamed"]
            fu = await call(client, "manage_gmail_filter", {"action": "update", "filter_id": fid,
                                                            "filter_action": {"addLabelIds": [label_id],
                                                                              "removeLabelIds": ["INBOX"]}})
            new_fid = fu["filter"]["id"]
            filter_ids.append(new_fid)
            fl2 = await call(client, "list_gmail_filters", {})
            ids2 = {f["id"] for f in fl2["filters"]}
            checks["filter_update_recreated"] = new_fid != fid and new_fid in ids2 and fid not in ids2
            fa = await call(client, "manage_gmail_filter", {"action": "apply", "filter_id": new_fid, "dry_run": True})
            checks["filter_apply_dry_run"] = fa["matched"] == 0 and fa["applied"] == 0 and fa["query"] == (
                f"from:{FILTER_FROM}")
            fd = await call(client, "manage_gmail_filter", {"action": "delete", "filter_id": new_fid})
            checks["filter_deleted"] = fd["deleted"]["id"] == new_fid
        except Exception as e:
            report["error"] = f"{type(e).__name__}: {e}"
        finally:
            cleanup = {}
            existing = {f["id"] for f in gmail.users().settings().filters().list(userId="me").execute().get(
                "filter", []) or []}
            for f in filter_ids:
                if f in existing:
                    gmail.users().settings().filters().delete(userId="me", id=f).execute()
                    cleanup[f"filter {f}"] = "deleted in cleanup"
            if label_id:
                gmail.users().labels().delete(userId="me", id=label_id).execute()
                cleanup["label"] = f"deleted {label_id}"
            report["cleanup"] = cleanup

    ok = "error" not in report and all(checks.values())
    print(json.dumps(report, ensure_ascii=False, indent=1, default=str))
    return 0 if ok else 1


if __name__ == "__main__":
    os.environ.setdefault("GWMP_FILES_DIR", str(Path(os.environ.get("GWMP_CONFIG_DIR", ".")) / "files"))
    raise SystemExit(asyncio.run(main()))
