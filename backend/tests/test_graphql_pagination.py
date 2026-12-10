"""fetch_all probes once for small lists (B2: the Prompts page took 15-19s).

Every GraphQL list used to pay for the full list twice: a page_size=1
probe just to learn the total, then the real page. The services load
every matching row and slice in Python either way, so the probe alone
cost a full load and sort. The probe now asks for a full page (100,
the Relay max), so lists of 100 rows or fewer cost one call.
"""


from app.graphql.pagination import fetch_all


def _fetch_page(calls: list[int], total: int):
    async def fetch_page(page: int, page_size: int):
        calls.append(page_size)
        rows = list(range(total))
        return rows[(page - 1) * page_size : page * page_size], total

    return fetch_page


async def test_fetch_all_small_list_is_one_call():
    calls: list[int] = []
    rows, total = await fetch_all(_fetch_page(calls, 3))
    assert (rows, total) == ([0, 1, 2], 3)
    assert calls == [100]


async def test_fetch_all_empty_list_is_one_call():
    calls: list[int] = []
    rows, total = await fetch_all(_fetch_page(calls, 0))
    assert (rows, total) == ([], 0)
    assert calls == [100]


async def test_fetch_all_large_list_falls_back_to_second_call():
    calls: list[int] = []
    rows, total = await fetch_all(_fetch_page(calls, 250))
    assert total == 250
    assert len(rows) == 250
    assert calls == [100, 250]
