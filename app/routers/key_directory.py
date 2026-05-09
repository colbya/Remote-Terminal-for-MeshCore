"""REST API for the Key Directory.

A small, demoable surface for reading the local advert observation log
without going through the radio. The mesh-side surface is the
``key_directory_responder`` fanout module; this router is for the web/UI
and for testing.

We make NO authenticity claims about the data — these endpoints report
exactly what we observed on RF.
"""

from __future__ import annotations

from fastapi import APIRouter, HTTPException, Query

from app.models import (
    AdvertObservation,
    KeyDirectoryListResponse,
    KeyDirectoryLookupResponse,
    KeyDirectoryStatsResponse,
)
from app.repository.advert_observations import AdvertObservationRepository
from app.services.key_directory_helpers import MIN_KEY_PREFIX_QUERY

router = APIRouter(prefix="/key-directory", tags=["key-directory"])

_VALID_ROLES = {1, 2, 3, 4}
_LIST_MAX_LIMIT = 500


@router.get("/lookup", response_model=KeyDirectoryLookupResponse)
async def lookup(
    name: str = Query(default="", description="Exact name (case-insensitive)"),
    key_prefix: str = Query(default="", description="Public-key prefix (hex, 4+ chars)"),
) -> KeyDirectoryLookupResponse:
    """Look up directory entries by name or by key prefix.

    Provide exactly one of ``name`` or ``key_prefix``. When matching by name,
    rebrand history (other names ever advertised by any matched key) is
    returned in ``sibling_names``. ``distinct_keys`` reports how many distinct
    keys claim the queried name — values >1 indicate a conflict.
    """
    name = (name or "").strip()
    key_prefix = (key_prefix or "").strip()
    if bool(name) == bool(key_prefix):
        raise HTTPException(
            status_code=400,
            detail="provide exactly one of 'name' or 'key_prefix'",
        )

    if name:
        results = await AdvertObservationRepository.get_by_name(name)
        # Cross-name discovery: collect all (key, name) rows for every key in
        # the result set, minus the rows already returned.
        siblings: list[AdvertObservation] = []
        seen_pairs = {(r.public_key, r.name.lower()) for r in results}
        seen_keys: set[str] = set()
        for r in results:
            if r.public_key in seen_keys:
                continue
            seen_keys.add(r.public_key)
            for s in await AdvertObservationRepository.get_names_for_key(r.public_key):
                if (s.public_key, s.name.lower()) not in seen_pairs:
                    siblings.append(s)
                    seen_pairs.add((s.public_key, s.name.lower()))
        distinct_keys = len({r.public_key for r in results})
        return KeyDirectoryLookupResponse(
            query=name,
            results=results,
            sibling_names=siblings,
            distinct_keys=distinct_keys,
        )

    # key_prefix branch
    if len(key_prefix) < MIN_KEY_PREFIX_QUERY:
        raise HTTPException(
            status_code=400,
            detail=f"key_prefix must be at least {MIN_KEY_PREFIX_QUERY} hex chars",
        )
    results = await AdvertObservationRepository.get_by_key_prefix(key_prefix)
    distinct_keys = len({r.public_key for r in results})
    return KeyDirectoryLookupResponse(
        query=key_prefix,
        results=results,
        sibling_names=[],
        distinct_keys=distinct_keys,
    )


@router.get("/list", response_model=KeyDirectoryListResponse)
async def list_entries(
    q: str = Query(default="", description="Substring of name or public-key prefix"),
    role: int | None = Query(
        default=None,
        description="Filter on last_role (1=Client, 2=Repeater, 3=Room, 4=Sensor)",
    ),
    since: int | None = Query(
        default=None, ge=0, description="Only rows with last_seen >= this Unix timestamp"
    ),
    conflicts_only: bool = Query(
        default=False, description="Only rows whose name is claimed by >1 distinct key"
    ),
    limit: int = Query(default=100, ge=1, le=_LIST_MAX_LIMIT),
    offset: int = Query(default=0, ge=0),
) -> KeyDirectoryListResponse:
    """Paginated browse + filter over the directory.

    Used by the frontend Key Directory pane. ``q`` is matched both as a name
    substring (case-insensitive) and as a public-key prefix; the OR keeps the
    UI's single search box working for either kind of query.
    """
    if role is not None and role not in _VALID_ROLES:
        raise HTTPException(
            status_code=400,
            detail=f"role must be one of {sorted(_VALID_ROLES)}",
        )

    rows, total = await AdvertObservationRepository.list_paginated(
        q=q,
        role=role,
        since=since,
        conflicts_only=conflicts_only,
        limit=limit,
        offset=offset,
    )
    return KeyDirectoryListResponse(rows=rows, total=total, limit=limit, offset=offset)


@router.get("/stats", response_model=KeyDirectoryStatsResponse)
async def stats() -> KeyDirectoryStatsResponse:
    """Aggregate counts for the local Key Directory."""
    raw = await AdvertObservationRepository.stats()
    return KeyDirectoryStatsResponse(**raw)
