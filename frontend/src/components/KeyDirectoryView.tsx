import { useEffect, useRef, useState } from 'react';
import { KeyRound, X } from 'lucide-react';
import { api, isAbortError } from '../api';
import type { KeyDirectoryEntry, KeyDirectoryLookupResponse, KeyDirectoryStats } from '../types';
import { Input } from './ui/input';
import { Button } from './ui/button';
import { ContactAvatar } from './ContactAvatar';
import { Sheet, SheetContent, SheetDescription, SheetHeader, SheetTitle } from './ui/sheet';
import { cn } from '@/lib/utils';

const PAGE_SIZE = 100;
const DEBOUNCE_MS = 300;

type RecencyWindow = 'all' | '24h' | '7d';

const RECENCY_OPTIONS: { value: RecencyWindow; label: string }[] = [
  { value: 'all', label: 'All time' },
  { value: '7d', label: 'Last 7d' },
  { value: '24h', label: 'Last 24h' },
];

const ROLE_LABELS: Record<number, string> = {
  1: 'Client',
  2: 'Repeater',
  3: 'Room',
  4: 'Sensor',
};

const ROLE_OPTIONS: { value: number | ''; label: string }[] = [
  { value: '', label: 'All roles' },
  ...Object.entries(ROLE_LABELS).map(([value, label]) => ({ value: Number(value), label })),
];

function roleLabel(role: number | null): string {
  return role === null ? '—' : (ROLE_LABELS[role] ?? '—');
}

function formatRelative(unixSeconds: number): string {
  const now = Math.floor(Date.now() / 1000);
  const delta = Math.max(0, now - unixSeconds);
  if (delta < 60) return `${delta}s ago`;
  if (delta < 3600) return `${Math.floor(delta / 60)}m ago`;
  if (delta < 86400) return `${Math.floor(delta / 3600)}h ago`;
  return `${Math.floor(delta / 86400)}d ago`;
}

function recencyToSince(window: RecencyWindow): number | undefined {
  if (window === 'all') return undefined;
  const now = Math.floor(Date.now() / 1000);
  return window === '24h' ? now - 86400 : now - 86400 * 7;
}

