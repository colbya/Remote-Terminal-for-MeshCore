# MeshCore firmware fork — per-key send (Phase 3)

This directory documents the firmware changes that unlock true
multi-identity transmission on RemoteTerm. **The fork now exists** at
`C:/Projects/meshcore/MeshCore` on branch `feature/per-key-send`. The
code has been written but **not built or flashed** in this environment —
final validation requires a development radio.

## Why custom firmware

Phases 1/2 of multi-identity work without firmware changes:

- Phase 1 receives DMs as N identities by trying every loaded private key
  in software (see `app/decoder.py:try_decrypt_dm_multi`).
- Phase 2 sends as a chosen identity by hot-swapping the radio's stored
  key (`import_private_key`). Each swap is a flash write — fine for
  deliberate user-driven swaps, bad for high-frequency bot traffic.

Phase 3 eliminates the swap by giving the firmware a small RAM-backed
key cache and three new commands that take an explicit slot. The radio's
default identity (in flash) stays the firmware's "self," but any
individual TX can be signed/encrypted under any cached slot.

## What the fork actually changed

Branch: `feature/per-key-send` against meshcore-dev/MeshCore@1a7b361.

| File                                              | Change |
|---------------------------------------------------|--------|
| `examples/companion_radio/IdentityCache.h` (NEW)  | RAM slot manager (4 slots; slot 0 = device flash identity, slots 1-3 = host-managed) |
| `examples/companion_radio/IdentityCache.cpp` (NEW)| Same |
| `examples/companion_radio/MyMesh.h`               | Adds `IdentityCache _identity_cache` member, `sendMessageWithKey` and `createAdvertWithKey` declarations, bumps `FIRMWARE_VERSION` to `v1.15.0+pks1` |
| `examples/companion_radio/MyMesh.cpp`             | Three new command handlers (`CMD_LOAD_KEY_SLOT`=65, `CMD_SEND_MSG_WITH_KEY`=66, `CMD_SEND_ADVERT_WITH_KEY`=67), `features_v2` field appended to `CMD_DEVICE_QEURY` response, `_identity_cache` bound to `self_id` in `begin()` and re-bound in the `CMD_IMPORT_PRIVATE_KEY` handler, full implementations of `sendMessageWithKey` (computes shared secret freshly without touching the `ContactInfo` cache) and `createAdvertWithKey` (uses device's display name + coords under the slot's keypair) |

No upstream API was modified — `BaseChatMesh::sendMessage`, `createAdvert`,
`createDatagram`, etc. are all called with explicit `LocalIdentity`
arguments (which they already accept). The fork only adds new entry
points alongside.

## Companion-protocol additions

| Cmd  | Name                     | Payload                                                              |
|------|--------------------------|----------------------------------------------------------------------|
| 65   | `CMD_LOAD_KEY_SLOT`      | `slot_idx(1) \|\| private_key(64)`                                   |
| 66   | `CMD_SEND_MSG_WITH_KEY`  | `slot_idx(1) \|\| attempt(1) \|\| timestamp(4) \|\| pub_prefix(6) \|\| text(*)` |
| 67   | `CMD_SEND_ADVERT_WITH_KEY` | `slot_idx(1) \|\| flood(1)`                                        |

### Reply / push frame extensions (v11+)

To let the host route ACKs back to the correct per-identity outbox,
two existing reply codes grew a trailing `sender_slot(1)` byte. Older
clients that stop reading at the prior length ignore it.

| Code                       | Stock len | v11+ len | Trailing byte           |
|----------------------------|-----------|----------|-------------------------|
| `RESP_CODE_SENT`           | 10        | 11       | `sender_slot` (per-key only) |
| `PUSH_CODE_SEND_CONFIRMED` | 9         | 10       | `sender_slot` (always)  |

`sender_slot=0` means the stock CMD_SEND_TXT_MSG path (device flash
identity); 1..3 are the per-key host slots.

### Single-flight send guard

