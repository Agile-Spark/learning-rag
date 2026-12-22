import type { ReactNode } from "react";

import ChatPage from "./pages/ChatPage";
import DashboardPage from "./pages/DashboardPage";
import DocumentsPage from "./pages/DocumentsPage";
import SearchPage from "./pages/SearchPage";

export interface AppRoute {
  path: string;
  label: string;
  element: ReactNode;
}

// 侧边栏菜单与路由共用这一份配置；新增页面只需在这里加一项
export const routes: AppRoute[] = [
  { path: "/", label: "概览", element: <DashboardPage /> },
  { path: "/documents", label: "文档管理", element: <DocumentsPage /> },
  { path: "/search", label: "检索调试", element: <SearchPage /> },
  { path: "/chat", label: "智能问答", element: <ChatPage /> },
];
