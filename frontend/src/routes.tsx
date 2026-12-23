import {
  FileText,
  History,
  LayoutDashboard,
  Search,
  type LucideIcon,
} from "lucide-react";
import type { ReactNode } from "react";

import DashboardPage from "./pages/DashboardPage";
import DocumentsPage from "./pages/DocumentsPage";
import SearchPage from "./pages/SearchPage";
import SessionsPage from "./pages/SessionsPage";

export interface AppRoute {
  path: string;
  label: string;
  icon: LucideIcon;
  element: ReactNode;
}

// 管理后台的侧边栏菜单与路由共用这一份配置；新增页面只需在这里加一项。
// 默认入口是 /chat（App.tsx 里单独配置，有自己的会话历史侧栏，不走这里）。
export const routes: AppRoute[] = [
  { path: "/overview", label: "概览", icon: LayoutDashboard, element: <DashboardPage /> },
  { path: "/sessions", label: "历史会话", icon: History, element: <SessionsPage /> },
  { path: "/documents", label: "文档管理", icon: FileText, element: <DocumentsPage /> },
  { path: "/search", label: "检索调试", icon: Search, element: <SearchPage /> },
];
