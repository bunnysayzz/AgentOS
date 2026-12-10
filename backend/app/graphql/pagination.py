"""Relay connections for GraphQL lists (PR 3).

Section 14 finding, verified against the installed Strawberry
0.345.0: ``strawberry.relay.ListConnection`` exposes only
``pageInfo`` and ``edges``. It has no ``totalCount`` field (checked
in ``strawberry/relay/types.py``: the class body defines exactly
those two fields), so the connection subclass below adds it. Every
list field in the schema returns one of these connections.

Cursors are opaque base64, and in v1 they encode a page offset, not
a row key. That matches how the list services already work: they
load the workspace rows, sort them, and slice in Python
(``agent_service.list_workspace_agents`` sorts by
``(updated_at, created_at)`` descending). The known caveat is that
inserting rows while walking a list can shift pages; that is
documented here and on the connection type, and is acceptable for
lists of at most a few hundred rows. Keyset cursors are a later
storage-layer change, not v1.
"""

import sys
from typing import TypeVar

import strawberry
from strawberry.relay import Edge, ListConnection, PageInfo
from strawberry.relay.utils import SliceMetadata
from strawberry.types import Info

NodeType = TypeVar("NodeType")


@strawberry.type
class CountedConnection(ListConnection[NodeType]):
    """A Relay connection with a total row count.

    Cursors encode a page offset in v1, not a row key: inserting rows
    while walking a list can shift pages. ``totalCount`` is the full
    row count for the list, before the ``first`` / ``after`` window
    is applied.
    """

    total_count: int = 0


async def fetch_all(fetch_page):
    """Fetch every row through a paged service list function.

    ``fetch_page`` is a ``(page, page_size) -> (rows, total)`` call
    such as ``agent_service.list_workspace_agents``. The probe asks
    for a full page (100, the Relay max) instead of one row: the
    services load every matching row and slice in Python either way,
    so a list of 100 rows or fewer costs ONE call, not two - the old
    page_size=1 probe paid a full load and sort just to learn the
    total, then paid it again for the real page. Only a list over 100
    rows needs the second call, which pulls the whole sorted list in
    one page.
    """
    rows, total = await fetch_page(page=1, page_size=100)
    if total == 0:
        return [], 0
    if len(rows) >= total:
        return rows, total
    rows, total = await fetch_page(page=1, page_size=total)
    return rows, total


def build_connection(
    connection_cls,
    nodes: list,
    total: int,
    info: Info,
    *,
    before: str | None = None,
    after: str | None = None,
    first: int | None = None,
    last: int | None = None,
):
    """Slice a full sorted node list into a Relay connection window.

    Cursor parsing and the ``first`` cap come from Strawberry's own
    ``SliceMetadata``: ``first`` above ``relay_max_results`` (100)
    errors, and ``after`` / ``before`` decode to page offsets with
    the same ``arrayconnection:`` prefix the edges are encoded with.
    """
    slice_meta = SliceMetadata.from_arguments(
        info, before=before, after=after, first=first, last=last
    )
    start = slice_meta.start
    end = slice_meta.end
    if end == sys.maxsize:
        # ``last`` without ``before``: SliceMetadata leaves the end
        # open and ListConnection special-cases it in its own
        # resolver. Here the window is the last ``last`` rows from
        # ``start``.
        end = total
        if last is not None:
            start = max(start, total - last)
    window = nodes[start:end]
    edges = [
        Edge.resolve_edge(node, cursor=index)
        for index, node in enumerate(window, start=start)
    ]
    return connection_cls(
        edges=edges,
        page_info=PageInfo(
            has_next_page=end < total,
            has_previous_page=start > 0,
            start_cursor=edges[0].cursor if edges else None,
            end_cursor=edges[-1].cursor if edges else None,
        ),
        total_count=total,
    )
