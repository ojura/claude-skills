"""What render.py and verify.py read from a Code session's events (session-events.jsonl).

A message sent from claude.ai reaches the session as a user event sent by the client
(source "client") whose payload has bard_message_id, the claude.ai message uuid. A message
that the user recalls while it waits in the queue gets a control_request of subtype
cancel_async_message with the event's uuid as message_uuid; the session answers it with a
control_response that refers to the request's request_id. message_events() returns the
client's message events whose claude.ai uuid is missing from claude.ai's tree, recalled or
not, so that render.py can write them and verify.py can check them.
"""
from stream import read_events


def load(path, tree_uuids):
    """Return (message events missing from the tree, created_at of the first event).

    Each message event is a dict: sequence_num, created_at, received_at, uuid,
    bard_message_id, timestamp (the payload's), priority, content (the message content),
    file_attachments, and recall: None, or the cancel request's sequence_num and the
    response's sequence_num and body."""
    messages, requests, responses, first = [], {}, {}, None
    for e in read_events(path):
        first = first or e.get("created_at")
        p = e.get("payload") or {}
        t = e.get("event_type")
        if t == "user" and e.get("source") == "client" and p.get("bard_message_id") \
                and p["bard_message_id"] not in tree_uuids:
            msg = p.get("message") or {}
            messages.append({"sequence_num": e["sequence_num"], "created_at": e.get("created_at"),
                             "received_at": e.get("received_at"), "uuid": p.get("uuid"),
                             "bard_message_id": p["bard_message_id"], "timestamp": p.get("timestamp"),
                             "priority": p.get("priority"), "content": msg.get("content"),
                             "file_attachments": p.get("file_attachments") or []})
        elif t == "control_request" and (p.get("request") or {}).get("subtype") == "cancel_async_message":
            requests[p["request"].get("message_uuid")] = (e["sequence_num"], p.get("request_id"))
        elif t == "control_response":
            r = p.get("response") or {}
            responses[r.get("request_id")] = (e["sequence_num"], r)
    for m in messages:
        req = requests.get(m["uuid"])
        m["recall"] = None
        if req:
            seq, body = responses.get(req[1], (None, None))
            m["recall"] = {"request": req[0], "response": seq, "body": body}
    return messages, first


def recalled(m):
    """Whether the session answered the cancel request for message event m with cancelled: true."""
    body = (m.get("recall") or {}).get("body") or {}
    return (body.get("response") or {}).get("cancelled") is True
