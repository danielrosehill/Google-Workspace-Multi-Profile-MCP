"""Labels, filters, message label changes and batch thread reads (gmail_labels.py)."""

import asyncio

import pytest
from fakes import FakeGmail, FakeHttpError, make_msg

from gwmp import gmail_labels as gl

MODIFY = ["https://www.googleapis.com/auth/gmail.modify"]


class LabelGmail(FakeGmail):
    def __init__(self, **kw):
        super().__init__(**kw)
        self.labels = {"INBOX": {"id": "INBOX", "name": "INBOX", "type": "system"},
                       "Label_1": {"id": "Label_1", "name": "Clients/Acme", "type": "user",
                                   "color": {"backgroundColor": "#fb4c2f", "textColor": "#ffffff"}},
                       "Label_2": {"id": "Label_2", "name": "Bills", "type": "user"}}
        self.filters = {"F1": {"id": "F1", "criteria": {"from": "billing@acme.example"},
                               "action": {"addLabelIds": ["Label_2"], "removeLabelIds": ["INBOX"]}}}
        self.msg_labels = {"m1": ["INBOX"], "m2": ["INBOX"]}
        self.modified = []
        self.fail_filter_delete = False

    def handle(self, path, method, kw):
        if path == "users.labels":
            self.calls.append((path, method, kw))
            if method == "list":
                return {"labels": list(self.labels.values())}
            if method == "get":
                return self.labels[kw["id"]]
            if method == "create":
                lab = {"id": "Label_9", "type": "user", **kw["body"]}
                self.labels["Label_9"] = lab
                return lab
            if method == "update":
                self.labels[kw["id"]] = {"type": "user", **kw["body"]}
                return self.labels[kw["id"]]
            if method == "delete":
                self.labels.pop(kw["id"])
                return {}
        if path == "users.settings.filters":
            self.calls.append((path, method, kw))
            if method == "list":
                return {"filter": list(self.filters.values())}
            if method == "get":
                return self.filters[kw["id"]]
            if method == "create":
                f = {"id": f"F{len(self.filters) + 10}", **kw["body"]}
                self.filters[f["id"]] = f
                return dict(f)
            if method == "delete":
                if self.fail_filter_delete:
                    raise FakeHttpError(500)
                self.filters.pop(kw["id"])
                return {}
        if path == "users.messages" and method in ("modify", "batchModify"):
            self.calls.append((path, method, kw))
            ids = [kw["id"]] if method == "modify" else kw["body"]["ids"]
            self.modified.append((method, ids))
            for i in ids:
                if i not in self.msg_labels:
                    continue
                cur = [x for x in self.msg_labels[i] if x not in kw["body"].get("removeLabelIds", [])]
                cur += [x for x in kw["body"].get("addLabelIds", []) if x not in cur]
                self.msg_labels[i] = cur
            return {"id": ids[0], "labelIds": self.msg_labels.get(ids[0], [])}
        if path == "users.messages" and method == "get" and kw.get("format") == "minimal":
            self.calls.append((path, method, kw))
            if kw["id"] not in self.msg_labels:
                raise FakeHttpError(404)
            return {"id": kw["id"], "labelIds": self.msg_labels[kw["id"]]}
        return super().handle(path, method, kw)


def run(coro):
    return asyncio.run(coro)


def test_list_labels_filters_and_compact():
    g = LabelGmail()
    full = run(gl.list_gmail_labels(gmail_service=g))
    assert full["count"] == 3 and full["labels"][0]["id"] == "INBOX"
    assert run(gl.list_gmail_labels(gmail_service=g, include_system=False))["count"] == 2
    assert run(gl.list_gmail_labels(gmail_service=g, prefix="Clients/"))["labels"][0]["name"] == "Clients/Acme"
    assert run(gl.list_gmail_labels(gmail_service=g, compact=True))["labels"][0] == {"id": "Label_2", "name": "Bills"}


def test_create_label_defaults_and_color_validation():
    g = LabelGmail()
    out = run(gl.manage_gmail_label(gmail_service=g, action="create", name="New", background_color="#FB4C2F",
                                    text_color="#ffffff"))
    body = g.calls[-1][2]["body"]
    assert body["labelListVisibility"] == "labelShow" and body["color"]["backgroundColor"] == "#fb4c2f"
    assert out["label"]["id"] == "Label_9"
    with pytest.raises(ValueError, match="not a Gmail label color"):
        run(gl.manage_gmail_label(gmail_service=g, action="create", name="X", background_color="#123456",
                                  text_color="#ffffff"))
    with pytest.raises(ValueError, match="set together"):
        run(gl.manage_gmail_label(gmail_service=g, action="create", name="X", background_color="#fb4c2f"))
    with pytest.raises(ValueError, match="name is required"):
        run(gl.manage_gmail_label(gmail_service=g, action="create"))


def test_update_label_keeps_unspecified_fields_and_can_clear_color():
    g = LabelGmail()
    run(gl.manage_gmail_label(gmail_service=g, action="update", label_id="Label_1", name="Clients/ACME"))
    assert g.labels["Label_1"]["color"]["backgroundColor"] == "#fb4c2f"
    run(gl.manage_gmail_label(gmail_service=g, action="update", label_id="Label_1", clear_color=True))
    assert "color" not in g.labels["Label_1"] and g.labels["Label_1"]["name"] == "Clients/ACME"
    with pytest.raises(ValueError, match="label_id is required"):
        run(gl.manage_gmail_label(gmail_service=g, action="delete"))


