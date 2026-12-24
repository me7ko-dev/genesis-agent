"""Opt-in read-only OpenRouter daily free-model counter.

The API reports a tier counter, not a guarantee of inference availability.
No model inference, configuration writes, or retries are made here.
https://openrouter.ai/docs/api_reference/limits
"""
from __future__ import annotations

from dataclasses import dataclass

import requests

from genesis_agent.paths import get_secret

_KEY_URL = "https://openrouter.ai/api/v1/key"


@dataclass(frozen=True)
class FreeQuota:
    used: int
    limit: int
    remaining: int


def parse_quota(payload: object) -> FreeQuota | None:
    data = payload.get("data") if isinstance(payload, dict) else None
    counter = data.get("free_model_daily_requests") if isinstance(data, dict) else None
    if not isinstance(counter, dict):
        return None
    values: list[int] = []
    for field in ("used", "limit", "remaining"):
        value = counter.get(field)
        if type(value) is not int or value < 0:
            return None
        values.append(value)
    used, limit, remaining = values
    if remaining > limit:
        return None
    # The policy can be exempted, so used may exceed limit. Never derive
    # remaining from an assumed formula instead of the provider's value.
    return FreeQuota(used, limit, remaining)


def run() -> int:
    key = get_secret("OPENROUTER_API_KEY")
    if not key:
        print("OpenRouter: неизвестна квота — няма OPENROUTER_API_KEY.")
        return 1
    try:
        # Keep the bearer on the documented HTTPS origin: no redirects,
        # proxy/netrc credentials or automatic fallback requests.
        with requests.Session() as session:
            session.trust_env = False
            response = session.get(_KEY_URL, headers={"Authorization": f"Bearer {key}"},
                                   timeout=(5, 10), allow_redirects=False)
            if response.status_code != 200:
                print(f"OpenRouter: неизвестна квота (HTTP {response.status_code}).")
                return 1
            quota = parse_quota(response.json())
    except (requests.RequestException, ValueError):
        # Do not echo provider replies or exception text; they can contain
        # sensitive account metadata or the key itself.
        print("OpenRouter: неизвестна квота — заявката не успя.")
        return 1
    if quota is None:
        print("OpenRouter: неизвестна квота — липсват валидни данни за дневния брояч.")
        return 1
    print(f"OpenRouter :free (UTC ден): {quota.used} използвани от {quota.limit}; "
          f"{quota.remaining} остават по дневния брояч.")
    print("Това е отчетената квота, не гаранция за заявки: минутните и други ограничения "
          "може да важат; някои акаунти и модели са освободени от дневния лимит.")
    return 0