The firmware's `txt_send_timeout` is a single shared global slot. The
per-key send handler refuses with `ERR_CODE_BAD_STATE` if a stock-path
send is currently in flight (`txt_send_timeout != 0`), so the per-key
send doesn't silently stomp the prior timeout. The host should already
serialize sends via the bot send lock; this is defense in depth.

Slot count: 4 RAM slots (slot_idx 0..3). Slot 0 is reserved for the
firmware's flash identity (auto-loaded on boot from `self_id`); slots
1..3 are operator-managed via `LOAD_KEY_SLOT`. Slot wipe on reboot —
keys live in RAM only, no flash wear.

## Capability discovery

`CMD_DEVICE_QEURY` (0x16) response is extended with a 2-byte little-endian
`features_v2` bitfield appended after `path_hash_mode` (the current v10
end of the response). Stock firmware doesn't add the field; older
clients ignore the trailing bytes.

```c
#define FEATURE_V2_PER_KEY_SEND  0x0001
```

The backend's `app/services/firmware_capabilities.py` checks for the
feature in two ways (logical OR):

1. `device_info["features_v2"] & FEATURE_PER_KEY_SEND` — the canonical
   signal, used once the upstream Python SDK starts parsing the new field.
2. `device_info["ver"]` ending in `+pks<N>` — fallback that works today
   without an SDK change. The fork sets `FIRMWARE_VERSION` to
   `v1.15.0+pks1`.

Either signal is sufficient. When the SDK eventually parses
`features_v2`, the version-suffix path becomes belt-and-suspenders.

## How to use the fork

```powershell
# 1) The fork is already cloned locally:
cd C:\Projects\meshcore\MeshCore
git status   # on branch feature/per-key-send

# 2) Push to your own GitHub fork if you want CI to build the firmware:
gh repo fork meshcore-dev/MeshCore --remote=false   # if you haven't already
git remote add my-fork https://github.com/<you>/MeshCore.git
git push -u my-fork feature/per-key-send

# 3) Build for your target board (PlatformIO):
pio run -e <your-board-env>   # e.g. pio run -e RAK4631_companion

# 4) Flash:
pio run -e <your-board-env> -t upload

# 5) Validate:
cd C:\Projects\meshcore\remoteterm-meshcore-multi-identity
PYTHONPATH=. uv run python scripts/test_per_key_send.py --transport serial --port <your-port>
```

## What I haven't done (because no hardware was attached)

- **Compile** the firmware. The C++ should be syntactically valid (mirrors
  patterns from existing handlers in the same file) but the actual build
  will surface anything I missed — header includes, missing forward
  declarations, type mismatches.
- **Flash** to a test device.
- **Run** `scripts/test_per_key_send.py` against a real radio.
- **Verify** the advert under the slot's key actually decodes correctly
  on a second radio, signed by the slot's pubkey not the device's.

If the build complains about something, the most likely culprits are:

1. `MAX_ADVERT_DATA_SIZE` and `ADV_TYPE_CHAT` need explicit `#include` —
   they live in `helpers/AdvertDataHelpers.h` which `MyMesh.cpp` already
   pulls in transitively, but check.
2. `MAX_TEXT_LEN` and `MSG_SEND_*` constants come from `BaseChatMesh.h`.
   Same — already in the include chain.
3. The `friend`/`protected` access: `BaseChatMesh::createDatagram` is
   inherited from `mesh::Mesh` as public, so calling from `MyMesh` should
   be fine. If the compiler complains, the fix is making the new methods
   `protected:` with a `friend` declaration — but I'd be surprised.
4. `_radio` is a protected member of `Mesh` — used by `sendMessage`
   already, so it's accessible from `MyMesh::sendMessageWithKey`.

## Status

**Implementation complete on the firmware fork; awaiting build + flash +
validation against real hardware.** The backend ships in a state where
stock firmware is the default — every Phase 3 code path falls back to
Phase 2 hot-swap behavior until `firmware_capabilities.has_per_key_send()`
flips on, and that flip happens automatically once a flashed radio
identifies itself as forked firmware.
