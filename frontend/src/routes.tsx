import {
  FileText,
  History,
  LayoutDashboard,
  Search,
  Users,
  type LucideIcon,
} from "lucide-react";
import type { ReactNode } from "react";

import DashboardPage from "./pages/DashboardPage";
import DocumentsPage from "./pages/DocumentsPage";
import SearchPage from "./pages/SearchPage";
import SessionsPage from "./pages/SessionsPage";
import UsersPage from "./pages/UsersPage";

export interface AppRoute {
  path: string;
  label: string;
  icon: LucideIcon;
  element: ReactNode;
}

export const routes: AppRoute[] = [
  { path: "/overview", label: "概览", icon: LayoutDashboard, element: <DashboardPage /> },
  { path: "/sessions", label: "我的会话", icon: History, element: <SessionsPage /> },
  { path: "/documents", label: "文档管理", icon: FileText, element: <DocumentsPage /> },
  { path: "/search", label: "检索调试", icon: Search, element: <SearchPage /> },
  { path: "/users", label: "账号管理", icon: Users, element: <UsersPage /> },
];
