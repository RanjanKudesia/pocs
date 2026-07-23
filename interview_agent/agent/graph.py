"""Wires the nodes into one turn, with a checkpointer so the confirmation gate can wait.

The shape of a turn:

    intake ─┬─ direct edit ────────────────► propose ─► reflect ─► advance ─► end
            ├─ answer / correction ─► interpret ─► propose ─► reflect ─► advance ─► end
            ├─ lookup request ──────► lookup ──────────────────────────► advance ─► end
            └─ navigation / other ─────────────────────────────────────► advance ─► end

A normal turn — a manager answering the open question — makes exactly two model
calls, in ``interpret`` and ``reflect``. Intake settles that case by looking, and the
agenda comes from the coverage policy, not from a model.
"""

from __future__ import annotations

from langgraph.checkpoint.memory import MemorySaver
from langgraph.graph import END, START, StateGraph
from langgraph.graph.state import CompiledStateGraph

from interview_agent.agent.deps import TurnDeps
from interview_agent.agent.nodes import advance, intake, interpret, lookup, propose, reflect
from interview_agent.agent.state import TurnKind, TurnNode, TurnState

INTERPRETING = (TurnKind.ANSWER, TurnKind.CORRECTION)


def build_graph(deps: TurnDeps) -> CompiledStateGraph[TurnState, None, TurnState, TurnState]:
    """Compile the turn graph for one session.

    An in-memory checkpointer is enough: a session is never resumed, and the only
    thing the checkpoint has to survive is the wait for a confirmation.
    """
    graph: StateGraph[TurnState, None, TurnState, TurnState] = StateGraph(TurnState)

    for name, builder in (
        ("intake", intake.build),
        ("interpret", interpret.build),
        ("lookup", lookup.build),
        ("propose", propose.build),
        ("reflect", reflect.build),
        ("advance", advance.build),
    ):
        _add(graph, name, builder(deps))

    graph.add_edge(START, "intake")
    graph.add_conditional_edges(
        "intake",
        _route,
        {
            "interpret": "interpret",
            "lookup": "lookup",
            "propose": "propose",
            "advance": "advance",
        },
    )
    graph.add_edge("interpret", "propose")
    graph.add_edge("propose", "reflect")
    graph.add_edge("reflect", "advance")
    graph.add_edge("lookup", "advance")
    graph.add_edge("advance", END)

    return graph.compile(checkpointer=MemorySaver())


def _add(
    graph: StateGraph[TurnState, None, TurnState, TurnState], name: str, node: TurnNode
) -> None:
    """Register one node.

    LangGraph's ``add_node`` overloads do not admit a plain async callable returning
    the state type, though that is exactly what it runs; the ignore is confined here
    rather than repeated at every node.
    """
    graph.add_node(name, node)  # type: ignore[call-overload]


def _route(state: TurnState) -> str:
    """Send the turn to the node that can deal with it. Code decides, not a model."""
    classification = state.get("classification")
    kind = classification.kind if classification else TurnKind.OTHER

    if kind is TurnKind.DIRECT_EDIT:
        return "propose"
    if kind in INTERPRETING:
        return "interpret"
    if kind is TurnKind.LOOKUP_REQUEST:
        return "lookup"
    return "advance"
