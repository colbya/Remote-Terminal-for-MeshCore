import { useCallback, useEffect, useMemo, useState } from 'react';
import { Bot, KeyRound, Plus, Trash2, Loader2, Power, AlertTriangle } from 'lucide-react';
import { Button } from '../ui/button';
import { Input } from '../ui/input';
import { Label } from '../ui/label';
import { Separator } from '../ui/separator';
import { Checkbox } from '../ui/checkbox';
import { toast } from '../ui/sonner';
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from '../ui/dialog';
import { api } from '../../api';
import { useIdentities } from '../../contexts/IdentitiesContext';
import type { Identity } from '../../types';

interface Props {
  className?: string;
}

const HEX_KEY_RE = /^[0-9a-fA-F]{128}$/;

function shortPub(pubkey: string): string {
  return pubkey.length > 20 ? `${pubkey.slice(0, 12)}…${pubkey.slice(-4)}` : pubkey;
}

function colorFromPubkey(pubkey: string): string {
  // Stable hash → HSL hue. Visual identifier per identity that doesn't depend on the name.
  let h = 0;
  for (let i = 0; i < pubkey.length; i += 1) {
    h = (h * 31 + pubkey.charCodeAt(i)) % 360;
  }
  return `hsl(${h}, 65%, 55%)`;
}

