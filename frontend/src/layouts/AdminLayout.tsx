import { NavLink, Outlet } from "react-router";

import { clearToken, AUTH_EVENT } from "../lib/api";
import { routes } from "../routes";

export default function AdminLayout() {
  return (
    <div className="flex h-screen overflow-hidden">
      <aside className="w-56 shrink-0 overflow-y-auto border-r border-black/10 p-4 dark:border-white/10">
        <div className="mb-6 px-2 text-lg font-semibold">RAG 管理后台</div>
        <nav className="flex flex-col gap-1">
          {[{ path: "/chat", label: "智能问答" }, ...routes].map((r) => (
            <NavLink
              key={r.path}
              to={r.path}
              className={({ isActive }) =>
                `rounded-lg px-3 py-2 text-sm transition-colors ${
                  isActive
                    ? "bg-black/10 font-medium dark:bg-white/15"
                    : "hover:bg-black/5 dark:hover:bg-white/10"
                }`
              }
            >
              {r.label}
            </NavLink>
          ))}
        </nav>
        <button
          type="button"
          className="mt-6 px-3 text-xs opacity-60 hover:opacity-100"
          onClick={() => {
            clearToken();
            window.dispatchEvent(new Event(AUTH_EVENT));
          }}
        >
          退出（清除 token）
        </button>
      </aside>
      <main className="min-w-0 flex-1 overflow-y-auto p-6">
        <Outlet />
      </main>
    </div>
  );
}
