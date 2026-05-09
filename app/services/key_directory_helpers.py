"""Pure-function helpers for Key Directory: command parsing and reply formatting.

No database access, no I/O. The fanout responder fetches data from the
repository and passes it to these helpers, which build the terse strings sent
over LoRa. Keeping these as pure functions makes them trivial to unit-test
and lets the REST router reuse the formatting if desired.
"""

from __future__ import annotations

import time

from app.models import AdvertObservation

# Commands the responder accepts. Anything else after a recognized prefix is
# either ignored (so we don't reply to chatter) or returns an unknown-cmd hint
# only when help is explicitly requested.
COMMANDS: frozenset[str] = frozenset({"key", "name", "history", "conflicts", "stats", "help"})

# Short labels for device roles in terse replies.
ROLE_LABELS: dict[int, str] = {
    0: "?",
    1: "client",
    2: "rptr",
    3: "room",
    4: "sensor",
}

KEY_PREFIX_LEN = 6  # 24 bits — collision-resistant for typical mesh sizes
MIN_KEY_PREFIX_QUERY = 4  # don't allow ?key prefixes shorter than this
MAX_REPLY_BYTES = 190  # leave headroom under the ~200-byte LoRa payload limit


def parse_command(text: str, prefixes: list[str]) -> tuple[str, str] | None:
    """Parse text as a directory command.

    Returns ``(command, argument)`` if the message starts with one of the
    configured prefixes immediately followed by a recognized command word.
    Returns ``None`` for non-command chatter so the responder stays quiet.

    Examples (with prefix '?'):
        '?name Alice' -> ('name', 'Alice')
        '?stats'      -> ('stats', '')
        'hello there' -> None
        '?ping'       -> None  (unknown command)
    """
    text = text.strip()
    if not text:
        return None
    for prefix in prefixes:
        if not prefix or not text.startswith(prefix):
            continue
        body = text[len(prefix) :].strip()
        if not body:
            return ("help", "")
        head, _, rest = body.partition(" ")
        cmd = head.lower()
        if cmd not in COMMANDS:
            return None
        return (cmd, rest.strip())
    return None


def short_key(public_key: str) -> str:
    """Return the first KEY_PREFIX_LEN hex chars of a public key, lowercased."""
    return (public_key or "").lower()[:KEY_PREFIX_LEN]


def fmt_age(unix_ts: int | None, now: int | None = None) -> str:
    """Compact 'time ago' rendering: '4m', '2h', '3d'."""
    if not unix_ts:
        return "?"
    n = now if now is not None else int(time.time())
    delta = n - int(unix_ts)
    if delta < 0:
        return "now"
    if delta < 3600:
        return f"{max(delta // 60, 0)}m"
    if delta < 86400:
        return f"{delta // 3600}h"
    return f"{delta // 86400}d"


def role_label(role: int | None) -> str:
    if role is None:
        return "?"
    return ROLE_LABELS.get(int(role), "?")


def truncate(text: str, limit: int = MAX_REPLY_BYTES) -> str:
    """Truncate text to ``limit`` UTF-8 bytes, marking the cut with '…' (3 bytes).

    LoRa MeshCore packets cap a message body at roughly 200 bytes; we leave
    ~10 bytes of headroom for envelope overhead.
    """
    if not text:
        return text
    encoded = text.encode("utf-8")
    if len(encoded) <= limit:
        return text
    if limit <= 3:
        return ""
    cut = encoded[: limit - 3]
    while True:
        try:
            return cut.decode("utf-8") + "…"
        except UnicodeDecodeError:
            cut = cut[:-1]


def build_help_reply(prefixes: list[str]) -> str:
    p = prefixes[0] if prefixes else "?"
    return (
        f"KeyDir cmds ({p}): "
        f"{p}key <hex>  {p}name <name>  {p}history <hex>  "
        f"{p}conflicts <name>  {p}stats  {p}help"
    )


def build_stats_reply(stats: dict[str, int]) -> str:
    return (
        f"KeyDir: {stats['distinct_keys']} keys / "
        f"{stats['distinct_names']} names / "
        f"{stats['total_observations']} obs  "
        f"1h:{stats['pairs_last_1h']} 24h:{stats['pairs_last_24h']}"
    )


