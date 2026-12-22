import { useCallback, useEffect, useMemo, useState } from "react";
import { Link, Outlet, useMatch, useNavigate } from "react-router";

import { api, type ChatSessionItem } from "../lib/api";
import type { ChatOutletContext } from "../lib/chatContext";

const GROUPS = ["今天", "昨天", "过去 7 天", "过去 30 天", "更早"] as const;

function groupOf(iso: string): (typeof GROUPS)[number] {
  const startOfToday = new Date();
  startOfToday.setHours(0, 0, 0, 0);
  const days = Math.floor(
    (startOfToday.getTime() - new Date(iso).getTime()) / 86_400_000,
  );
  if (days < 0) return "今天";
  if (days < 1) return "昨天";
  if (days < 7) return "过去 7 天";
  if (days < 30) return "过去 30 天";
  return "更早";
}

function PanelIcon() {
  return (
    <svg
      viewBox="0 0 24 24"
      width="20"
      height="20"
      fill="none"
      stroke="currentColor"
      strokeWidth="1.8"
      strokeLinecap="round"
      strokeLinejoin="round"
      aria-hidden
    >
      <rect x="3" y="4" width="18" height="16" rx="3" />
      <path d="M9 4v16" />
    </svg>
  );
}

function ComposeIcon() {
  return (
    <svg
      viewBox="0 0 24 24"
      width="18"
      height="18"
      fill="none"
      stroke="currentColor"
      strokeWidth="1.8"
      strokeLinecap="round"
      strokeLinejoin="round"
      aria-hidden
    >
      <path d="M12 20h9" />
      <path d="M16.5 3.5a2.1 2.1 0 0 1 3 3L7 19l-4 1 1-4Z" />
    </svg>
  );
}

function TrashIcon() {
  return (
    <svg
      viewBox="0 0 24 24"
      width="16"
      height="16"
      fill="none"
      stroke="currentColor"
      strokeWidth="1.8"
      strokeLinecap="round"
      strokeLinejoin="round"
      aria-hidden
    >
      <path d="M3 6h18" />
      <path d="M8 6V4h8v2" />
      <path d="M19 6l-1 14H6L5 6" />
      <path d="M10 11v6M14 11v6" />
    </svg>
  );
}

const ICON_BUTTON =
  "flex h-9 w-9 items-center justify-center rounded-lg opacity-70 transition hover:bg-black/10 hover:opacity-100 dark:hover:bg-white/15";

