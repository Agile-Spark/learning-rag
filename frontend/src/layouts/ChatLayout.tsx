import { SquarePen, Trash2 } from "lucide-react";
import { useCallback, useEffect, useMemo, useState } from "react";
import { Link, Outlet, useMatch, useNavigate } from "react-router";

import {
  AlertDialog,
  AlertDialogAction,
  AlertDialogCancel,
  AlertDialogContent,
  AlertDialogDescription,
  AlertDialogFooter,
  AlertDialogHeader,
  AlertDialogTitle,
} from "@/components/ui/alert-dialog";
import { Button } from "@/components/ui/button";
import {
  Sidebar,
  SidebarContent,
  SidebarFooter,
  SidebarGroup,
  SidebarGroupContent,
  SidebarGroupLabel,
  SidebarHeader,
  SidebarInset,
  SidebarMenu,
  SidebarMenuAction,
  SidebarMenuButton,
  SidebarMenuItem,
  SidebarProvider,
  SidebarTrigger,
  useSidebar,
} from "@/components/ui/sidebar";
import {
  Tooltip,
  TooltipContent,
  TooltipTrigger,
} from "@/components/ui/tooltip";

import BrandLogo from "../components/BrandLogo";
import ThemeToggle from "../components/ThemeToggle";
import { api, ApiError, type ChatSessionItem } from "../lib/api";
import { notifyError } from "../lib/notify";
import { useAuth } from "../lib/auth";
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

// 侧边栏收起（或移动端）时，在内容区左上角保留「展开」和「新对话」入口
function FloatingControls() {
  const { state, isMobile } = useSidebar();
  if (state === "expanded" && !isMobile) return null;
  return (
    <div className="absolute top-2 left-2 z-10 flex items-center gap-1">
      <SidebarTrigger />
      <Tooltip>
        <TooltipTrigger asChild>
          <Button asChild variant="ghost" size="icon-sm">
            <Link to="/chat" aria-label="新对话">
              <SquarePen />
            </Link>
          </Button>
        </TooltipTrigger>
        <TooltipContent>新对话</TooltipContent>
      </Tooltip>
    </div>
  );
}

export default function ChatLayout() {
  const [sessions, setSessions] = useState<ChatSessionItem[]>([]);
  const [loaded, setLoaded] = useState(false);
  const [pendingDelete, setPendingDelete] = useState<ChatSessionItem | null>(
    null,
  );
  const activeId = useMatch("/chat/:sessionId")?.params.sessionId;
  const navigate = useNavigate();
  const { user, signOut } = useAuth();

  const refreshSessions = useCallback(() => {
    api
      .chatSessions()
      .then((res) => {
        setSessions(res.sessions);
      })
      .catch((e) => {
        if (e instanceof ApiError && e.message === "请求已取消。") return;
        notifyError(e);
      })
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
            prompt_tokens: 0,
            completion_tokens: 0,
            total_tokens: 0,
            usage_recorded: false,
            estimated: false,
          };
      return [item, ...prev.filter((s) => s.session_id !== sessionId)];
    });
  }, []);

  const deleteSession = useCallback(
    async (s: ChatSessionItem) => {
      try {
        await api.deleteChatSession(s.session_id);
      } catch (e) {
        if (e instanceof ApiError && e.message === "请求已取消。") return;
        if (e instanceof ApiError && e.status === 404) {
          setSessions((prev) => prev.filter((x) => x.session_id !== s.session_id));
          if (s.session_id === activeId) navigate("/chat");
          return;
        }
        if (e instanceof ApiError && e.status === 409) {
          notifyError("该会话正在生成回答，请稍后再试。");
          return;
        }
        notifyError(e);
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
    <SidebarProvider className="h-svh min-h-0 overflow-hidden">
      <Sidebar>
        <SidebarHeader>
          <div className="flex items-center gap-2 px-1">
            <BrandLogo className="h-7" />
            <SidebarTrigger className="ml-auto" />
          </div>
          <SidebarMenu>
            <SidebarMenuItem>
              <SidebarMenuButton asChild className="font-medium">
                <Link to="/chat">
                  <SquarePen />
                  <span>新对话</span>
                </Link>
              </SidebarMenuButton>
            </SidebarMenuItem>
          </SidebarMenu>
        </SidebarHeader>
        <SidebarContent aria-label="会话历史">
          {loaded && sessions.length === 0 && (
            <p className="px-4 py-2 text-xs text-muted-foreground">
              还没有历史对话
            </p>
          )}
          {grouped.map((group) => (
            <SidebarGroup key={group.label}>
              <SidebarGroupLabel>{group.label}</SidebarGroupLabel>
              <SidebarGroupContent>
                <SidebarMenu>
                  {group.items.map((s) => (
                    <SidebarMenuItem key={s.session_id}>
                      <SidebarMenuButton
                        asChild
                        isActive={s.session_id === activeId}
                      >
                        <Link to={`/chat/${s.session_id}`} title={s.title}>
                          <span>{s.title}</span>
                        </Link>
                      </SidebarMenuButton>
                      <SidebarMenuAction
                        showOnHover
                        aria-label="删除对话"
                        title="删除对话"
                        onClick={() => setPendingDelete(s)}
                      >
                        <Trash2 />
                      </SidebarMenuAction>
                    </SidebarMenuItem>
                  ))}
                </SidebarMenu>
              </SidebarGroupContent>
            </SidebarGroup>
          ))}
        </SidebarContent>
        <SidebarFooter>
          <div className="flex flex-col gap-2">
            <p className="px-2 text-xs text-muted-foreground">
              {user?.username} · {user?.role === "admin" ? "系统管理员" : "员工"}
            </p>
            <div className="flex items-center gap-1">
              <SidebarMenu className="flex-1">
                {user?.role === "admin" && (
                  <SidebarMenuItem>
                    <SidebarMenuButton asChild>
                      <Link to="/overview">
                        <span>管理后台</span>
                      </Link>
                    </SidebarMenuButton>
                  </SidebarMenuItem>
                )}
                <SidebarMenuItem>
                  <SidebarMenuButton onClick={() => void signOut()}>
                    <span>退出</span>
                  </SidebarMenuButton>
                </SidebarMenuItem>
              </SidebarMenu>
              <ThemeToggle />
            </div>
          </div>
        </SidebarFooter>
      </Sidebar>
      <SidebarInset className="h-svh min-w-0 overflow-hidden">
        <FloatingControls />
        <div className="min-h-0 flex-1">
          <Outlet context={context} />
        </div>
      </SidebarInset>

      <AlertDialog
        open={pendingDelete !== null}
        onOpenChange={(open) => {
          if (!open) setPendingDelete(null);
        }}
      >
        <AlertDialogContent>
          <AlertDialogHeader>
            <AlertDialogTitle>删除对话</AlertDialogTitle>
            <AlertDialogDescription>
              删除对话“{pendingDelete?.title}”？删除后无法恢复。
            </AlertDialogDescription>
          </AlertDialogHeader>
          <AlertDialogFooter>
            <AlertDialogCancel>取消</AlertDialogCancel>
            <AlertDialogAction
              variant="destructive"
              onClick={() => {
                if (pendingDelete) void deleteSession(pendingDelete);
              }}
            >
              删除
            </AlertDialogAction>
          </AlertDialogFooter>
        </AlertDialogContent>
      </AlertDialog>
    </SidebarProvider>
  );
}
