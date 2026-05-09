"""Tests for AdvertObservationRepository."""

import pytest

from app.repository.advert_observations import AdvertObservationRepository


class TestAdvertObservationRecord:
    """Insert and upsert behaviour of AdvertObservationRepository.record."""

    @pytest.mark.asyncio
    async def test_insert_creates_row(self, test_db):
        await AdvertObservationRepository.record(public_key="aa" * 32, name="Alice", timestamp=1000)
        rows = await AdvertObservationRepository.get_by_name("Alice")
        assert len(rows) == 1
        row = rows[0]
        assert row.public_key == "aa" * 32
        assert row.name == "Alice"
        assert row.first_seen == 1000
        assert row.last_seen == 1000
        assert row.heard_count == 1

    @pytest.mark.asyncio
    async def test_repeat_increments_heard_count(self, test_db):
        await AdvertObservationRepository.record(public_key="aa" * 32, name="Alice", timestamp=1000)
        await AdvertObservationRepository.record(public_key="aa" * 32, name="Alice", timestamp=2000)
        rows = await AdvertObservationRepository.get_by_name("Alice")
        assert rows[0].heard_count == 2
        assert rows[0].first_seen == 1000  # frozen
        assert rows[0].last_seen == 2000

    @pytest.mark.asyncio
    async def test_last_seen_does_not_move_backwards(self, test_db):
        """Out-of-order observations should not regress last_seen."""
        await AdvertObservationRepository.record(public_key="aa" * 32, name="Alice", timestamp=2000)
        await AdvertObservationRepository.record(public_key="aa" * 32, name="Alice", timestamp=1000)
        rows = await AdvertObservationRepository.get_by_name("Alice")
        assert rows[0].last_seen == 2000

    @pytest.mark.asyncio
    async def test_heard_count_does_not_increment_on_stale_replay(self, test_db):
        """A replayed advert with a stale timestamp must not inflate heard_count."""
        await AdvertObservationRepository.record(public_key="aa" * 32, name="Alice", timestamp=2000)
        # Stale replay: count must NOT bump.
        await AdvertObservationRepository.record(public_key="aa" * 32, name="Alice", timestamp=1000)
        rows = await AdvertObservationRepository.get_by_name("Alice")
        assert rows[0].heard_count == 1
        # Fresh observation (>= current last_seen) DOES bump.
        await AdvertObservationRepository.record(public_key="aa" * 32, name="Alice", timestamp=2000)
        rows = await AdvertObservationRepository.get_by_name("Alice")
        assert rows[0].heard_count == 2

    @pytest.mark.asyncio
    async def test_rebrand_creates_second_row(self, test_db):
        """Same key with a new name produces a separate row (rebrand history)."""
        await AdvertObservationRepository.record(public_key="aa" * 32, name="Alice", timestamp=1000)
        await AdvertObservationRepository.record(
            public_key="aa" * 32, name="Alice_v2", timestamp=2000
        )
        names = await AdvertObservationRepository.get_names_for_key("aa" * 32)
        assert {r.name for r in names} == {"Alice", "Alice_v2"}

    @pytest.mark.asyncio
    async def test_impersonation_creates_separate_rows(self, test_db):
        """Same name with different keys produces separate rows (conflict signal)."""
        await AdvertObservationRepository.record(public_key="aa" * 32, name="Alice", timestamp=1000)
        await AdvertObservationRepository.record(public_key="bb" * 32, name="Alice", timestamp=2000)
        rows = await AdvertObservationRepository.get_by_name("Alice")
        assert len({r.public_key for r in rows}) == 2

    @pytest.mark.asyncio
    async def test_public_key_lowercased_on_insert(self, test_db):
        await AdvertObservationRepository.record(public_key="AA" * 32, name="Alice", timestamp=1000)
        rows = await AdvertObservationRepository.get_by_name("Alice")
        assert rows[0].public_key == "aa" * 32

    @pytest.mark.asyncio
    async def test_get_by_name_case_insensitive(self, test_db):
        await AdvertObservationRepository.record(public_key="aa" * 32, name="Alice", timestamp=1000)
        rows = await AdvertObservationRepository.get_by_name("ALICE")
        assert len(rows) == 1

    @pytest.mark.asyncio
    async def test_get_by_key_prefix_returns_match(self, test_db):
        await AdvertObservationRepository.record(
            public_key="ab" + "00" * 31, name="Alice", timestamp=1000
        )
        rows = await AdvertObservationRepository.get_by_key_prefix("ab")
        assert len(rows) == 1
        assert rows[0].public_key.startswith("ab")


class TestAdvertObservationStats:
    """Stats aggregate counts across all rows."""

    @pytest.mark.asyncio
    async def test_empty(self, test_db):
        s = await AdvertObservationRepository.stats()
        assert s["total_pairs"] == 0
        assert s["distinct_keys"] == 0
        assert s["distinct_names"] == 0
        assert s["total_observations"] == 0

    @pytest.mark.asyncio
    async def test_counts_distinct_keys_and_names(self, test_db):
        import time

        now = int(time.time())
        # Two keys, two names; one repeat observation
        await AdvertObservationRepository.record(public_key="aa" * 32, name="Alice", timestamp=now)
        await AdvertObservationRepository.record(public_key="aa" * 32, name="Alice", timestamp=now)
        await AdvertObservationRepository.record(public_key="bb" * 32, name="Bob", timestamp=now)
        s = await AdvertObservationRepository.stats()
        assert s["total_pairs"] == 2
        assert s["distinct_keys"] == 2
        assert s["distinct_names"] == 2
        assert s["total_observations"] == 3
        assert s["pairs_last_1h"] == 2
        assert s["pairs_last_24h"] == 2