export function KeyDirectoryView() {
  const [query, setQuery] = useState('');
  const [debouncedQuery, setDebouncedQuery] = useState('');
  const [role, setRole] = useState<number | ''>('');
  const [conflictsOnly, setConflictsOnly] = useState(false);
  const [recency, setRecency] = useState<RecencyWindow>('all');

  const [rows, setRows] = useState<KeyDirectoryEntry[]>([]);
  const [total, setTotal] = useState(0);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [stats, setStats] = useState<KeyDirectoryStats | null>(null);

  const [drillTarget, setDrillTarget] = useState<{ key: string; name: string } | null>(null);
  const [drillData, setDrillData] = useState<KeyDirectoryLookupResponse | null>(null);
  const [drillLoading, setDrillLoading] = useState(false);

  const listAbortRef = useRef<AbortController | null>(null);
  const drillAbortRef = useRef<AbortController | null>(null);

  useEffect(() => {
    const t = setTimeout(() => setDebouncedQuery(query.trim()), DEBOUNCE_MS);
    return () => clearTimeout(t);
  }, [query]);

  useEffect(() => {
    listAbortRef.current?.abort();
    const controller = new AbortController();
    listAbortRef.current = controller;
    setLoading(true);
    setError(null);
    api
      .getKeyDirectoryList(
        {
          q: debouncedQuery || undefined,
          role: role === '' ? undefined : role,
          since: recencyToSince(recency),
          conflicts_only: conflictsOnly,
          limit: PAGE_SIZE,
        },
        controller.signal
      )
      .then((resp) => {
        setRows(resp.rows);
        setTotal(resp.total);
        setLoading(false);
        // Refresh stats after each list response so the header totals stay in sync.
        api
          .getKeyDirectoryStats()
          .then(setStats)
          .catch(() => setStats(null));
      })
      .catch((err) => {
        if (isAbortError(err)) return;
        setError(err instanceof Error ? err.message : String(err));
        setLoading(false);
      });
    return () => controller.abort();
  }, [debouncedQuery, role, conflictsOnly, recency]);

  useEffect(() => {
    if (!drillTarget) {
      setDrillData(null);
      return;
    }
    drillAbortRef.current?.abort();
    const controller = new AbortController();
    drillAbortRef.current = controller;
    setDrillLoading(true);
    // Look up by name so the response carries: results = every key claiming
    // this name (drives the conflict count), and sibling_names = the rebrand
    // history of any matched key (which we filter to just the clicked key).
    api
      .getKeyDirectoryLookup({ name: drillTarget.name }, controller.signal)
      .then((resp) => {
        setDrillData(resp);
        setDrillLoading(false);
      })
      .catch((err) => {
        if (isAbortError(err)) return;
        setDrillLoading(false);
      });
    return () => controller.abort();
  }, [drillTarget]);

  return (
    <div className="flex h-full flex-col">
      <div className="border-b border-border px-4 py-3 space-y-3">
        <div className="flex items-center gap-2">
          <KeyRound className="h-5 w-5 text-primary" />
          <h2 className="text-lg font-semibold tracking-tight">Key Directory</h2>
          {stats && (
            <span className="text-[0.625rem] uppercase tracking-wider text-muted-foreground">
              {stats.total_pairs} pair{stats.total_pairs === 1 ? '' : 's'} · {stats.distinct_keys}{' '}
              key{stats.distinct_keys === 1 ? '' : 's'} · {stats.distinct_names} name
              {stats.distinct_names === 1 ? '' : 's'} · {stats.pairs_last_24h} in 24h
            </span>
          )}
        </div>

        <p className="text-[0.8125rem] text-muted-foreground">
          A local log of every <code>(public_key, name)</code> pair this radio has heard. We make no
          authenticity claims — this is a record of what was observed on RF.
        </p>

        <div className="flex flex-wrap items-center gap-2">
          <Input
            type="search"
            value={query}
            onChange={(e) => setQuery(e.target.value)}
            placeholder="Search by name or key prefix…"
            className="max-w-md"
            aria-label="Search the Key Directory"
          />
          <select
            aria-label="Filter by role"
            value={role}
            onChange={(e) =>
              setRole(e.target.value === '' ? '' : Number.parseInt(e.target.value, 10))
            }
            className={cn(
              'flex h-9 rounded-md border border-input bg-transparent px-3 py-1 text-sm shadow-sm',
              'focus:outline-none focus:ring-1 focus:ring-ring'
            )}
          >
            {ROLE_OPTIONS.map((o) => (
              <option key={String(o.value)} value={o.value}>
                {o.label}
              </option>
            ))}
          </select>
          <div className="inline-flex rounded-md border border-input overflow-hidden text-xs">
            {RECENCY_OPTIONS.map((o) => (
              <button
                key={o.value}
                type="button"
                onClick={() => setRecency(o.value)}
                className={cn(
                  'px-3 py-1.5 transition-colors',
                  recency === o.value ? 'bg-primary text-primary-foreground' : 'hover:bg-muted'
                )}
                aria-pressed={recency === o.value}
              >
                {o.label}
              </button>
            ))}
          </div>
          <label className="flex items-center gap-2 cursor-pointer">
            <input
              type="checkbox"
              checked={conflictsOnly}
              onChange={(e) => setConflictsOnly(e.target.checked)}
              className="h-4 w-4 rounded border-border"
            />
            <span className="text-sm">Conflicts only</span>
          </label>
        </div>
      </div>

      <div className="flex-1 overflow-y-auto">
        {error && (
          <div className="m-4 rounded-md border border-destructive/40 bg-destructive/10 px-3 py-2 text-sm text-destructive">
            {error}
          </div>
        )}

        {!error && rows.length === 0 && !loading && (
          <div className="flex h-full items-center justify-center text-sm text-muted-foreground">
            {debouncedQuery || role !== '' || conflictsOnly || recency !== 'all'
              ? 'No entries match the current filters.'
              : 'No directory entries yet. Enable the Key Directory Collector and wait for adverts.'}
          </div>
        )}

        {rows.length > 0 && (
          <>
            <div className="px-4 pt-3 pb-2 text-[0.625rem] uppercase tracking-wider text-muted-foreground">
              {total > rows.length
                ? `Showing first ${rows.length} of ${total} — refine your search to narrow results`
                : `Showing ${rows.length} of ${total}`}
            </div>
            <table className="w-full text-sm">
              <thead>
                <tr className="text-left text-[0.625rem] uppercase tracking-wider text-muted-foreground">
                  <th className="px-4 py-2 font-medium">Name</th>
                  <th className="px-4 py-2 font-medium">Key prefix</th>
                  <th className="px-4 py-2 font-medium">Role</th>
                  <th className="px-4 py-2 font-medium">First seen</th>
                  <th className="px-4 py-2 font-medium">Last seen</th>
                  <th className="px-4 py-2 font-medium text-right">Heard</th>
                </tr>
              </thead>
              <tbody>
                {rows.map((row) => (
                  <tr
                    key={`${row.public_key}|${row.name}`}
                    onClick={() => setDrillTarget({ key: row.public_key, name: row.name })}
                    className="border-t border-border cursor-pointer hover:bg-muted/50"
                    role="button"
                    tabIndex={0}
                    onKeyDown={(e) => {
                      if (e.key === 'Enter' || e.key === ' ') {
                        e.preventDefault();
                        setDrillTarget({ key: row.public_key, name: row.name });
                      }
                    }}
                    aria-label={`View history for ${row.name}`}
                  >
                    <td className="px-4 py-2">
                      <div className="flex items-center gap-2">
                        <ContactAvatar publicKey={row.public_key} name={row.name} size={24} />
                        <span className="truncate max-w-xs">{row.name}</span>
                      </div>
                    </td>
                    <td className="px-4 py-2 font-mono text-xs text-muted-foreground">
                      {row.public_key.slice(0, 12)}…
                    </td>
                    <td className="px-4 py-2">{roleLabel(row.last_role)}</td>
                    <td
                      className="px-4 py-2 text-muted-foreground"
                      title={new Date(row.first_seen * 1000).toISOString()}
                    >
                      {formatRelative(row.first_seen)}
                    </td>
                    <td className="px-4 py-2" title={new Date(row.last_seen * 1000).toISOString()}>
                      {formatRelative(row.last_seen)}
                    </td>
                    <td className="px-4 py-2 text-right tabular-nums">{row.heard_count}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </>
        )}
      </div>

      <Sheet open={drillTarget !== null} onOpenChange={(open) => !open && setDrillTarget(null)}>
        <SheetContent side="right" className="w-full sm:max-w-md overflow-y-auto">
          <SheetHeader>
            <SheetTitle className="flex items-center gap-2">
              <span>Key history</span>
              <Button
                variant="ghost"
                size="icon"
                aria-label="Close history drawer"
                onClick={() => setDrillTarget(null)}
                className="ml-auto"
              >
                <X className="h-4 w-4" />
              </Button>
            </SheetTitle>
            {drillTarget && (
              <SheetDescription className="font-mono text-xs break-all">
                {drillTarget.key}
              </SheetDescription>
            )}
          </SheetHeader>

          {drillLoading && <p className="mt-4 text-sm text-muted-foreground">Loading…</p>}

          {!drillLoading && drillData && drillTarget && (
            <div className="mt-4 space-y-4">
              <div className="space-y-1">
                <div className="text-[0.625rem] uppercase tracking-wider text-muted-foreground">
                  Names heard for this key
                </div>
                <ul className="space-y-2">
                  {[...drillData.results, ...drillData.sibling_names]
                    .filter((entry) => entry.public_key === drillTarget.key)
                    .map((entry) => (
                      <li
                        key={`${entry.public_key}|${entry.name}`}
                        className="rounded-md border border-border px-3 py-2"
                      >
                        <div className="font-medium">{entry.name}</div>
                        <div className="text-xs text-muted-foreground">
                          {roleLabel(entry.last_role)} · heard {entry.heard_count} time
                          {entry.heard_count === 1 ? '' : 's'} · last{' '}
                          {formatRelative(entry.last_seen)}
                        </div>
                      </li>
                    ))}
                </ul>
              </div>

              {drillData.distinct_keys > 1 && (
                <div className="rounded-md border border-warning/40 bg-warning/10 px-3 py-2 text-xs text-warning">
                  Conflict: this name is also claimed by {drillData.distinct_keys - 1} other key
                  {drillData.distinct_keys - 1 === 1 ? '' : 's'}.
                </div>
              )}
            </div>
          )}
        </SheetContent>
      </Sheet>
    </div>
  );
}
