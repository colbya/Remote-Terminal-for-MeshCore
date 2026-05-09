import { act, fireEvent, render, screen } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import type {
  KeyDirectoryEntry,
  KeyDirectoryListResponse,
  KeyDirectoryLookupResponse,
  KeyDirectoryStats,
} from '../types';

const mockGetList = vi.fn<(...args: unknown[]) => Promise<KeyDirectoryListResponse>>();
const mockGetLookup = vi.fn<(...args: unknown[]) => Promise<KeyDirectoryLookupResponse>>();
const mockGetStats = vi.fn<(...args: unknown[]) => Promise<KeyDirectoryStats>>();

vi.mock('../api', () => ({
  api: {
    getKeyDirectoryList: (...args: unknown[]) => mockGetList(...args),
    getKeyDirectoryLookup: (...args: unknown[]) => mockGetLookup(...args),
    getKeyDirectoryStats: (...args: unknown[]) => mockGetStats(...args),
  },
  isAbortError: (err: unknown) => err instanceof DOMException && err.name === 'AbortError',
}));

import { KeyDirectoryView } from '../components/KeyDirectoryView';

function entry(overrides: Partial<KeyDirectoryEntry> = {}): KeyDirectoryEntry {
  return {
    public_key: 'aa'.repeat(32),
    name: 'Alice',
    first_seen: 1700000000,
    last_seen: 1700000100,
    heard_count: 3,
    last_path: null,
    last_path_len: null,
    last_role: 1,
    last_lat: null,
    last_lon: null,
    ...overrides,
  };
}

const emptyStats: KeyDirectoryStats = {
  total_pairs: 0,
  distinct_keys: 0,
  distinct_names: 0,
  total_observations: 0,
  pairs_last_1h: 0,
  pairs_last_24h: 0,
};

async function flush() {
  await act(async () => {
    await new Promise((r) => setTimeout(r, 0));
  });
}

describe('KeyDirectoryView', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    mockGetStats.mockResolvedValue(emptyStats);
  });

  afterEach(() => {
    vi.useRealTimers();
  });

  it('renders the empty state when no rows match', async () => {
    mockGetList.mockResolvedValue({ rows: [], total: 0, limit: 100, offset: 0 });
    render(<KeyDirectoryView />);
    await flush();
    expect(
      screen.getByText(/Enable the Key Directory Collector and wait for adverts\./)
    ).toBeInTheDocument();
  });

  it('renders rows returned from the API and shows total', async () => {
    mockGetList.mockResolvedValue({
      rows: [entry({ name: 'Alice' }), entry({ name: 'Bob', public_key: 'bb'.repeat(32) })],
      total: 2,
      limit: 100,
      offset: 0,
    });
    render(<KeyDirectoryView />);
    await flush();
    expect(screen.getByText('Alice')).toBeInTheDocument();
    expect(screen.getByText('Bob')).toBeInTheDocument();
    expect(screen.getByText(/Showing 2 of 2/)).toBeInTheDocument();
  });

  it('debounces the search input before refetching', async () => {
    mockGetList.mockResolvedValue({ rows: [], total: 0, limit: 100, offset: 0 });
    render(<KeyDirectoryView />);
    await flush();
    expect(mockGetList).toHaveBeenCalledTimes(1);

    vi.useFakeTimers();
    const input = screen.getByLabelText('Search the Key Directory');
    fireEvent.change(input, { target: { value: 'al' } });
    fireEvent.change(input, { target: { value: 'ali' } });
    fireEvent.change(input, { target: { value: 'alic' } });
    // Not yet debounced.
    expect(mockGetList).toHaveBeenCalledTimes(1);
    await act(async () => {
      vi.advanceTimersByTime(350);
    });
    vi.useRealTimers();
    await flush();
    // One fresh fetch after the debounce window.
    expect(mockGetList).toHaveBeenCalledTimes(2);
    const lastCall = mockGetList.mock.calls[mockGetList.mock.calls.length - 1]?.[0] as {
      q?: string;
    };
    expect(lastCall?.q).toBe('alic');
  });

  it('passes conflicts_only to the API when toggled', async () => {
    mockGetList.mockResolvedValue({ rows: [], total: 0, limit: 100, offset: 0 });
    render(<KeyDirectoryView />);
    await flush();

    fireEvent.click(screen.getByLabelText(/Conflicts only/i));
    await flush();
    const lastCall = mockGetList.mock.calls[mockGetList.mock.calls.length - 1]?.[0] as {
      conflicts_only?: boolean;
    };
    expect(lastCall?.conflicts_only).toBe(true);
  });

  it('opens the history drawer when a row is clicked', async () => {
    mockGetList.mockResolvedValue({
      rows: [entry({ name: 'Alice' })],
      total: 1,
      limit: 100,
      offset: 0,
    });
    // Simulate the by-name lookup: results carries every key claiming "Alice",
    // sibling_names carries the rebrand history (other names heard for those keys).
    mockGetLookup.mockResolvedValue({
      query: 'Alice',
      results: [entry({ name: 'Alice' })],
      sibling_names: [entry({ name: 'Alice_v2' })],
      distinct_keys: 1,
    });
    render(<KeyDirectoryView />);
    await flush();

    fireEvent.click(screen.getByText('Alice'));
    await flush();

    expect(screen.getByText('Names heard for this key')).toBeInTheDocument();
    expect(screen.getAllByText('Alice').length).toBeGreaterThan(1); // table + drawer
    expect(screen.getByText('Alice_v2')).toBeInTheDocument();
    // The drawer must look up by name, not key_prefix.
    expect(mockGetLookup).toHaveBeenCalledWith(
      expect.objectContaining({ name: 'Alice' }),
      expect.anything()
    );
  });

  it('shows a conflict warning in the drawer when distinct_keys > 1', async () => {
    mockGetList.mockResolvedValue({
      rows: [entry({ name: 'Alice' })],
      total: 1,
      limit: 100,
      offset: 0,
    });
    // Two distinct keys both claiming "Alice" — the impersonation conflict signal.
    mockGetLookup.mockResolvedValue({
      query: 'Alice',
      results: [
        entry({ name: 'Alice' }),
        entry({ name: 'Alice', public_key: 'cc'.repeat(32) }),
      ],
      sibling_names: [],
      distinct_keys: 2,
    });
    render(<KeyDirectoryView />);
    await flush();

    fireEvent.click(screen.getByText('Alice'));
    await flush();

    expect(screen.getByText(/this name is also claimed/)).toBeInTheDocument();
  });
});
