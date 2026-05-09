"""HTTP smoke tests for /api/key-directory."""

import pytest

from app.repository.advert_observations import AdvertObservationRepository


class TestKeyDirectoryRouter:
    @pytest.mark.asyncio
    async def test_stats_empty(self, test_db, client):
        async with client as c:
            resp = await c.get("/api/key-directory/stats")
        assert resp.status_code == 200
        body = resp.json()
        assert body["total_pairs"] == 0
        assert body["distinct_keys"] == 0

    @pytest.mark.asyncio
    async def test_lookup_requires_one_of(self, test_db, client):
        async with client as c:
            resp = await c.get("/api/key-directory/lookup")
        assert resp.status_code == 400

    @pytest.mark.asyncio
    async def test_lookup_by_name_returns_match(self, test_db, client):
        await AdvertObservationRepository.record(public_key="aa" * 32, name="Alice", timestamp=1000)
        async with client as c:
            resp = await c.get("/api/key-directory/lookup", params={"name": "Alice"})
        assert resp.status_code == 200
        body = resp.json()
        assert body["query"] == "Alice"
        assert len(body["results"]) == 1
        assert body["distinct_keys"] == 1

    @pytest.mark.asyncio
    async def test_lookup_by_name_surfaces_siblings(self, test_db, client):
        # Same key, two names — querying one should surface the other.
        await AdvertObservationRepository.record(public_key="aa" * 32, name="Alice", timestamp=1000)
        await AdvertObservationRepository.record(
            public_key="aa" * 32, name="Alice_v2", timestamp=2000
        )
        async with client as c:
            resp = await c.get("/api/key-directory/lookup", params={"name": "Alice"})
        body = resp.json()
        sibling_names = {s["name"] for s in body["sibling_names"]}
        assert "Alice_v2" in sibling_names

    @pytest.mark.asyncio
    async def test_lookup_by_key_prefix(self, test_db, client):
        await AdvertObservationRepository.record(
            public_key="abcd" + "00" * 30, name="Alice", timestamp=1000
        )
        async with client as c:
            resp = await c.get("/api/key-directory/lookup", params={"key_prefix": "abcd"})
        assert resp.status_code == 200
        assert resp.json()["distinct_keys"] == 1

    @pytest.mark.asyncio
    async def test_lookup_key_prefix_too_short(self, test_db, client):
        async with client as c:
            resp = await c.get("/api/key-directory/lookup", params={"key_prefix": "ab"})
        assert resp.status_code == 400


class TestKeyDirectoryListEndpoint:
    @pytest.mark.asyncio
    async def test_list_empty(self, test_db, client):
        async with client as c:
            resp = await c.get("/api/key-directory/list")
        assert resp.status_code == 200
        body = resp.json()
        assert body == {"rows": [], "total": 0, "limit": 100, "offset": 0}

    @pytest.mark.asyncio
    async def test_list_returns_rows_with_total(self, test_db, client):
        await AdvertObservationRepository.record(public_key="aa" * 32, name="Alice", timestamp=1000)
        await AdvertObservationRepository.record(public_key="bb" * 32, name="Bob", timestamp=2000)
        async with client as c:
            resp = await c.get("/api/key-directory/list", params={"limit": 1})
        assert resp.status_code == 200
        body = resp.json()
        assert body["total"] == 2
        assert body["limit"] == 1
        assert len(body["rows"]) == 1
        # Newest first.
        assert body["rows"][0]["name"] == "Bob"

    @pytest.mark.asyncio
    async def test_list_q_filter(self, test_db, client):
        await AdvertObservationRepository.record(public_key="aa" * 32, name="Alice", timestamp=1000)
        await AdvertObservationRepository.record(public_key="bb" * 32, name="Bob", timestamp=1000)
        async with client as c:
            resp = await c.get("/api/key-directory/list", params={"q": "ali"})
        assert resp.json()["total"] == 1

    @pytest.mark.asyncio
    async def test_list_conflicts_only(self, test_db, client):
        await AdvertObservationRepository.record(public_key="aa" * 32, name="Alice", timestamp=1000)
        await AdvertObservationRepository.record(public_key="cc" * 32, name="Alice", timestamp=2000)
        await AdvertObservationRepository.record(public_key="bb" * 32, name="Bob", timestamp=1000)
        async with client as c:
            resp = await c.get("/api/key-directory/list", params={"conflicts_only": "true"})
        assert resp.json()["total"] == 2

    @pytest.mark.asyncio
    async def test_list_invalid_role(self, test_db, client):
        async with client as c:
            resp = await c.get("/api/key-directory/list", params={"role": 99})
        assert resp.status_code == 400

    @pytest.mark.asyncio
    async def test_list_limit_capped(self, test_db, client):
        async with client as c:
            resp = await c.get("/api/key-directory/list", params={"limit": 9999})
        assert resp.status_code == 422