export function SettingsIdentitiesSection({ className }: Props) {
  const { identities, loading, refresh } = useIdentities();
  const [busyId, setBusyId] = useState<number | null>(null);
  const [confirmDelete, setConfirmDelete] = useState<Identity | null>(null);
  const [confirmActivate, setConfirmActivate] = useState<Identity | null>(null);
  const [globalDisabled, setGlobalDisabled] = useState(false);

  // Seed the kill-switch checkbox from the persisted DB value. Without this,
  // an external geo-fence script that flipped the flag wouldn't be reflected
  // and the user's first click would inadvertently re-enable adverts.
  useEffect(() => {
    api
      .getSettings()
      .then((settings) => setGlobalDisabled(Boolean(settings.adverts_globally_disabled)))
      .catch(() => {
        // Older backends won't have the field; default to false (the previous behavior).
      });
  }, []);

  const onCreate = useCallback(
    async (payload: { name: string; private_key_hex: string; is_bot: boolean }) => {
      try {
        await api.createIdentity(payload);
        toast.success(`Imported identity "${payload.name}"`);
        await refresh();
      } catch (err) {
        toast.error('Failed to import identity', { description: String(err) });
        throw err;
      }
    },
    [refresh]
  );

  const onRename = useCallback(
    async (identity: Identity, name: string) => {
      if (!name || name === identity.name) return;
      setBusyId(identity.id);
      try {
        await api.updateIdentity(identity.id, { name });
        await refresh();
      } catch (err) {
        toast.error('Rename failed', { description: String(err) });
      } finally {
        setBusyId(null);
      }
    },
    [refresh]
  );

  const onDelete = useCallback(
    async (identity: Identity, force: boolean) => {
      setBusyId(identity.id);
      try {
        await api.deleteIdentity(identity.id, force);
        toast.success(`Deleted identity "${identity.name}"`);
        setConfirmDelete(null);
        await refresh();
      } catch (err) {
        toast.error('Delete failed', { description: String(err) });
      } finally {
        setBusyId(null);
      }
    },
    [refresh]
  );

  const onActivate = useCallback(
    async (identity: Identity) => {
      setBusyId(identity.id);
      try {
        await api.activateIdentity(identity.id);
        toast.success(`Activated "${identity.name}"`, {
          description: 'Radio firmware reloaded; advert sent on the mesh.',
        });
        setConfirmActivate(null);
        await refresh();
      } catch (err) {
        toast.error('Activate failed', { description: String(err) });
      } finally {
        setBusyId(null);
      }
    },
    [refresh]
  );

  const onToggleAdvertise = useCallback(
    async (identity: Identity, next: boolean) => {
      setBusyId(identity.id);
      try {
        await api.updateIdentity(identity.id, { advertise_enabled: next });
        await refresh();
      } catch (err) {
        toast.error('Advertise toggle failed', { description: String(err) });
      } finally {
        setBusyId(null);
      }
    },
    [refresh]
  );

  const onToggleGlobalDisable = useCallback(async (next: boolean) => {
    try {
      await api.setAdvertsGloballyDisabled(next);
      setGlobalDisabled(next);
      toast.success(
        next ? 'All adverts disabled — radio will stop announcing presence.' : 'Adverts re-enabled.'
      );
    } catch (err) {
      toast.error('Global toggle failed', { description: String(err) });
    }
  }, []);

  const activeCount = useMemo(() => identities.filter((i) => i.is_active).length, [identities]);

  return (
    <div className={className}>
      <div className="space-y-4">
        <header className="space-y-1">
          <h3 className="text-base font-semibold">Identities</h3>
          <p className="text-sm text-muted-foreground">
            Multiple Ed25519 keypairs this base station can decrypt direct messages for. The radio's
            loaded firmware identity is shown as <strong>Active</strong>; only that identity sends
            and the radio firmware ACKs DMs only for it. DMs to other identities still arrive —
            senders may retry without an ACK; deduplication makes that safe.
          </p>
        </header>

        <AddIdentityCard onSubmit={onCreate} />

        <Separator />

        <div className="space-y-2">
          {loading ? (
            <div className="flex items-center gap-2 text-sm text-muted-foreground py-6">
              <Loader2 className="size-4 animate-spin" /> Loading identities…
            </div>
          ) : identities.length === 0 ? (
            <div className="rounded-md border border-input bg-muted/20 px-4 py-6 text-sm text-muted-foreground">
              No identities stored yet. Add one above to start receiving DMs for additional keys.
            </div>
          ) : (
            identities.map((identity) => (
              <IdentityRow
                key={identity.id}
                identity={identity}
                disabled={busyId !== null && busyId !== identity.id}
                onRename={(name) => onRename(identity, name)}
                onDelete={() => setConfirmDelete(identity)}
                onActivate={() => setConfirmActivate(identity)}
                onToggleAdvertise={(next) => onToggleAdvertise(identity, next)}
              />
            ))
          )}
          {!loading && activeCount === 0 && identities.length > 0 && (
            <p className="text-xs text-warning">
              No active identity — the radio is not loaded with any of these keys. DM decryption
              still works (Phase 1) but outgoing messages won't be attributed correctly until an
              identity is activated (Phase 2).
            </p>
          )}
        </div>
      </div>

      <div className="mt-4 rounded-md border border-input p-3 flex items-center gap-3">
        <Checkbox
          checked={globalDisabled}
          onCheckedChange={(v) => onToggleGlobalDisable(v === true)}
          id="global-advert-disable"
        />
        <Label htmlFor="global-advert-disable" className="text-sm leading-snug cursor-pointer">
          <span className="flex items-center gap-2 font-medium">
            <AlertTriangle className="size-4 text-warning" />
            Disable all adverts globally
          </span>
          <span className="text-xs text-muted-foreground block mt-0.5">
            Geo-fence integration: external scripts can flip this via{' '}
            <code className="font-mono">POST /api/identities/adverts/global-disable</code> to
            suppress adverts when you're away from home. Per-identity advertise toggles are AND'd
            with this flag.
          </span>
        </Label>
      </div>

      <Dialog
        open={confirmActivate !== null}
        onOpenChange={(open) => !open && setConfirmActivate(null)}
      >
        <DialogContent>
          <DialogHeader>
            <DialogTitle>Switch active identity?</DialogTitle>
            <DialogDescription>
              <p className="mb-2">
                Activating <strong>{confirmActivate?.name}</strong> writes its private key into the
                radio's flash memory. The radio will broadcast a fresh advert under this identity.
              </p>
              <p className="text-xs text-warning">
                Flash wear: this identity has been activated{' '}
                <strong>{confirmActivate?.activation_count ?? 0}</strong> time
                {confirmActivate?.activation_count === 1 ? '' : 's'}. Frequent swaps shorten the
                radio's flash life — use deliberately.
              </p>
            </DialogDescription>
          </DialogHeader>
          <DialogFooter>
            <Button variant="ghost" onClick={() => setConfirmActivate(null)}>
              Cancel
            </Button>
            <Button
              onClick={() => confirmActivate && onActivate(confirmActivate)}
              disabled={busyId !== null}
            >
              {busyId !== null && <Loader2 className="size-4 animate-spin mr-2" />}
              Activate
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>

      <Dialog
        open={confirmDelete !== null}
        onOpenChange={(open) => !open && setConfirmDelete(null)}
      >
        <DialogContent>
          <DialogHeader>
            <DialogTitle>Delete identity?</DialogTitle>
            <DialogDescription>
              {confirmDelete?.is_active ? (
                <>
                  <strong>{confirmDelete?.name}</strong> is the active identity. Force-deleting
                  removes our DB record but the radio firmware still has this key loaded — activate
                  another identity afterward.
                </>
              ) : (
                <>
                  Soft-delete <strong>{confirmDelete?.name}</strong>? Stored messages keep their
                  identity attribution, but the key is removed from the keystore.
                </>
              )}
            </DialogDescription>
          </DialogHeader>
          <DialogFooter>
            <Button variant="ghost" onClick={() => setConfirmDelete(null)}>
              Cancel
            </Button>
            <Button
              variant="destructive"
              onClick={() => confirmDelete && onDelete(confirmDelete, confirmDelete.is_active)}
              disabled={busyId !== null}
            >
              {confirmDelete?.is_active ? 'Force delete' : 'Delete'}
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </div>
  );
}

