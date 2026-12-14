"use client";

import { startTransition, useCallback, useEffect, useMemo, useState } from "react";
import Link from "next/link";
import { MessageCircle, Search } from "lucide-react";
import { MessageThread } from "@/components/message-thread";
import { apiFetch } from "@/lib/api";

interface Conversation {
  id: number;
  company_name: string;
  event_id: number;
  event_name: string;
  stand_package: string;
  stand_configuration: string;
  area_m2: number;
  last_message: string | null;
  last_sender_role: "admin" | "exhibitor";
  last_message_at: string | null;
  unread_count: number;
}

const packageLabels: Record<string, string> = {
  SHELL_ONLY: "START",
  SYSTEM: "PRO",
  BESPOKE: "INDIVIDUAL",
};

const recentWindowMs = 7 * 24 * 60 * 60 * 1000;

function initials(company: string) {
  return company
    .split(/\s+/)
    .map((part) => part[0])
    .join("")
    .slice(0, 2)
    .toUpperCase();
}

function messageTime(value: string | null) {
  if (!value) return "";
  const date = new Date(value);
  const today = new Date();
  const sameDay = date.toDateString() === today.toDateString();
  return sameDay
    ? date.toLocaleTimeString("en-GB", { hour: "2-digit", minute: "2-digit" })
    : date.toLocaleDateString("en-GB", { day: "2-digit", month: "short" });
}

