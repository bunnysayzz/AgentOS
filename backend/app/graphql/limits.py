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

# Structural caps. Aliases let one document repeat a root field
# (and its resolver, and its spend) under many names; root fields
# and total fields bound the fan-out complexity alone misses when
# each field is cheap. Mutation roots are capped tighter because
# each one writes. Real frontend documents use a handful of root
# fields and no aliasing.
MAX_ALIASES = 20
MAX_ROOT_FIELDS = 25
MAX_MUTATION_ROOT_FIELDS = 5
MAX_TOTAL_FIELDS = 500

# Root fields that start model/tool spend. Each costs this much
# complexity, so aliasing runAgent ten times blows the budget
# instead of starting ten runs for the price of one document.
EXPENSIVE_FIELD_WEIGHT = 1000
EXPENSIVE_FIELDS = frozenset({
    "runAgent", "runOrchestrator", "runTeam", "invokeMcpTool",
    "executeTool", "executeWorkflow", "executeEvaluationRun",
    "demoChat", "continueRun", "startAgentExecution",
    "startWorkflowExecution", "runScheduleNow", "runSingleNode",
})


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
    node: Node,
    fragments: dict[str, FragmentDefinitionNode],
    seen: frozenset[str],
    cache: dict | None = None,
) -> int:
    """Estimated cost of one AST node. Fields cost 1 (expensive
    spend fields cost EXPENSIVE_FIELD_WEIGHT); a connection field
    multiplies its subtree by the page size it asks for.

    Fragment costs are memoised per (fragment, seen-set): a DAG of
    fragments each spreading the next twice otherwise makes the
    estimator itself exponential, which is a DoS in the guard.
    The cached cost is still charged per spread.
    """
    if cache is None:
        cache = {}
    if isinstance(
        node, (OperationDefinitionNode, InlineFragmentNode, FragmentDefinitionNode)
    ):
        return sum(
            _estimate(s, fragments, seen, cache) for s in node.selection_set.selections
        )
    if isinstance(node, FragmentSpreadNode):
        if node.name.value in seen:
            return 0
        fragment = fragments.get(node.name.value)
        if fragment is None:
            return 0
        key = (node.name.value, seen)
        if key not in cache:
            cache[key] = _estimate(fragment, fragments, seen | {node.name.value}, cache)
        return cache[key]
    if isinstance(node, FieldNode):
        weight = EXPENSIVE_FIELD_WEIGHT if node.name.value in EXPENSIVE_FIELDS else 1
        if not node.selection_set:
            return weight
        children = sum(
            _estimate(s, fragments, seen, cache) for s in node.selection_set.selections
        )
        if _is_connection(node):
            page = _int_arg(node, "first")
            if page is None:
                page = _int_arg(node, "last")
            if page is None:
                page = DEFAULT_CONNECTION_SIZE
            return weight + min(page, DEFAULT_CONNECTION_SIZE) * children
        return weight + children
    return 0


def _structure_counts(
    operation: OperationDefinitionNode,
    fragments: dict[str, FragmentDefinitionNode],
) -> tuple[int, int, int]:
    """(aliases, root fields, total fields) with fragments expanded.

    Fragment field counts are memoised the same way as cost, so
    counting cannot be made exponential either. Counts are charged
    per spread.
    """
    cache: dict = {}

    def count(node, seen) -> tuple[int, int]:
        if isinstance(node, (InlineFragmentNode, FragmentDefinitionNode)):
            aliases = fields = 0
            for s in node.selection_set.selections:
                a, f = count(s, seen)
                aliases += a
                fields += f
            return aliases, fields
        if isinstance(node, FragmentSpreadNode):
            if node.name.value in seen:
                return 0, 0
            fragment = fragments.get(node.name.value)
            if fragment is None:
                return 0, 0
            key = (node.name.value, seen)
            if key not in cache:
                cache[key] = count(fragment, seen | {node.name.value})
            return cache[key]
        if isinstance(node, FieldNode):
            aliases = 1 if node.alias else 0
            fields = 1
            if node.selection_set:
                for s in node.selection_set.selections:
                    a, f = count(s, seen)
                    aliases += a
                    fields += f
            return aliases, fields
        return 0, 0

    aliases = total = 0
    root_fields = 0
    for selection in operation.selection_set.selections:
        a, f = count(selection, frozenset())
        aliases += a
        total += f
        if isinstance(selection, FieldNode):
            root_fields += 1
        elif isinstance(selection, (InlineFragmentNode, FragmentSpreadNode)):
            root_fields += f  # upper bound for fragment roots
    return aliases, root_fields, total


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
                aliases, root_fields, total_fields = _structure_counts(
                    definition, fragments
                )
                is_mutation = getattr(definition.operation, "value", "") == "mutation"
                problems = []
                if aliases > MAX_ALIASES:
                    problems.append(f"too many aliases ({aliases} > {MAX_ALIASES})")
                if root_fields > MAX_ROOT_FIELDS:
                    problems.append(
                        f"too many root fields ({root_fields} > {MAX_ROOT_FIELDS})"
                    )
                if is_mutation and root_fields > MAX_MUTATION_ROOT_FIELDS:
                    problems.append(
                        f"too many mutation fields "
                        f"({root_fields} > {MAX_MUTATION_ROOT_FIELDS})"
                    )
                if total_fields > MAX_TOTAL_FIELDS:
                    problems.append(
                        f"too many fields ({total_fields} > {MAX_TOTAL_FIELDS})"
                    )
                for problem in problems:
                    validation_context.report_error(
                        GraphQLError(f"'{name}' rejected: {problem}", [definition])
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
