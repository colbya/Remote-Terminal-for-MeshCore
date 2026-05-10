import { createContext, useCallback, useContext, useEffect, useState, type ReactNode } from 'react';
import { api } from '../api';
import type { Identity } from '../types';

interface IdentitiesContextValue {
  identities: Identity[];
  active: Identity | null;
  loading: boolean;
  refresh: () => Promise<void>;
  /** Quick name lookup by id, used by message rows for the "Received as <name>" chip. */
  nameForId: (id: number | null | undefined) => string | null;
}

const IdentitiesContext = createContext<IdentitiesContextValue>({
  identities: [],
  active: null,
  loading: false,
  refresh: async () => {},
  nameForId: () => null,
});

export function IdentitiesProvider({ children }: { children: ReactNode }) {
  const [identities, setIdentities] = useState<Identity[]>([]);
  const [loading, setLoading] = useState(true);

  const refresh = useCallback(async () => {
    setLoading(true);
    try {
      const list = await api.listIdentities();
      setIdentities(list);
    } catch {
      // Identities API unavailable (older backend) — leave list empty so consumers degrade
      // gracefully to the legacy single-identity assumption.
      setIdentities([]);
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void refresh();
  }, [refresh]);

  const active = identities.find((i) => i.is_active) ?? null;
  const nameForId = useCallback(
    (id: number | null | undefined) => {
      if (id == null) return null;
      const match = identities.find((i) => i.id === id);
      return match ? match.name : null;
    },
    [identities]
  );

  return (
    <IdentitiesContext.Provider value={{ identities, active, loading, refresh, nameForId }}>
      {children}
    </IdentitiesContext.Provider>
  );
}

export function useIdentities() {
  return useContext(IdentitiesContext);
}
