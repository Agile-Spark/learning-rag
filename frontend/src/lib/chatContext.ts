import { useOutletContext } from "react-router";

import type { ChatSessionItem } from "./api";

// ChatLayout（会话列表）通过 Outlet 把这些能力交给 ChatPage
export interface ChatOutletContext {
  // 刚发出第一条消息就把会话放进侧边栏顶部，不必等服务端列表刷新
  touchSession: (sessionId: string, title: string) => void;
  refreshSessions: () => void;
}

export const useChatContext = () => useOutletContext<ChatOutletContext>();

export type { ChatSessionItem };