def build_name_reply(query: str, rows: list[AdvertObservation]) -> str:
    """Reply for ``?name <query>``.

    Surfaces every key that has advertised under this name (exact, case-
    insensitive). When more than one key is found, that's the impersonation
    signal and we tag the reply with 'CONFLICT'.
    """
    if not rows:
        return f"name '{query}': not found"
    label = "CONFLICT" if len(rows) > 1 else "name"
    parts = [
        f"{short_key(r.public_key)}[{role_label(r.last_role)}] "
        f"x{r.heard_count} {fmt_age(r.last_seen)}"
        for r in rows[:5]
    ]
    suffix = "" if len(rows) <= 5 else f" +{len(rows) - 5} more"
    return f"{label} '{query}': " + " | ".join(parts) + suffix


def build_key_reply(query: str, rows: list[AdvertObservation]) -> str:
    """Reply for ``?key <prefix>``.

    Lists every (key, name) row whose public_key starts with the prefix.
    When the prefix collapses to a single key, surfaces all names ever used
    by that key (cross-name discovery).
    """
    if not rows:
        return f"key '{query}': not found"

    # Group by full public_key
    by_key: dict[str, list[AdvertObservation]] = {}
    for r in rows:
        by_key.setdefault(r.public_key, []).append(r)

    if len(by_key) == 1:
        # One key, possibly many names — show rebrand history compactly
        key = next(iter(by_key))
        names = by_key[key]
        # names already ordered by last_seen DESC from the repository
        name_strs = [f"{n.name}({fmt_age(n.last_seen)} x{n.heard_count})" for n in names[:5]]
        suffix = "" if len(names) <= 5 else f" +{len(names) - 5}"
        return f"{short_key(key)}: " + " | ".join(name_strs) + suffix

    # Many keys — show one line per key with its most-recent name
    lines: list[str] = []
    for key, names in list(by_key.items())[:5]:
        top = names[0]  # last_seen DESC means [0] is most recent
        lines.append(
            f"{short_key(key)}={top.name}[{role_label(top.last_role)}] "
            f"x{top.heard_count} {fmt_age(top.last_seen)}"
        )
    suffix = "" if len(by_key) <= 5 else f" +{len(by_key) - 5} more keys"
    return f"key '{query}' ({len(by_key)} keys): " + " | ".join(lines) + suffix


def build_history_reply(query: str, rows: list[AdvertObservation]) -> str:
    """Reply for ``?history <key prefix>``.

    Returns the rebrand history (all names ever used by the matched key)
    with first-seen and last-seen timestamps in compact 'X ago' form.
    """
    if not rows:
        return f"history '{query}': not found"

    by_key: dict[str, list[AdvertObservation]] = {}
    for r in rows:
        by_key.setdefault(r.public_key, []).append(r)

    if len(by_key) > 1:
        keys = " ".join(short_key(k) for k in list(by_key)[:6])
        return f"history '{query}' ambiguous ({len(by_key)} keys: {keys})"

    key = next(iter(by_key))
    names = by_key[key]
    name_strs = [
        f"{n.name} (first {fmt_age(n.first_seen)}, last {fmt_age(n.last_seen)}, x{n.heard_count})"
        for n in names[:6]
    ]
    suffix = "" if len(names) <= 6 else f" +{len(names) - 6}"
    return f"{short_key(key)} history: " + " | ".join(name_strs) + suffix


def build_conflicts_reply(query: str, rows: list[AdvertObservation]) -> str:
    """Reply for ``?conflicts <name>``.

    Lists every key that has ever advertised under the given name. One key
    means no conflict; multiple keys means impersonation potential.
    """
    if not rows:
        return f"conflicts '{query}': not found"

    by_key: dict[str, AdvertObservation] = {}
    for r in rows:
        # Take the most-recent row per key (rows arrive ordered last_seen DESC)
        by_key.setdefault(r.public_key, r)

    if len(by_key) == 1:
        only = next(iter(by_key.values()))
        return (
            f"'{query}': single key {short_key(only.public_key)} "
            f"x{only.heard_count} (last {fmt_age(only.last_seen)}) — no conflict"
        )

    parts = [
        f"{short_key(k)}[{role_label(r.last_role)}] x{r.heard_count} {fmt_age(r.last_seen)}"
        for k, r in list(by_key.items())[:6]
    ]
    suffix = "" if len(by_key) <= 6 else f" +{len(by_key) - 6}"
    return f"CONFLICT '{query}' ({len(by_key)} keys): " + " | ".join(parts) + suffix