def test_delete_label_reports_name():
    g = LabelGmail()
    out = run(gl.manage_gmail_label(gmail_service=g, action="delete", label_id="Label_2"))
    assert out["deleted"] == {"id": "Label_2", "name": "Bills"} and "Label_2" not in g.labels


def test_modify_single_message_needs_a_change():
    g = LabelGmail()
    out = run(gl.modify_gmail_message_labels(gmail_service=g, message_id="m1", remove_label_ids=["INBOX"]))
    assert out["label_ids"] == []
    with pytest.raises(ValueError, match="At least one"):
        run(gl.modify_gmail_message_labels(gmail_service=g, message_id="m1"))


def test_batch_modify_verifies_and_reports_unknown_ids(monkeypatch):
    monkeypatch.setattr(gl, "BATCH_MODIFY_LIMIT", 2)
    g = LabelGmail()
    g.msg_labels["m3"] = ["INBOX"]
    out = run(gl.batch_modify_gmail_message_labels(gmail_service=g, message_ids=["m1", "m2", "m3", "nope", "m1"],
                                                   add_label_ids=["Label_2"], remove_label_ids=["INBOX"]))
    assert [len(ids) for m, ids in g.modified] == [2, 2]  # chunked, de-duplicated
    assert out["changed"] == ["m1", "m2", "m3"] and out["not_found"] == ["nope"] and out["unchanged"] == []


def test_filter_criteria_to_query():
    q = gl.filter_criteria_to_query({"from": "a@b.c", "subject": "two words", "hasAttachment": True,
                                     "negatedQuery": "x", "size": 1000, "sizeComparison": "larger"})
    assert q == "from:a@b.c subject:(two words) -(x) has:attachment larger:1000"
    with pytest.raises(ValueError, match="sizeComparison"):
        gl.filter_criteria_to_query({"size": 5})


def test_list_filters_resolves_label_names():
    g = LabelGmail()
    out = run(gl.list_gmail_filters(gmail_service=g, labels_by_id={"Label_2": "Bills", "INBOX": "INBOX"}))
    assert out["filters"][0]["label_names"] == {"addLabelIds": ["Bills"], "removeLabelIds": ["INBOX"]}


def test_update_filter_creates_new_before_deleting_old():
    g = LabelGmail()
    out = run(gl.manage_gmail_filter(gmail_service=g, scopes=MODIFY, action="update", filter_id="F1",
                                     filter_action={"addLabelIds": ["Label_1"]}))
    seq = [(m, kw.get("id")) for p, m, kw in g.calls if p == "users.settings.filters"]
    assert seq == [("get", "F1"), ("create", None), ("delete", "F1")]
    assert out["filter"]["criteria"] == {"from": "billing@acme.example"} and "F1" not in g.filters


def test_update_filter_delete_failure_says_both_are_active():
    g = LabelGmail()
    g.fail_filter_delete = True
    with pytest.raises(RuntimeError, match="both are active"):
        run(gl.manage_gmail_filter(gmail_service=g, scopes=MODIFY, action="update", filter_id="F1",
                                   criteria={"from": "x@y.z"}))


def test_apply_filter_dry_run_then_real(monkeypatch):
    g = LabelGmail(list_ids=["m1", "m2"])
    dry = run(gl.manage_gmail_filter(gmail_service=g, scopes=MODIFY, action="apply", filter_id="F1", dry_run=True))
    assert dry["matched"] == 2 and dry["applied"] == 0 and g.modified == []
    assert dry["query"] == "from:billing@acme.example"
    real = run(gl.manage_gmail_filter(gmail_service=g, scopes=MODIFY, action="apply", filter_id="F1"))
    assert real["applied"] == 2 and g.msg_labels["m1"] == ["Label_2"]


def test_apply_needs_modify_scope_and_refuses_empty_query():
    g = LabelGmail()
    with pytest.raises(PermissionError, match="gmail.modify"):
        run(gl.manage_gmail_filter(gmail_service=g, scopes=["https://www.googleapis.com/auth/gmail.settings.basic"],
                                   action="apply", filter_id="F1"))
    with pytest.raises(ValueError, match="empty search query"):
        run(gl.manage_gmail_filter(gmail_service=g, scopes=MODIFY, action="apply", criteria={"excludeChats": True},
                                   filter_action={"addLabelIds": ["X"]}))


def test_create_filter_requires_both_parts():
    with pytest.raises(ValueError, match="required for create"):
        run(gl.manage_gmail_filter(gmail_service=LabelGmail(), scopes=MODIFY, action="create",
                                   criteria={"from": "a"}))


def test_threads_batch_reports_failures_and_keeps_others():
    t1 = {"id": "t1", "messages": [make_msg("a", headers={"Subject": "Hi"}, text="one"),
                                   make_msg("b", headers={"Subject": "Re: Hi"}, text="two")]}
    g = LabelGmail(threads={"t1": t1})
    out = run(gl.get_gmail_threads_content_batch(gmail_service=g, thread_ids=["t1", "missing", "t1"]))
    assert out["count"] == 1 and out["threads"][0]["message_count"] == 2 and out["threads"][0]["subject"] == "Hi"
    assert out["errors"][0]["thread_id"] == "missing"
    with pytest.raises(ValueError, match="No thread IDs"):
        run(gl.get_gmail_threads_content_batch(gmail_service=g, thread_ids=[]))


def test_palette_size_matches_previous_server():
    assert len(gl.GMAIL_LABEL_COLORS) == 113 and "#fb4c2f" in gl.GMAIL_LABEL_COLORS
