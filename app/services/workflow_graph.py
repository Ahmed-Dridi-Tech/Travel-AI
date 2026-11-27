"""The built-in workflow graphs. Plain data: the migration seeds INQUIRY_APPROVAL_GRAPH, the engine validates graphs with
validate_graph(), and nothing here imports the database.

WorkflowDefinition.definition is JSON in one of two equivalent shapes (normalize_definition() turns the second into the first):

1. canonical, a list of nodes (what the engine runs and what the demo organization's workflow uses):
   {"nodes": [{"id": "start", "type": "trigger", "next": "check_vip"},
              {"id": "check_vip", "type": "condition", "expression": "context.customer_tier == 'vip'",
               "on_true": "approve_auto", "on_false": "human_review"},
              {"id": "human_review", "type": "human_approval", "timeout_hours": 24, "on_approved": "send_confirm", "on_rejected": "send_reject"},
              {"id": "approve_auto", "type": "action", "action": "update_inquiry_status", "params": {"status": "approved"}, "next": "send_confirm"},
              {"id": "send_confirm", "type": "action", "action": "send_whatsapp", "params": {"template": "booking_confirmed"}, "next": "end"},
              {"id": "end", "type": "end"}]}

2. keyed by node id, with the longer key names:
   {"start_node": "start",
    "nodes": {"start": {"type": "trigger", "next_node": "check_vip"},
              "check_vip": {"type": "condition", "condition_expr": "context.customer_tier == 'vip'", "true_node": "approve_auto", "false_node": "human_review"},
              "human_review": {"type": "human_approval", "timeout_seconds": 86400, "next_node": "send_confirm", "reject_node": "send_reject"},
              "approve_auto": {"type": "action", "action_type": "update_inquiry_status", "params": {"status": "approved"}, "next_node": "send_confirm"},
              "send_confirm": {"type": "action", "action_type": "send_whatsapp", "params": {"template": "booking_confirmed"}, "next_node": "end"},
              "wait": {"type": "delay", "delay_seconds": 3600, "next_node": "end"},
              "end": {"type": "end"}}}

Node types: trigger, condition, action, human_approval, delay, end. A condition is a path, an operator and a literal
(== != > >= < <= in, not in, contains): it is parsed, never evaluated as code. Everything a node can do is chosen from a fixed
set of built-in actions; the JSON never carries code, a URL to call, or anything the engine would execute.
"""

import copy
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


# the longer key names of the keyed shape -> the canonical ones (per node type; the same key can mean two things)
_ALIASES: dict[str, dict[str, str]] = {
    "trigger": {"next_node": "next"}, "delay": {"next_node": "next"},
    "action": {"next_node": "next", "action_type": "action"},
    "condition": {"true_node": "on_true", "false_node": "on_false", "condition_expr": "expression"},
    "human_approval": {"next_node": "on_approved", "reject_node": "on_rejected", "timeout_node": "on_timeout"},
    "end": {},
}


def normalize_definition(definition: Any) -> Any:
    """The canonical (list) form of a definition in either shape. Returns the input untouched when it is not a dict, and never
    modifies it; a mistake in it is left for validate_graph to report."""
    if not isinstance(definition, dict):
        return definition
    nodes = definition.get("nodes")
    if isinstance(nodes, dict):  # keyed by node id
        nodes = [{**node, "id": key} if isinstance(node, dict) else node for key, node in nodes.items()]
    if not isinstance(nodes, list):
        return definition
    normalized: list[Any] = []
    for node in copy.deepcopy(nodes):
        if isinstance(node, dict) and node.get("type") in _ALIASES:
            for long_key, key in _ALIASES[node["type"]].items():
                if long_key in node:
                    node.setdefault(key, node.pop(long_key))
            if node["type"] == "human_approval" and "timeout_seconds" in node:
                node.setdefault("timeout_hours", node.pop("timeout_seconds") / 3600 if isinstance(node["timeout_seconds"], (int, float)) else None)
            if node["type"] == "delay" and "delay_seconds" in node:
                node.setdefault("params", {}).setdefault("seconds", node.pop("delay_seconds"))
        normalized.append(node)
    result = {**definition, "nodes": normalized}
    return result


def validate_graph(definition: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """The nodes by id, or InvalidGraph: unique ids, known types, exactly one trigger, every edge pointing at a node,
    approval nodes with the two decisions they must handle."""
    definition = normalize_definition(definition)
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
    start = definition.get("start_node")
    if start is not None and start not in by_id:
        raise InvalidGraph(f"start_node points to unknown node {start!r}")
    return by_id


def first_node_id(definition: dict[str, Any]) -> str:
    definition = normalize_definition(definition)
    start = definition.get("start_node")
    if start is not None:
        return str(start)
    return next(n["id"] for n in definition["nodes"] if n["type"] == "trigger")