export default function AdminMessagesPage() {
  const [conversations, setConversations] = useState<Conversation[]>([]);
  const [selectedId, setSelectedId] = useState<number | null>(null);
  const [search, setSearch] = useState("");
  const [filter, setFilter] = useState<"all" | "unread" | "recent">("all");
  const [recentCutoff, setRecentCutoff] = useState(0);
  const [loading, setLoading] = useState(true);
  const [loadError, setLoadError] = useState(false);

  const loadConversations = useCallback(async (initial = false) => {
    if (initial) setLoading(true);
    try {
      const rows = await apiFetch<Conversation[]>("/portal/conversations");
      setConversations(rows);
      setRecentCutoff(Date.now() - recentWindowMs);
      setLoadError(false);
    } catch {
      setLoadError(true);
    } finally {
      if (initial) setLoading(false);
    }
  }, []);

  useEffect(() => {
    startTransition(() => {
      loadConversations(true);
    });
    const timer = window.setInterval(() => {
      if (document.visibilityState === "visible") loadConversations();
    }, 6000);
    return () => window.clearInterval(timer);
  }, [loadConversations]);

  useEffect(() => {
    startTransition(() => {
      setSelectedId((current) => {
        if (current && conversations.some((item) => item.id === current)) return current;
        return conversations[0]?.id ?? null;
      });
    });
  }, [conversations]);

  const visibleConversations = useMemo(() => {
    const query = search.trim().toLowerCase();
    return conversations.filter((item) => {
      if (filter === "unread" && item.unread_count === 0) return false;
      if (
        filter === "recent" &&
        (!item.last_message_at || new Date(item.last_message_at).getTime() < recentCutoff)
      ) return false;
      if (!query) return true;
      const stand = `${item.stand_package} ${item.stand_configuration} ${item.area_m2}`.toLowerCase();
      return item.company_name.toLowerCase().includes(query) || stand.includes(query);
    });
  }, [conversations, filter, recentCutoff, search]);

  const selected = conversations.find((item) => item.id === selectedId) ?? null;
  const unreadTotal = conversations.reduce((total, item) => total + item.unread_count, 0);

  return (
    <div className="space-y-5 animate-fade-up">
      <div>
        <h1 className="page-title">Messages</h1>
        <p className="page-description">
          {conversations.length} exhibitors · {unreadTotal} unread messages
        </p>
      </div>

      <div className="grid overflow-hidden rounded-2xl border border-border bg-card shadow-sm xl:grid-cols-[320px_minmax(0,1fr)]">
        <section className="flex min-w-0 flex-col border-b border-border bg-card xl:border-b-0 xl:border-r" aria-label="Exhibitor conversations">
          <div className="border-b border-border p-4 space-y-3">
            <div className="relative">
              <Search className="absolute left-3 top-1/2 h-4 w-4 -translate-y-1/2 text-muted-foreground" />
              <input
                value={search}
                onChange={(event) => setSearch(event.target.value)}
                className="h-11 w-full rounded-lg border border-input bg-background pl-9 pr-3 text-base sm:text-sm outline-none focus:ring-2 focus:ring-[hsl(168_55%_42%)]"
                placeholder="Search company or stand…"
                aria-label="Search company or stand"
              />
            </div>
            <div className="flex gap-2" role="group" aria-label="Conversation filters">
              {(["all", "unread", "recent"] as const).map((value) => (
                <button
                  key={value}
                  type="button"
                  onClick={() => setFilter(value)}
                  className={`min-h-9 rounded-full px-3 text-xs font-semibold transition-colors ${
                    filter === value
                      ? "bg-[hsl(209_65%_21%/0.08)] text-[hsl(209_65%_28%)]"
                      : "text-muted-foreground hover:bg-muted"
                  }`}
                >
                  {value === "all" ? "All" : value === "unread" ? "Unread" : "Recent"}
                </button>
              ))}
            </div>
          </div>

          <div className="max-h-[420px] overflow-y-auto xl:max-h-[calc(100vh-300px)] xl:flex-1">
            {loading ? (
              <div className="flex items-center justify-center py-16 text-sm text-muted-foreground">Loading conversations…</div>
            ) : loadError ? (
              <div className="p-5 text-center">
                <p className="text-sm text-muted-foreground">Could not load conversations.</p>
                <button
                  type="button"
                  onClick={() => loadConversations(true)}
                  className="mt-3 min-h-11 rounded-lg px-4 text-sm font-semibold text-[hsl(209_65%_28%)]"
                >
                  Try again
                </button>
              </div>
            ) : visibleConversations.length === 0 ? (
              <div className="flex flex-col items-center justify-center gap-2 px-6 py-16 text-center">
                <MessageCircle className="h-8 w-8 text-muted-foreground" />
                <p className="text-sm font-semibold">No conversations found</p>
                <p className="text-xs text-muted-foreground">
                  {search || filter === "unread" ? "Try changing the search or filter." : "New exhibitor messages will appear here."}
                </p>
              </div>
            ) : (
              visibleConversations.map((item) => {
                const active = item.id === selectedId;
                return (
                  <button
                    key={item.id}
                    type="button"
                    onClick={() => setSelectedId(item.id)}
                    className={`grid w-full grid-cols-[38px_minmax(0,1fr)_auto] gap-2.5 border-b border-border/60 px-4 py-3.5 text-left transition-colors ${
                      active ? "bg-[hsl(168_55%_96%)] shadow-[inset_3px_0_0_hsl(168_55%_42%)]" : "hover:bg-muted/50"
                    }`}
                  >
                    <span className={`flex h-9 w-9 items-center justify-center rounded-xl text-[11px] font-extrabold ${
                      active ? "bg-[hsl(209_65%_21%)] text-[hsl(154_100%_49%)]" : "bg-[hsl(209_65%_21%/0.08)] text-[hsl(209_65%_28%)]"
                    }`}>
                      {initials(item.company_name)}
                    </span>
                    <span className="min-w-0">
                      <span className="block truncate text-xs font-bold text-[hsl(209_65%_25%)]">{item.company_name}</span>
                      <span className="mt-1 block truncate text-[11px] text-muted-foreground">
                        {item.last_message ?? "No messages yet"}
                      </span>
                      <span className="mt-1 block text-[10px] text-muted-foreground">
                        {packageLabels[item.stand_package] ?? item.stand_package} · {item.area_m2} m² · {item.stand_configuration.toLowerCase()}
                      </span>
                    </span>
                    <span className="flex flex-col items-end gap-1.5">
                      <span className="whitespace-nowrap text-[10px] text-muted-foreground">{messageTime(item.last_message_at)}</span>
                      {item.unread_count > 0 && (
                        <span className="inline-flex min-w-5 items-center justify-center rounded-full bg-[hsl(154_100%_49%)] px-1.5 py-0.5 text-[10px] font-extrabold text-[hsl(209_65%_21%)]">
                          {item.unread_count}
                        </span>
                      )}
                    </span>
                  </button>
                );
              })
            )}
          </div>
        </section>

        <section className="min-w-0">
          {selected ? (
            <>
              <div className="flex items-center justify-between gap-4 border-b border-border p-4">
                <div className="min-w-0">
                  <h2 className="truncate text-base font-bold text-[hsl(209_65%_25%)]">{selected.company_name}</h2>
                  <p className="mt-1 truncate text-xs text-muted-foreground">
                    {packageLabels[selected.stand_package] ?? selected.stand_package} · {selected.area_m2} m² · {selected.stand_configuration.toLowerCase()} · {selected.event_name}
                  </p>
                </div>
                <Link
                  href={`/admin/exhibitors/${selected.id}`}
                  className="min-h-11 inline-flex shrink-0 items-center rounded-lg border border-border px-3 text-xs font-semibold text-[hsl(209_65%_28%)] hover:bg-muted"
                >
                  Open exhibitor card
                </Link>
              </div>
              <div className="p-4">
                <MessageThread key={selected.id} exhibitorId={selected.id} currentRole="admin" />
              </div>
            </>
          ) : (
            <div className="flex min-h-[360px] flex-col items-center justify-center gap-3 p-8 text-center">
              <MessageCircle className="h-10 w-10 text-muted-foreground" />
              <h2 className="text-base font-semibold">Select a conversation</h2>
              <p className="max-w-sm text-sm text-muted-foreground">Choose an exhibitor on the left to read messages and reply.</p>
            </div>
          )}
        </section>
      </div>
    </div>
  );
}
