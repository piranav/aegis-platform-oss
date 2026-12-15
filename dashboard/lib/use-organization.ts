"use client";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useCallback, useMemo, useState } from "react";
import { governanceApi, type Unit } from "@/lib/governance-api";

/** The organization's teams, and each team's full path ("Engineering / Payments"). */
export function useUnits(action?: string, enabled = true) {
  const query = useQuery({ queryKey: ["governance", "units", action ?? "unit.read"], queryFn: () => governanceApi.units(action), enabled });
  const units = useMemo(() => query.data ?? [], [query.data]);
  const label = useCallback((id: string) => {
    const chain: string[] = []; const visited = new Set<string>(); let current: Unit | undefined = units.find(u => u.id === id);
    while (current && !visited.has(current.id)) { visited.add(current.id); chain.unshift(current.name); current = units.find(u => u.id === current?.parent_id); }
    return chain.join(" / ");
  }, [units]);
  return { units, label, error: query.error, isLoading: query.isLoading };
}

/** Runs a change, then refreshes everything it may have touched, keeping one status line. */
export function useSave() {
  const cache = useQueryClient();
  const [message, setMessage] = useState(""); const [error, setError] = useState(""); const [busy, setBusy] = useState(false);
  const save = useCallback(async (work: () => Promise<unknown>, success: string) => {
    setBusy(true); setError(""); setMessage("");
    try { await work(); setMessage(success); await cache.invalidateQueries(); }
    catch (e) { setError(e instanceof Error ? e.message : "Unable to save changes"); }
    finally { setBusy(false); }
  }, [cache]);
  return { save, busy, message, error, clear: () => { setMessage(""); setError(""); } };
}
