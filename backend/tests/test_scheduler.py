import json
import logging

import httpx

from roleradar import scheduler


def client_answering(*statuses: int) -> tuple[httpx.AsyncClient, list[dict]]:
    sent: list[dict] = []
    answers = iter(statuses)

    def handler(request: httpx.Request) -> httpx.Response:
        sent.append(json.loads(request.content))
        status = next(answers)
        return httpx.Response(status, json={"detail": "Venice balance is $0.12, below the $0.50 minimum."})

    return httpx.AsyncClient(transport=httpx.MockTransport(handler), base_url="http://api"), sent


async def test_accepted_sync_is_not_retried():
    client, sent = client_answering(202)
    await scheduler.trigger_sync(client)
    assert sent == [{}]


async def test_out_of_credit_sync_is_retried_once_as_scrape_only(caplog):
    client, sent = client_answering(402, 202)
    with caplog.at_level(logging.INFO, logger="roleradar.scheduler"):
        await scheduler.trigger_sync(client)
    assert sent == [{}, {"scrape": True, "discover": False, "rank": False}]
    assert any("scrape-only" in r.getMessage() and "$0.12" in r.getMessage() for r in caplog.records)


async def test_scrape_only_retry_is_not_repeated():
    client, sent = client_answering(402, 402)
    await scheduler.trigger_sync(client)
    assert len(sent) == 2


async def test_other_refusals_are_not_retried():
    client, sent = client_answering(409)
    await scheduler.trigger_sync(client)
    assert sent == [{}]