export default function ChatLayout() {
  const [open, setOpen] = useState(true);
  const [sessions, setSessions] = useState<ChatSessionItem[]>([]);
  const [loaded, setLoaded] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const activeId = useMatch("/chat/:sessionId")?.params.sessionId;
  const navigate = useNavigate();

  const refreshSessions = useCallback(() => {
    api
      .chatSessions()
      .then((res) => {
        setSessions(res.sessions);
        setError(null);
      })
      .catch((e) => setError(e instanceof Error ? e.message : String(e)))
      .finally(() => setLoaded(true));
  }, []);

  useEffect(() => {
    refreshSessions();
  }, [refreshSessions]);

  const touchSession = useCallback((sessionId: string, title: string) => {
    const now = new Date().toISOString();
    setSessions((prev) => {
      const existing = prev.find((s) => s.session_id === sessionId);
      const item: ChatSessionItem = existing
        ? { ...existing, updated_at: now }
        : {
            session_id: sessionId,
            title,
            created_at: now,
            updated_at: now,
            turns: 1,
          };
      return [item, ...prev.filter((s) => s.session_id !== sessionId)];
    });
  }, []);

  const deleteSession = useCallback(
    async (s: ChatSessionItem) => {
      if (!window.confirm(`删除对话“${s.title}”？删除后无法恢复。`)) return;
      try {
        await api.deleteChatSession(s.session_id);
      } catch (e) {
        setError(e instanceof Error ? e.message : String(e));
        return;
      }
      setSessions((prev) => prev.filter((x) => x.session_id !== s.session_id));
      if (s.session_id === activeId) navigate("/chat");
    },
    [activeId, navigate],
  );

  const grouped = useMemo(() => {
    const map = new Map<string, ChatSessionItem[]>();
    for (const s of sessions) {
      const g = groupOf(s.updated_at);
      map.set(g, [...(map.get(g) ?? []), s]);
    }
    return GROUPS.filter((g) => map.has(g)).map((g) => ({
      label: g,
      items: map.get(g)!,
    }));
  }, [sessions]);

  const context: ChatOutletContext = { touchSession, refreshSessions };

  return (
    <div className="flex h-screen overflow-hidden">
      {open && (
        <aside className="flex w-64 shrink-0 flex-col bg-black/[0.04] dark:bg-white/[0.06]">
          <div className="flex items-center p-2">
            <button
              type="button"
              aria-label="收起侧边栏"
              title="收起侧边栏"
              className={ICON_BUTTON}
              onClick={() => setOpen(false)}
            >
              <PanelIcon />
            </button>
          </div>
          <div className="px-2 pb-2">
            <Link
              to="/chat"
              className="flex items-center gap-2 rounded-lg px-3 py-2 text-sm font-medium transition hover:bg-black/10 dark:hover:bg-white/15"
            >
              <ComposeIcon />
              新对话
            </Link>
          </div>
          <nav
            aria-label="会话历史"
            className="min-h-0 flex-1 overflow-y-auto px-2 pb-2"
          >
            {error && <p className="px-3 py-2 text-xs text-red-600">{error}</p>}
            {loaded && !error && sessions.length === 0 && (
              <p className="px-3 py-2 text-xs opacity-50">还没有历史对话</p>
            )}
            {grouped.map((group) => (
              <div key={group.label} className="mb-3">
                <div className="px-3 py-1.5 text-xs font-medium opacity-50">
                  {group.label}
                </div>
                {group.items.map((s) => (
                  <div
                    key={s.session_id}
                    className={`group relative rounded-lg transition ${
                      s.session_id === activeId
                        ? "bg-black/10 dark:bg-white/15"
                        : "hover:bg-black/5 dark:hover:bg-white/10"
                    }`}
                  >
                    <Link
                      to={`/chat/${s.session_id}`}
                      title={s.title}
                      className="block truncate px-3 py-2 pr-9 text-sm"
                    >
                      {s.title}
                    </Link>
                    <button
                      type="button"
                      aria-label="删除对话"
                      title="删除对话"
                      className="absolute top-1/2 right-1 flex h-7 w-7 -translate-y-1/2 items-center justify-center rounded-md opacity-0 transition group-hover:opacity-70 hover:!opacity-100 hover:text-red-600 focus-visible:opacity-100"
                      onClick={() => void deleteSession(s)}
                    >
                      <TrashIcon />
                    </button>
                  </div>
                ))}
              </div>
            ))}
          </nav>
          <div className="border-t border-black/10 p-2 dark:border-white/10">
            <Link
              to="/overview"
              className="block rounded-lg px-3 py-2 text-sm opacity-70 transition hover:bg-black/5 hover:opacity-100 dark:hover:bg-white/10"
            >
              管理后台
            </Link>
          </div>
        </aside>
      )}
      <main className="relative min-w-0 flex-1">
        {!open && (
          <div className="absolute top-2 left-2 z-10 flex items-center gap-1">
            <button
              type="button"
              aria-label="展开侧边栏"
              title="展开侧边栏"
              className={ICON_BUTTON}
              onClick={() => setOpen(true)}
            >
              <PanelIcon />
            </button>
            <Link
              to="/chat"
              aria-label="新对话"
              title="新对话"
              className={ICON_BUTTON}
            >
              <ComposeIcon />
            </Link>
          </div>
        )}
        <Outlet context={context} />
      </main>
    </div>
  );
}
