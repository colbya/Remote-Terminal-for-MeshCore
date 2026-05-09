"""Tests for the pure-function helpers in app.services.key_directory_helpers."""

import time

from app.models import AdvertObservation
from app.services.key_directory_helpers import (
    build_conflicts_reply,
    build_help_reply,
    build_history_reply,
    build_key_reply,
    build_name_reply,
    build_stats_reply,
    fmt_age,
    parse_command,
    short_key,
    truncate,
)


def _obs(
    *,
    public_key: str = "aa" * 32,
    name: str = "Alice",
    first_seen: int | None = None,
    last_seen: int | None = None,
    heard_count: int = 1,
    last_role: int | None = 1,
) -> AdvertObservation:
    now = int(time.time())
    return AdvertObservation(
        public_key=public_key,
        name=name,
        first_seen=first_seen if first_seen is not None else now,
        last_seen=last_seen if last_seen is not None else now,
        heard_count=heard_count,
        last_role=last_role,
    )


class TestParseCommand:
    def test_question_prefix_name(self):
        assert parse_command("?name Alice", ["?", "!"]) == ("name", "Alice")

    def test_bang_prefix_key(self):
        assert parse_command("!key abcdef", ["?", "!"]) == ("key", "abcdef")

    def test_bare_prefix_returns_help(self):
        assert parse_command("?", ["?"]) == ("help", "")

    def test_no_prefix_returns_none(self):
        assert parse_command("hello there", ["?"]) is None

    def test_unknown_command_returns_none(self):
        assert parse_command("?ping", ["?"]) is None

    def test_stats_no_arg(self):
        assert parse_command("?stats", ["?"]) == ("stats", "")

    def test_extra_whitespace_trimmed(self):
        assert parse_command("  ?name   Alice  ", ["?"]) == ("name", "Alice")

    def test_command_is_case_insensitive(self):
        assert parse_command("?NAME Alice", ["?"]) == ("name", "Alice")


class TestFmtAge:
    def test_minutes(self):
        now = 10_000
        assert fmt_age(now - 120, now=now) == "2m"

    def test_hours(self):
        now = 10_000
        assert fmt_age(now - 7200, now=now) == "2h"

    def test_days(self):
        now = 1_000_000
        assert fmt_age(now - 3 * 86400, now=now) == "3d"

    def test_zero_returns_question(self):
        assert fmt_age(0) == "?"


class TestShortKey:
    def test_returns_first_six(self):
        assert short_key("ABCDEF1234567890") == "abcdef"


class TestTruncate:
    def test_short_unchanged(self):
        assert truncate("hello") == "hello"

    def test_long_truncated_with_ellipsis(self):
        text = "a" * 300
        result = truncate(text)
        assert result.endswith("…")
        assert len(result.encode("utf-8")) <= 190


class TestBuildHelpReply:
    def test_includes_first_prefix(self):
        out = build_help_reply(["?", "!"])
        assert "?key" in out
        assert "?stats" in out


class TestBuildStatsReply:
    def test_format(self):
        stats = {
            "total_pairs": 10,
            "distinct_keys": 7,
            "distinct_names": 8,
            "total_observations": 42,
            "pairs_last_1h": 1,
            "pairs_last_24h": 3,
        }
        out = build_stats_reply(stats)
        assert "7 keys" in out
        assert "8 names" in out
        assert "42 obs" in out


class TestBuildNameReply:
    def test_no_match(self):
        assert "not found" in build_name_reply("ghost", [])

    def test_single_match_no_conflict(self):
        out = build_name_reply("Alice", [_obs()])
        assert "name 'Alice'" in out
        assert "CONFLICT" not in out

    def test_two_keys_flags_conflict(self):
        out = build_name_reply(
            "Alice",
            [_obs(public_key="aa" * 32), _obs(public_key="bb" * 32)],
        )
        assert "CONFLICT" in out


class TestBuildKeyReply:
    def test_single_key_lists_all_names(self):
        rows = [
            _obs(public_key="aa" * 32, name="Alice"),
            _obs(public_key="aa" * 32, name="Alice_v2"),
        ]
        out = build_key_reply("aa", rows)
        assert "Alice" in out
        assert "Alice_v2" in out

    def test_many_keys_lists_each(self):
        rows = [
            _obs(public_key="aa" * 32, name="Alice"),
            _obs(public_key="bb" * 32, name="Bob"),
        ]
        out = build_key_reply("a", rows)
        assert "2 keys" in out


class TestBuildHistoryReply:
    def test_single_key_history(self):
        rows = [
            _obs(public_key="aa" * 32, name="Alice"),
            _obs(public_key="aa" * 32, name="Alice_v2"),
        ]
        out = build_history_reply("aa", rows)
        assert "history" in out

    def test_ambiguous_keys(self):
        rows = [
            _obs(public_key="aa" * 32, name="Alice"),
            _obs(public_key="ab" * 32, name="Alice"),
        ]
        out = build_history_reply("a", rows)
        assert "ambiguous" in out


class TestBuildConflictsReply:
    def test_single_key_no_conflict(self):
        out = build_conflicts_reply("Alice", [_obs()])
        assert "no conflict" in out

    def test_multiple_keys_flagged(self):
        rows = [
            _obs(public_key="aa" * 32),
            _obs(public_key="bb" * 32),
        ]
        out = build_conflicts_reply("Alice", rows)
        assert "CONFLICT" in out