interface AddIdentityProps {
  onSubmit: (payload: { name: string; private_key_hex: string; is_bot: boolean }) => Promise<void>;
}

function AddIdentityCard({ onSubmit }: AddIdentityProps) {
  const [open, setOpen] = useState(false);
  const [name, setName] = useState('');
  const [keyHex, setKeyHex] = useState('');
  const [isBot, setIsBot] = useState(false);
  const [submitting, setSubmitting] = useState(false);

  const reset = useCallback(() => {
    setName('');
    setKeyHex('');
    setIsBot(false);
  }, []);

  const valid = name.trim().length > 0 && HEX_KEY_RE.test(keyHex.trim());

  const submit = useCallback(async () => {
    if (!valid) return;
    setSubmitting(true);
    try {
      await onSubmit({ name: name.trim(), private_key_hex: keyHex.trim(), is_bot: isBot });
      reset();
      setOpen(false);
    } catch {
      // toast handled upstream
    } finally {
      setSubmitting(false);
    }
  }, [name, keyHex, isBot, valid, onSubmit, reset]);

  if (!open) {
    return (
      <Button variant="outline" onClick={() => setOpen(true)} className="w-full justify-start">
        <Plus className="size-4 mr-2" /> Add identity
      </Button>
    );
  }

  return (
    <div className="rounded-md border border-input bg-muted/10 p-4 space-y-3">
      <div className="flex items-center gap-2">
        <KeyRound className="size-4 text-muted-foreground" />
        <h4 className="text-sm font-semibold">Import identity</h4>
      </div>

      <div className="space-y-2">
        <Label htmlFor="ident-name">Name</Label>
        <Input
          id="ident-name"
          placeholder="e.g. Alice's phone, KeyDir bot"
          value={name}
          onChange={(e) => setName(e.target.value)}
          maxLength={64}
        />
      </div>

      <div className="space-y-2">
        <Label htmlFor="ident-key">Private key (128 hex chars)</Label>
        <Input
          id="ident-key"
          placeholder="0123abcd…"
          value={keyHex}
          onChange={(e) => setKeyHex(e.target.value)}
          spellCheck={false}
          autoComplete="off"
          className="font-mono text-xs"
        />
        <p className="text-xs text-muted-foreground">
          MeshCore expanded format (scalar||prefix). Pull via the SDK's export_private_key on the
          device this identity belongs to.
        </p>
      </div>

      <div className="flex items-center gap-2">
        <Checkbox id="ident-bot" checked={isBot} onCheckedChange={(v) => setIsBot(v === true)} />
        <Label htmlFor="ident-bot" className="text-sm">
          This is a bot identity (helper bot / Key Directory responder will bind to it in Phase 2)
        </Label>
      </div>

      <div className="flex justify-end gap-2 pt-1">
        <Button
          variant="ghost"
          onClick={() => {
            reset();
            setOpen(false);
          }}
        >
          Cancel
        </Button>
        <Button onClick={submit} disabled={!valid || submitting}>
          {submitting && <Loader2 className="size-4 animate-spin mr-2" />}
          Import
        </Button>
      </div>
    </div>
  );
}

