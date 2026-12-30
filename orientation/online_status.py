"""
Online status of the new members.

Asking EVE for this is slow, so it only happens in a background task. The page
shows the last known status from the cache and never waits for EVE.
"""

import logging

import requests

from django.conf import settings
from django.core.cache import cache

from esi.models import Token

logger = logging.getLogger(__name__)

REQUIRED_SCOPE = "esi-location.read_online.v1"

# How long a status is shown, and how often it is refreshed while people look at the page
STATUS_CACHE_SECONDS = 60 * 60
REFRESH_INTERVAL_SECONDS = 60 * 5
REFRESH_KEY = "orientation_online_status_refresh"

# Give up when EVE does not respond several times in a row, it is probably down
MAX_FAILURES_IN_A_ROW = 3


def _status_key(character_id: int) -> str:
    return f"orientation_online_status_{character_id}"


def get_cached_statuses(character_ids) -> dict:
    """Return the last known status by character ID. Unknown characters are left out."""
    keys = {_status_key(character_id): character_id for character_id in character_ids}
    return {keys[key]: status for key, status in cache.get_many(keys).items()}


def refresh_is_due() -> bool:
    """True at most once per refresh interval, so many visitors cause only one refresh."""
    return cache.add(REFRESH_KEY, True, REFRESH_INTERVAL_SECONDS)


def _fetch_status(token: Token) -> str:
    esi_url = getattr(settings, "ESI_API_URL", "https://esi.evetech.net/")
    response = requests.get(
        f"{esi_url}latest/characters/{token.character_id}/online/",
        headers={
            "Authorization": f"Bearer {token.access_token}",
            "User-Agent": "Alliance Auth Orientation Module",
            "Cache-Control": "no-cache",
        },
        timeout=10,
    )
    if response.status_code == 401:
        return "Token Invalid"
    response.raise_for_status()
    return "Online" if response.json().get("online", False) else "Offline"


def refresh_statuses(character_ids) -> int:
    """Fetch and cache the status of these characters. Returns how many were fetched."""
    character_ids = set(character_ids)

    with_scope = Token.objects.filter(
        character_id__in=character_ids, scopes__name=REQUIRED_SCOPE
    )
    # One batch for everybody: django-esi then stops at the first failed refresh when
    # the EVE login server is down, instead of retrying for every character
    tokens = {}
    for token in with_scope.require_valid():
        tokens.setdefault(token.character_id, token)

    # Characters that have a token which could not be refreshed right now keep their
    # last known status
    has_token = set(with_scope.values_list("character_id", flat=True))
    for character_id in character_ids - has_token:
        cache.set(_status_key(character_id), "No Token", STATUS_CACHE_SECONDS)

    fetched = 0
    failures = 0
    for character_id, token in tokens.items():
        try:
            status = _fetch_status(token)
        except (requests.RequestException, ValueError) as ex:
            failures += 1
            logger.warning("Could not get online status of %s: %s", character_id, ex)
            if failures >= MAX_FAILURES_IN_A_ROW:
                logger.warning("EVE is not responding, trying again later")
                break
            continue
        failures = 0
        fetched += 1
        cache.set(_status_key(character_id), status, STATUS_CACHE_SECONDS)
    return fetched
