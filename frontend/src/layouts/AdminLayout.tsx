import { LogOut, MessageSquare, type LucideIcon } from "lucide-react";
import { Link, Outlet, useLocation } from "react-router";

import {
  Sidebar,
  SidebarContent,
  SidebarFooter,
  SidebarGroup,
  SidebarGroupContent,
  SidebarHeader,
  SidebarInset,
  SidebarMenu,
  SidebarMenuButton,
  SidebarMenuItem,
  SidebarProvider,
  SidebarTrigger,
} from "@/components/ui/sidebar";

import BrandLogo from "../components/BrandLogo";
import ThemeToggle from "../components/ThemeToggle";
import { useAuth } from "../lib/auth";
import { routes } from "../routes";

const NAV_ITEMS: { path: string; label: string; icon: LucideIcon }[] = [
  { path: "/chat", label: "智能问答", icon: MessageSquare },
  ...routes,
];

export default function AdminLayout() {
  const { pathname } = useLocation();
  const current = NAV_ITEMS.find((r) => pathname.startsWith(r.path));
  const { user, signOut } = useAuth();

  return (
    <SidebarProvider className="h-svh min-h-0 overflow-hidden">
      <Sidebar>
        <SidebarHeader>
          <div className="flex items-center gap-2 px-2 py-1">
            <BrandLogo className="h-8" />
            <span className="text-lg font-semibold">RAG 管理后台</span>
          </div>
        </SidebarHeader>
        <SidebarContent>
          <SidebarGroup>
            <SidebarGroupContent>
              <SidebarMenu>
                {NAV_ITEMS.map((r) => (
                  <SidebarMenuItem key={r.path}>
                    <SidebarMenuButton
                      asChild
                      isActive={pathname.startsWith(r.path)}
                    >
                      <Link to={r.path}>
                        <r.icon />
                        <span>{r.label}</span>
                      </Link>
                    </SidebarMenuButton>
                  </SidebarMenuItem>
                ))}
              </SidebarMenu>
            </SidebarGroupContent>
          </SidebarGroup>
        </SidebarContent>
        <SidebarFooter>
          <SidebarMenu>
            <SidebarMenuItem>
              <div className="px-2 pb-1 text-xs text-muted-foreground">
                {user?.username} · 系统管理员
              </div>
              <SidebarMenuButton onClick={() => void signOut()}>
                <LogOut />
                <span>退出</span>
              </SidebarMenuButton>
            </SidebarMenuItem>
          </SidebarMenu>
        </SidebarFooter>
      </Sidebar>
      <SidebarInset className="h-svh min-w-0 overflow-hidden">
        <header className="flex h-12 shrink-0 items-center gap-2 border-b px-4">
          <SidebarTrigger />
          <span className="text-sm font-medium">{current?.label}</span>
          <ThemeToggle className="ml-auto" />
        </header>
        <div className="min-h-0 flex-1 overflow-y-auto p-6">
          <Outlet />
        </div>
      </SidebarInset>
    </SidebarProvider>
  );
}