class TestListPaginated:
    """Browse + filter query backing GET /api/key-directory/list."""

    @pytest.mark.asyncio
    async def test_empty(self, test_db):
        rows, total = await AdvertObservationRepository.list_paginated()
        assert rows == []
        assert total == 0

    @pytest.mark.asyncio
    async def test_orders_by_last_seen_desc(self, test_db):
        await AdvertObservationRepository.record(public_key="aa" * 32, name="Alice", timestamp=1000)
        await AdvertObservationRepository.record(public_key="bb" * 32, name="Bob", timestamp=2000)
        rows, total = await AdvertObservationRepository.list_paginated()
        assert total == 2
        assert [r.name for r in rows] == ["Bob", "Alice"]

    @pytest.mark.asyncio
    async def test_pagination(self, test_db):
        for i in range(5):
            await AdvertObservationRepository.record(
                public_key=f"{i:02x}" * 32, name=f"Node{i}", timestamp=1000 + i
            )
        page1, total = await AdvertObservationRepository.list_paginated(limit=2, offset=0)
        page2, _ = await AdvertObservationRepository.list_paginated(limit=2, offset=2)
        assert total == 5
        assert len(page1) == 2
        assert len(page2) == 2
        # No overlap.
        assert {r.public_key for r in page1}.isdisjoint({r.public_key for r in page2})

    @pytest.mark.asyncio
    async def test_q_matches_name_substring_case_insensitive(self, test_db):
        await AdvertObservationRepository.record(public_key="aa" * 32, name="Alice", timestamp=1000)
        await AdvertObservationRepository.record(public_key="bb" * 32, name="Bob", timestamp=1000)
        rows, total = await AdvertObservationRepository.list_paginated(q="ali")
        assert total == 1
        assert rows[0].name == "Alice"

    @pytest.mark.asyncio
    async def test_q_matches_key_prefix(self, test_db):
        await AdvertObservationRepository.record(
            public_key="dead" + "00" * 30, name="Alice", timestamp=1000
        )
        await AdvertObservationRepository.record(public_key="bb" * 32, name="Bob", timestamp=1000)
        rows, total = await AdvertObservationRepository.list_paginated(q="dead")
        assert total == 1
        assert rows[0].name == "Alice"

    @pytest.mark.asyncio
    async def test_role_filter(self, test_db):
        await AdvertObservationRepository.record(
            public_key="aa" * 32, name="Alice", timestamp=1000, last_role=1
        )
        await AdvertObservationRepository.record(
            public_key="bb" * 32, name="Bob", timestamp=1000, last_role=2
        )
        rows, total = await AdvertObservationRepository.list_paginated(role=2)
        assert total == 1
        assert rows[0].name == "Bob"

    @pytest.mark.asyncio
    async def test_since_filter(self, test_db):
        await AdvertObservationRepository.record(public_key="aa" * 32, name="Old", timestamp=1000)
        await AdvertObservationRepository.record(public_key="bb" * 32, name="New", timestamp=5000)
        rows, total = await AdvertObservationRepository.list_paginated(since=4000)
        assert total == 1
        assert rows[0].name == "New"

    @pytest.mark.asyncio
    async def test_conflicts_only_picks_collisions(self, test_db):
        # Alice claimed by two distinct keys → conflict.
        await AdvertObservationRepository.record(public_key="aa" * 32, name="Alice", timestamp=1000)
        await AdvertObservationRepository.record(public_key="cc" * 32, name="Alice", timestamp=2000)
        # Bob is unique, should not appear.
        await AdvertObservationRepository.record(public_key="bb" * 32, name="Bob", timestamp=1000)
        rows, total = await AdvertObservationRepository.list_paginated(conflicts_only=True)
        assert total == 2
        assert all(r.name == "Alice" for r in rows)

    @pytest.mark.asyncio
    async def test_conflicts_only_is_case_insensitive(self, test_db):
        await AdvertObservationRepository.record(public_key="aa" * 32, name="Alice", timestamp=1000)
        await AdvertObservationRepository.record(public_key="cc" * 32, name="alice", timestamp=2000)
        rows, total = await AdvertObservationRepository.list_paginated(conflicts_only=True)
        assert total == 2

    @pytest.mark.asyncio
    async def test_q_escapes_like_metacharacters(self, test_db):
        """% and _ in user input must be matched literally, not as wildcards."""
        await AdvertObservationRepository.record(
            public_key="aa" * 32, name="A_lice", timestamp=1000
        )
        await AdvertObservationRepository.record(
            public_key="bb" * 32, name="Alice", timestamp=1000
        )
        # Without escaping, "_" would match any char and return both rows.
        rows, total = await AdvertObservationRepository.list_paginated(q="_")
        assert total == 1
        assert rows[0].name == "A_lice"

    @pytest.mark.asyncio
    async def test_combined_filters(self, test_db):
        await AdvertObservationRepository.record(
            public_key="aa" * 32, name="AlphaRptr", timestamp=5000, last_role=2
        )
        await AdvertObservationRepository.record(
            public_key="bb" * 32, name="AlphaClient", timestamp=5000, last_role=1
        )
        await AdvertObservationRepository.record(
            public_key="cc" * 32, name="OtherRptr", timestamp=1000, last_role=2
        )
        rows, total = await AdvertObservationRepository.list_paginated(
            q="alpha", role=2, since=4000
        )
        assert total == 1
        assert rows[0].name == "AlphaRptr"
