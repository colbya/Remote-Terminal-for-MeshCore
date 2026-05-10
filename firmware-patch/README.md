# MeshCore firmware patch — per-key send commands (Phase 3)

This directory holds the proposed firmware changes that unlock true
multi-identity transmission on RemoteTerm. They are sketches against
[meshcore-dev/MeshCore](https://github.com/meshcore-dev/MeshCore) and
have **not been built or flashed** in this worktree — the user does not
have a development radio attached to this environment. Once the firmware
is forked, built, and flashed to a test device, the backend lights up the
new code paths automatically (capability detection in
`app/services/firmware_capabilities.py`).

## Why custom firmware

Phase 1/2 of multi-identity work without firmware changes:

- Phase 1 receives DMs as N identities by trying every loaded private key
  in software (see `app/decoder.py:try_decrypt_dm_multi`).
- Phase 2 sends as a chosen identity by hot-swapping the radio's stored
  key (`import_private_key`). Each swap is a flash write — fine for
  deliberate user-driven swaps, bad for high-frequency bot traffic.

Phase 3 eliminates the swap by giving the firmware a small RAM-backed
key cache and three new commands that take an explicit slot. The radio's
default identity (the one in flash) stays the firmware's "self," but
any individual TX can be signed/encrypted under any cached slot.

## New companion-protocol commands

Three additive commands, no removals, fully backward-compatible:

| Cmd  | Name                   | Payload                                      | Purpose                                            |
|------|------------------------|----------------------------------------------|----------------------------------------------------|
| 0x40 | `LOAD_KEY_SLOT`        | `slot_idx(1) \|\| private_key(64)`           | Load an Ed25519 keypair into RAM slot `slot_idx`.  |
| 0x41 | `SEND_MSG_WITH_KEY`    | `slot_idx(1) \|\| attempt(1) \|\| timestamp(4) \|\| dest(\*) \|\| text(\*)` | Send a DM signed/encrypted by the slot's keypair. |
| 0x42 | `SEND_ADVERT_WITH_KEY` | `slot_idx(1) \|\| flood(1)`                  | Broadcast an advert under the slot's keypair.      |

Slot count: 4 RAM slots (slot_idx 0..3). Slot 0 is reserved as the
firmware's flash-resident self (auto-loaded on boot); slots 1..3 are
operator-managed via `LOAD_KEY_SLOT`. Slot wipe on reboot — keys are RAM
only, no flash wear.

A capability-discovery extension to the existing `GET_DEVICE_INFO`
response is needed so the backend can detect whether forked firmware is
running. Add a `features_v2` bitfield with `FEATURE_PER_KEY_SEND = 0x01`.

## Files to modify in MeshCore firmware

The patch sketches below assume the upstream layout as of 2026-Q1. Line
numbers will drift; treat the diffs as scaffolding, not literal patches.

### `src/Identity.h`

```cpp
class IdentityCache {
public:
    static constexpr size_t kSlotCount = 4;

    // Load a keypair into RAM slot. Slot 0 is the device identity and is
    // auto-populated from flash on boot; loading slot 0 is a no-op error.
    bool loadSlot(uint8_t slotIdx, const uint8_t privateKey[64]);

    // Read-only access for sign/encrypt paths. Returns nullptr if slot
    // is unloaded.
    const Identity* slot(uint8_t slotIdx) const;

    void clearAll();  // called on reboot
};
```

### `src/Mesh.cpp` — companion protocol dispatch

```cpp
case 0x40:  // LOAD_KEY_SLOT
    handleLoadKeySlot(payload + 1, len - 1);
    break;

case 0x41:  // SEND_MSG_WITH_KEY
    handleSendMsgWithKey(payload + 1, len - 1);
    break;

case 0x42:  // SEND_ADVERT_WITH_KEY
    handleSendAdvertWithKey(payload + 1, len - 1);
    break;
```

### `src/Mesh.cpp` — handlers (pseudocode)

```cpp
void Mesh::handleSendMsgWithKey(const uint8_t* payload, size_t len) {
    if (len < 1 + 1 + 4 + 1) {
        sendErr("payload too short");
        return;
    }
    uint8_t slotIdx = payload[0];
    const Identity* id = identityCache.slot(slotIdx);
    if (!id) {
        sendErr("slot unloaded");
        return;
    }
    // Same encryption pipeline as SEND_MSG, but sign/encrypt with `id`
    // instead of `localIdentity`. Build the packet, sign with id->scalar,
    // ECDH(id->scalar, dest_pub), AES with shared secret. TX as usual.
    Packet p = buildDmPacket(id, payload + 1, len - 1);
    radio.transmit(p);
    sendOk();
}

void Mesh::handleSendAdvertWithKey(const uint8_t* payload, size_t len) {
    if (len < 2) { sendErr("payload too short"); return; }
    uint8_t slotIdx = payload[0];
    bool flood = payload[1] != 0;
    const Identity* id = identityCache.slot(slotIdx);
    if (!id) { sendErr("slot unloaded"); return; }
    Packet advert = buildAdvert(id, /*name=*/localDeviceName, /*loc=*/localCoords);
    advert.sign(id->scalar, id->prefix);
    if (flood) radio.flood(advert); else radio.zeroHop(advert);
    sendOk();
}
```

### `src/Mesh.cpp` — feature flags in DEVICE_INFO

```cpp
// In handleGetDeviceInfo:
out.features_v2 = 0;
out.features_v2 |= FEATURE_PER_KEY_SEND;  // 0x01
```

## Estimated effort

Per the original Agent assessment, ~20–40 LOC across the three handlers
plus ~100 LOC for the slot cache. Plus the feature flag. Plus tests.
Reasonable weekend-project for someone familiar with the firmware.

## Validation harness

Once flashed, the user can validate the firmware with the Python harness
at `scripts/test_per_key_send.py` (provided alongside this directory).
The harness:

1. Connects to the radio and reads `device_info`. Asserts
   `features_v2 & FEATURE_PER_KEY_SEND` is set.
2. Generates a fresh keypair locally.
3. Calls `LOAD_KEY_SLOT(1, private_key)`.
4. Calls `SEND_ADVERT_WITH_KEY(1, flood=True)`.
5. Sniffs the air via a second radio (or a co-located Python decoder) and
   verifies the advert was signed by the new key, not the device's stored
   key.

If the harness passes, the backend's `firmware_capabilities` detector will
flip to `per_key_send=True` automatically on next radio connect. Bots
bound to non-active identities will then run independently of the active
identity, and the user's identities will be able to send concurrently.

## Status

**Implementation prepared, awaiting firmware verification.** No code in
this PR depends on the firmware patch being merged — capability detection
defaults to "off," and the per-key send paths fall through to the legacy
hot-swap behavior on stock firmware.
