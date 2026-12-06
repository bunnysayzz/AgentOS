"""Query limits for the GraphQL endpoint (PR 10).

One endpoint, one rate-limit bucket, arbitrary nesting: without limits a
single client can ask for agents with runs with steps with telemetry in
one document and fan the database out. PR 10 adds the two guards the
architecture calls for (ARCHITECTURE.md sections 11 and 12):

- a depth cap, via Strawberry's shipped ``QueryDepthLimiter`` (wired in
  ``schema.py``). It counts nested fields, fragments expanded, and
  rejects a document past the cap with a clear error.
- a complexity budget, via ``QueryComplexityLimiter`` below. It walks
  the same document, estimates the cost of each operation, logs the
  estimate with every request so a spike is visible before it is a
  problem, and rejects an operation past the budget with a clear error.

The estimate is deliberately an upper bound, not a prediction. Every
field costs 1. A connection field (one whose selection set contains
``edges``) multiplies its subtree by the page size it asks for: the
literal ``first`` / ``last`` argument when present, capped at
``relay_max_results`` (100), otherwise the max page size, because a
client that passes ``first`` as a variable can ask for the max at
runtime. A plain list field (orchestrator members, prompt versions)
costs 1 plus its children, no multiplier: those lists are bounded by
the row, not by a page argument.

Budgets were set from the real frontend, not guessed: the 29 documents
in ``frontend/src/services/graphql.ts`` were measured with this same
estimator. The deepest is 4, the most expensive is 1801 (Orchestrators
at ``first: 100``). The caps leave roughly 2.5x headroom over the
heaviest page the app ships today while still rejecting the classic
nested-connection fan-out (two ``first: 100`` connections nested costs
over 30000).
"""

import logging

from graphql import GraphQLError
from graphql.language import (
    DocumentNode,
    FieldNode,
    FragmentDefinitionNode,
    FragmentSpreadNode,
    InlineFragmentNode,
    IntValueNode,
    Node,
    OperationDefinitionNode,
)
from graphql.validation import ValidationContext, ValidationRule
from strawberry.extensions import AddValidationRules

logger = logging.getLogger(__name__)

# Maximum nesting depth of a GraphQL operation, counted the same way
# Strawberry's QueryDepthLimiter counts it. Deepest real frontend
# document today is 4; 10 leaves room for trace views to grow while
# still rejecting a 50-deep nesting probe.
MAX_QUERY_DEPTH = 10

# Maximum estimated cost of one operation. Most expensive real
# frontend document today is 1801 (Orchestrators, first: 100).
MAX_QUERY_COMPLEXITY = 5000

# Page size assumed for a connection field whose ``first`` / ``last``
# is a variable or absent: the max page, because the client can ask
# for that many rows at runtime.
DEFAULT_CONNECTION_SIZE = 100


def _int_arg(node: FieldNode, name: str) -> int | None:
    for arg in node.arguments or ():
        if arg.name.value == name and isinstance(arg.value, IntValueNode):
            return int(arg.value.value)
    return None


def _is_connection(node: FieldNode) -> bool:
    """True when the field selects a Relay connection (has an ``edges`` child)."""
    if not node.selection_set:
        return False
    return any(
        isinstance(selection, FieldNode) and selection.name.value == "edges"
        for selection in node.selection_set.selections
    )


def _estimate(
    node: Node, fragments: dict[str, FragmentDefinitionNode], seen: frozenset[str]
) -> int:
    """Estimated cost of one AST node. Fields cost 1; a connection field
    multiplies its subtree by the page size it asks for."""
    if isinstance(
        node, (OperationDefinitionNode, InlineFragmentNode, FragmentDefinitionNode)
    ):
        return sum(_estimate(s, fragments, seen) for s in node.selection_set.selections)
    if isinstance(node, FragmentSpreadNode):
        if node.name.value in seen:
            return 0
        fragment = fragments.get(node.name.value)
        if fragment is None:
            return 0
        return _estimate(fragment, fragments, seen | {node.name.value})
    if isinstance(node, FieldNode):
        if not node.selection_set:
            return 1
        children = sum(
            _estimate(s, fragments, seen) for s in node.selection_set.selections
        )
        if _is_connection(node):
            page = _int_arg(node, "first")
            if page is None:
                page = _int_arg(node, "last")
            if page is None:
                page = DEFAULT_CONNECTION_SIZE
            return 1 + min(page, DEFAULT_CONNECTION_SIZE) * children
        return 1 + children
    return 0


def estimate_operation_complexity(document: DocumentNode) -> dict[str, int]:
    """Cost estimate per operation in a parsed document, by operation name."""
    definitions = document.definitions
    fragments = {
        d.name.value: d for d in definitions if isinstance(d, FragmentDefinitionNode)
    }
    costs: dict[str, int] = {}
    for definition in definitions:
        if isinstance(definition, OperationDefinitionNode):
            name = definition.name.value if definition.name else "anonymous"
            costs[name] = _estimate(definition, fragments, frozenset())
    return costs


def log_query_depths(depths: dict[str, int]) -> None:
    """Callback for QueryDepthLimiter: log the measured depth per operation."""
    for operation, depth in depths.items():
        logger.info(
            "graphql query depth operation=%s depth=%s max_depth=%s",
            operation,
            depth,
            MAX_QUERY_DEPTH,
        )


def _create_complexity_validator(max_complexity: int) -> type[ValidationRule]:
    class ComplexityLimitValidator(ValidationRule):
        def __init__(self, validation_context: ValidationContext) -> None:
            document = validation_context.document
            fragments = {
                d.name.value: d
                for d in document.definitions
                if isinstance(d, FragmentDefinitionNode)
            }
            for definition in document.definitions:
                if not isinstance(definition, OperationDefinitionNode):
                    continue
                name = definition.name.value if definition.name else "anonymous"
                cost = _estimate(definition, fragments, frozenset())
                logger.info(
                    "graphql query cost operation=%s complexity=%s max_complexity=%s",
                    name,
                    cost,
                    max_complexity,
                )
                if cost > max_complexity:
                    validation_context.report_error(
                        GraphQLError(
                            f"'{name}' exceeds maximum query complexity "
                            f"of {max_complexity} (estimated {cost})",
                            [definition],
                        )
                    )
            super().__init__(validation_context)

    return ComplexityLimitValidator


class QueryComplexityLimiter(AddValidationRules):
    """Reject a GraphQL operation whose estimated cost is over budget.

    Mirrors Strawberry's shipped ``QueryDepthLimiter``: a validation
    rule added through ``AddValidationRules``, so the rejection happens
    during validation, before any resolver runs, with a clear error.
    """

    def __init__(self, max_complexity: int = MAX_QUERY_COMPLEXITY) -> None:
        super().__init__([_create_complexity_validator(max_complexity)])
