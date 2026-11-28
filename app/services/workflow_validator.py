"""Checks a workflow graph before it is saved or published, and says everything that is wrong with it at once (the visual builder shows
each message). Validation only: the definition is read as data, never executed, and nothing here touches the database.

It checks a graph in either of the two shapes workflow_graph.normalize_definition() accepts, so what it approves is what the engine runs:
every node of a known type, every edge pointing at a node, one trigger, a known action on each action node, a delay that waits, no loop,
no node that can never run, and an end the run can reach. (workflow_graph.validate_graph() stays the engine's own, stricter-on-structure
check at run time; this one is the author's checklist.)
"""

from collections import deque
from typing import Any

from app.services.workflow_graph import _EDGES, NODE_TYPES, normalize_definition

MAX_NODES = 100  # the engine stops a run after 200 node visits; a graph this large is a mistake, not a workflow


class WorkflowValidationError(Exception):
    """The definition is not a runnable workflow. `errors` is the whole list, one readable sentence each."""

    def __init__(self, errors: list[str]) -> None:
        super().__init__("; ".join(errors))
        self.errors = errors


def _number(value: Any) -> float | None:
    return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else None


def _delay_seconds(node: dict[str, Any]) -> float | None:
    params = node.get("params")
    if not isinstance(params, dict):
        return None
    parts = [_number(params.get(unit, 0)) for unit in ("seconds", "minutes", "hours")]
    if any(part is None for part in parts):
        return None
    return parts[0] + 60 * parts[1] + 3600 * parts[2]  # type: ignore[operator]


def _targets(node: dict[str, Any]) -> list[str]:
    required, optional = _EDGES[node["type"]]
    return [node[key] for key in (*required, *optional) if isinstance(node.get(key), str)]


def _node_errors(node: dict[str, Any], ids: set[str]) -> list[str]:
    from app.services.workflow_actions import ACTION_HANDLERS  # noqa: PLC0415 - imported here: that module imports the engine's models

    name, kind, errors = node["id"], node["type"], []
    required, optional = _EDGES[kind]
    for key in (*required, *optional):
        target = node.get(key)
        if target is None:
            if key in required:
                errors.append(f"{kind} node '{name}' has no '{key}' (the node that comes next)")
        elif not isinstance(target, str) or target not in ids:
            errors.append(f"{kind} node '{name}': '{key}' points to '{target}', which is not a node")
    if kind == "action":
        action = node.get("action")
        if not isinstance(action, str) or not action:
            errors.append(f"action node '{name}' has no action_type")
        elif action not in ACTION_HANDLERS:
            errors.append(f"action node '{name}': '{action}' is not a known action ({', '.join(sorted(ACTION_HANDLERS))})")
        if node.get("params") is not None and not isinstance(node["params"], dict):
            errors.append(f"action node '{name}': the config must be a JSON object")
    elif kind == "delay":
        seconds = _delay_seconds(node)
        if seconds is None or seconds <= 0:
            errors.append(f"delay node '{name}' must wait longer than 0 seconds (duration_seconds)")
    elif kind == "condition":
        expression = node.get("expression")
        usable = (isinstance(expression, str) and expression.strip()) or (isinstance(expression, dict) and isinstance(expression.get("path"), str) and expression["path"].strip())
        if not usable:
            errors.append(f"condition node '{name}' has no condition (a field, an operator and a value)")
    elif kind == "human_approval" and node.get("timeout_hours") is not None:
        hours = _number(node["timeout_hours"])
        if hours is None or hours <= 0:
            errors.append(f"approval node '{name}': timeout_hours must be a number above 0")
    return errors


def _find_cycle(by_id: dict[str, dict[str, Any]], start: str) -> list[str] | None:
    """A loop reachable from `start` as the list of node ids that make it (first == last), or None. Iterative: a long chain must not hit
    the recursion limit."""
    WHITE, GREY, BLACK = 0, 1, 2
    colour = dict.fromkeys(by_id, WHITE)
    path: list[str] = []
    stack: list[tuple[str, int]] = [(start, 0)]
    while stack:
        node_id, index = stack.pop()
        if index == 0:
            colour[node_id] = GREY
            path.append(node_id)
        targets = [t for t in _targets(by_id[node_id]) if t in by_id]
        if index < len(targets):
            stack.append((node_id, index + 1))
            nxt = targets[index]
            if colour[nxt] == GREY:
                return [*path[path.index(nxt):], nxt]
            if colour[nxt] == WHITE:
                stack.append((nxt, 0))
        else:
            colour[node_id] = BLACK
            path.pop()
    return None


def validate_workflow_dag(definition: Any) -> list[str]:
    """Every problem of the definition, as sentences; an empty list means it can be saved and run."""
    definition = normalize_definition(definition)
    nodes = definition.get("nodes") if isinstance(definition, dict) else None
    if not isinstance(nodes, list) or not nodes:
        return ["The workflow needs at least one node"]
    if len(nodes) > MAX_NODES:
        return [f"The workflow has {len(nodes)} nodes; at most {MAX_NODES} are allowed"]

    errors: list[str] = []
    by_id: dict[str, dict[str, Any]] = {}
    for position, node in enumerate(nodes, start=1):
        if not isinstance(node, dict) or not isinstance(node.get("id"), str) or not node["id"]:
            errors.append(f"Node {position} has no id")
        elif node.get("type") not in NODE_TYPES:
            errors.append(f"Node '{node['id']}' has type '{node.get('type')}'; the types are {', '.join(NODE_TYPES)}")
        elif node["id"] in by_id:
            errors.append(f"Two nodes are called '{node['id']}'")
        else:
            by_id[node["id"]] = node
    if errors:
        return errors  # the checks below need every node to be well formed

    triggers = [n["id"] for n in by_id.values() if n["type"] == "trigger"]
    if len(triggers) != 1:
        errors.append("The workflow needs exactly one trigger node" + (f" (it has {len(triggers)})" if triggers else ""))
    ids = set(by_id)
    for node in by_id.values():
        errors.extend(_node_errors(node, ids))

    start = definition.get("start_node") if isinstance(definition, dict) else None
    if start is not None and start not in ids:
        errors.append(f"start_node points to '{start}', which is not a node")
        start = None
    if start is None and len(triggers) == 1:
        start = triggers[0]
    if start is None or errors:  # a broken edge or a missing field makes the walk below meaningless
        return errors

    reached, queue = {start}, deque([start])
    while queue:
        for target in _targets(by_id[queue.popleft()]):
            if target in ids and target not in reached:
                reached.add(target)
                queue.append(target)
    for node_id in by_id:
        if node_id not in reached:
            errors.append(f"Node '{node_id}' can never run: nothing leads to it from the start")
    if not any(by_id[n]["type"] == "end" for n in reached):
        errors.append("No end node can be reached from the start")
    loop = _find_cycle(by_id, start)
    if loop:
        errors.append("The workflow loops back on itself: " + " → ".join(loop))
    return errors


def require_valid_workflow(definition: Any) -> None:
    """Raises WorkflowValidationError when `validate_workflow_dag` finds anything."""
    errors = validate_workflow_dag(definition)
    if errors:
        raise WorkflowValidationError(errors)
