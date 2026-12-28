import asyncio

import httpx
import pytest

from app.config import Settings
from app.cost_tracker import CostTracker
from app.llm import ExtractionError, enrich_grounded


def test_long_retry_after_does_not_reissue_rate_limited_request():
    async def scenario():
        count = 0

        def throttled(request):
            nonlocal count
            count += 1
            return httpx.Response(429, headers={"Retry-After": "300"})

        settings = Settings(api_key="mock-key")
        tracker = CostTracker(settings.model, None, None)
        async with httpx.AsyncClient(transport=httpx.MockTransport(throttled)) as client:
            with pytest.raises(ExtractionError, match="retry after 300s"):
                await enrich_grounded(client, settings, [], tracker)
        assert count == 1
        assert tracker.report().requests_with_usage == 0

    asyncio.run(scenario())
