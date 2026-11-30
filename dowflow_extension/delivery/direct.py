"""Direct delivery: the player reads the source itself.

Direct does not relay bytes.  It still validates the URL and resolves the host
so a source cannot unexpectedly point the player at a private network address.
"""

from __future__ import annotations

from .models import DeliveryPlan
from .security import DestinationGuard


class DirectDelivery:
    def __init__(self, guard: DestinationGuard) -> None:
        self.guard = guard

    async def plan(self, url: str) -> DeliveryPlan:
        await self.guard.validate_direct_url(url)
        return DeliveryPlan(
            mode="direct",
            url=url,
            proxied=False,
            reason="lecture directe par le lecteur",
        )
