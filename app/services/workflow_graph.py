"""The built-in workflow graphs. Plain data: the migration seeds INQUIRY_APPROVAL_GRAPH, the engine validates graphs with
validate_graph(), and nothing here imports the database."""

from typing import Any

NODE_TYPES = ("trigger", "condition", "action", "human_approval", "delay", "end")

# The inquiry approval flow: record the request, tell the agency, wait for a human, tell the customer, finish.
INQUIRY_APPROVAL_GRAPH: dict[str, Any] = {
    "nodes": [
        {"id": "trigger", "type": "trigger", "next": "create_inquiry"},
        {"id": "create_inquiry", "type": "action", "action": "inquiry.create", "next": "notify_internal"},
        {
            "id": "notify_internal", "type": "action", "action": "notification.internal",
            "params": {"message": "New inquiry pending approval"}, "next": "wait_approval",
        },
        {
            "id": "wait_approval", "type": "human_approval", "timeout_hours": 48,
            "on_approved": "notify_customer_approved", "on_rejected": "notify_customer_rejected", "on_timeout": "auto_reject",
        },
        {"id": "notify_customer_approved", "type": "action", "action": "inquiry.notify_customer", "next": "end"},
        {"id": "notify_customer_rejected", "type": "action", "action": "inquiry.notify_rejection", "next": "end"},
        {
            "id": "auto_reject", "type": "action", "action": "inquiry.notify_rejection",
            "params": {"notes": "Délai de traitement dépassé"}, "next": "end",
        },
        {"id": "end", "type": "end"},
    ]
}

# Which keys of a node point to other nodes, per type: (required, optional)
_EDGES: dict[str, tuple[tuple[str, ...], tuple[str, ...]]] = {
    "trigger": (("next",), ()), "action": (("next",), ()), "delay": (("next",), ()), "condition": (("on_true", "on_false"), ()),
    "human_approval": (("on_approved", "on_rejected"), ("on_timeout",)), "end": ((), ()),
}


class InvalidGraph(ValueError):
    """The definition is not a runnable graph."""


def validate_graph(definition: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """The nodes by id, or InvalidGraph: unique ids, known types, exactly one trigger, every edge pointing at a node,
    approval nodes with the two decisions they must handle."""
    nodes = definition.get("nodes") if isinstance(definition, dict) else None
    if not isinstance(nodes, list) or not nodes:
        raise InvalidGraph("a workflow needs a non-empty list of nodes")
    by_id: dict[str, dict[str, Any]] = {}
    for node in nodes:
        if not isinstance(node, dict) or not isinstance(node.get("id"), str) or node.get("type") not in NODE_TYPES:
            raise InvalidGraph(f"invalid node: {node!r}")
        if node["id"] in by_id:
            raise InvalidGraph(f"duplicate node id {node['id']!r}")
        by_id[node["id"]] = node
    if sum(1 for n in nodes if n["type"] == "trigger") != 1:
        raise InvalidGraph("a workflow needs exactly one trigger node")
    for node in nodes:
        required, optional = _EDGES[node["type"]]
        for key in (*required, *optional):
            target = node.get(key)
            if target is None and key in required:
                raise InvalidGraph(f"node {node['id']!r} has no {key!r}")
            if target is not None and target not in by_id:
                raise InvalidGraph(f"node {node['id']!r}: {key} points to unknown node {target!r}")
        if node["type"] == "action" and not isinstance(node.get("action"), str):
            raise InvalidGraph(f"action node {node['id']!r} names no action")
    return by_id


def first_node_id(definition: dict[str, Any]) -> str:
    return next(n["id"] for n in definition["nodes"] if n["type"] == "trigger")