interface RowProps {
  identity: Identity;
  disabled: boolean;
  onRename: (name: string) => void;
  onDelete: () => void;
  onActivate: () => void;
  onToggleAdvertise: (next: boolean) => void;
}

function IdentityRow({
  identity,
  disabled,
  onRename,
  onDelete,
  onActivate,
  onToggleAdvertise,
}: RowProps) {
  const [editingName, setEditingName] = useState(false);
  const [draft, setDraft] = useState(identity.name);
  const color = colorFromPubkey(identity.public_key);

  return (
    <div className="rounded-md border border-input px-3 py-2 flex items-center gap-3">
      <div
        className="size-9 rounded-full flex items-center justify-center text-white text-sm font-semibold"
        style={{ backgroundColor: color }}
        aria-hidden
      >
        {identity.name.charAt(0).toUpperCase() || '?'}
      </div>

      <div className="flex-1 min-w-0">
        {editingName ? (
          <div className="flex items-center gap-2">
            <Input
              value={draft}
              onChange={(e) => setDraft(e.target.value)}
              onBlur={() => {
                onRename(draft);
                setEditingName(false);
              }}
              onKeyDown={(e) => {
                if (e.key === 'Enter') {
                  onRename(draft);
                  setEditingName(false);
                }
                if (e.key === 'Escape') {
                  setDraft(identity.name);
                  setEditingName(false);
                }
              }}
              autoFocus
              className="h-7 text-sm"
              maxLength={64}
            />
          </div>
        ) : (
          <div className="flex items-center gap-2">
            <button
              type="button"
              onClick={() => setEditingName(true)}
              className="text-sm font-medium truncate hover:underline"
              disabled={disabled}
              title="Click to rename"
            >
              {identity.name}
            </button>
            {identity.is_active && (
              <span className="rounded-full bg-success/20 text-success px-2 py-0.5 text-[10px] font-semibold uppercase">
                Active
              </span>
            )}
            {identity.is_bot && (
              <span
                className="rounded-full bg-muted px-2 py-0.5 text-[10px] font-semibold uppercase flex items-center gap-1"
                title="Bot identity"
              >
                <Bot className="size-3" /> Bot
              </span>
            )}
          </div>
        )}
        <div className="text-xs text-muted-foreground font-mono truncate">
          {shortPub(identity.public_key)}
        </div>
      </div>

      <div className="flex items-center gap-2">
        <label className="flex items-center gap-1.5 text-xs text-muted-foreground cursor-pointer">
          <Checkbox
            checked={identity.advertise_enabled}
            onCheckedChange={(v) => onToggleAdvertise(v === true)}
            disabled={disabled}
          />
          Advertise
        </label>
        {!identity.is_active && (
          <Button
            variant="outline"
            size="sm"
            onClick={onActivate}
            disabled={disabled}
            title="Switch the radio to this identity (writes flash)"
          >
            <Power className="size-3.5 mr-1" />
            Activate
          </Button>
        )}
        <Button
          variant="ghost"
          size="icon"
          onClick={onDelete}
          disabled={disabled}
          title="Delete identity"
        >
          <Trash2 className="size-4" />
        </Button>
      </div>
    </div>
  );
}
