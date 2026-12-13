"""Test doubles shared by the tests (imported as `fakes`; tests/ is on sys.path)."""


# ---------------------------------------------------------------- a fake Gmail service

import base64

_RESOURCES = {"users", "messages", "drafts", "threads", "settings", "sendAs", "attachments", "labels", "filters"}


def b64u(data: bytes | str) -> str:
    if isinstance(data, str):
        data = data.encode("utf-8")
    return base64.urlsafe_b64encode(data).decode("ascii")


def make_msg(mid, thread="t1", headers=None, text=None, html=None, attachments=(), labels=("INBOX",)):
    """A Gmail API `format=full` message. attachments: (filename, mime, attachment_id, size)."""
    parts = []
    if text is not None:
        parts.append({"mimeType": "text/plain", "filename": "", "body": {"data": b64u(text)}})
    if html is not None:
        parts.append({"mimeType": "text/html", "filename": "", "body": {"data": b64u(html)}})
    body = {"mimeType": "multipart/alternative", "filename": "", "body": {}, "parts": parts}
    payload = {"mimeType": "multipart/mixed", "filename": "", "body": {}, "parts": [body] + [
        {"mimeType": mt, "filename": fn, "body": {"attachmentId": aid, "size": size}}
        for fn, mt, aid, size in attachments]}
    payload["headers"] = [{"name": k, "value": v} for k, v in (headers or {}).items()]
    return {"id": mid, "threadId": thread, "labelIds": list(labels), "snippet": f"snippet {mid}", "payload": payload}


class _Exec:
    def __init__(self, fn):
        self.fn = fn

    def execute(self):
        return self.fn()


class _Res:
    def __init__(self, fake, path):
        self._fake, self._path = fake, path

    def __getattr__(self, name):
        if name in _RESOURCES:
            return lambda: _Res(self._fake, self._path + [name])
        return lambda **kw: _Exec(lambda: self._fake.handle(".".join(self._path), name, kw))


class FakeGmail:
    """Stand-in for googleapiclient's Gmail service. Records every call in `calls`."""

    def __init__(self, signature="", send_as=None, send_as_error=None, messages=None, threads=None, drafts=None,
                 attachments=None, raw=None, list_ids=None):
        self.send_as = send_as if send_as is not None else [
            {"sendAsEmail": "me@example.org", "isPrimary": True, "isDefault": True, "signature": signature,
             "verificationStatus": "accepted"}]
        self.send_as_error = send_as_error
        self.messages_ = messages or {}
        self.threads_ = threads or {}
        self.drafts_ = drafts or {}
        self.attachments_ = attachments or {}
        self.raw_ = raw or {}
        self.list_ids = list_ids or []
        self.calls = []
        self.sent = []
        self.drafted = []
        self.deleted = []

    def users(self):
        return _Res(self, ["users"])

    def handle(self, path, method, kw):
        self.calls.append((path, method, kw))
        if (path, method) == ("users.messages", "send"):
            self.sent.append(kw["body"])
            return {"id": "m1", "threadId": kw["body"].get("threadId", "t1")}
        if (path, method) in (("users.drafts", "create"), ("users.drafts", "update")):
            self.drafted.append(kw["body"]["message"])
            return {"id": kw.get("id", "d1"), "message": {"id": "m2", "threadId": kw["body"]["message"].get("threadId",
                                                                                                         "t9")}}
        if (path, method) == ("users.drafts", "get"):
            return self.drafts_[kw["id"]]
        if (path, method) == ("users.messages", "get"):
            if kw.get("format") == "raw":
                return {"raw": b64u(self.raw_[kw["id"]])}
            return self.messages_[kw["id"]]
        if (path, method) == ("users.threads", "get"):
            return self.threads_[kw["id"]]
        if (path, method) == ("users.messages.attachments", "get"):
            return {"data": b64u(self.attachments_[kw["id"]])}
        if (path, method) == ("users.settings.sendAs", "list"):
            if self.send_as_error:
                raise self.send_as_error
            return {"sendAs": self.send_as}
        if (path, method) == ("users.messages", "list"):
            start = int(kw.get("pageToken") or 0)
            ids = self.list_ids[start : start + kw["maxResults"]]
            nxt = start + kw["maxResults"]
            return {"messages": [{"id": i} for i in ids], **({"nextPageToken": str(nxt)}
                                                              if nxt < len(self.list_ids) else {})}
        if (path, method) == ("users.messages", "batchDelete"):
            self.deleted += kw["body"]["ids"]
            return {}
        raise AssertionError(f"unexpected call {path}.{method}({kw})")


class FakeHttpError(Exception):
    def __init__(self, status, content=b""):
        super().__init__(f"HTTP {status}")
        self.resp = type("R", (), {"status": status})()
        self.content = content
