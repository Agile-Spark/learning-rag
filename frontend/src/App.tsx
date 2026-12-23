import { BrowserRouter, Navigate, Route, Routes } from "react-router";

import { TooltipProvider } from "@/components/ui/tooltip";

import AdminLayout from "./layouts/AdminLayout";
import ChatLayout from "./layouts/ChatLayout";
import TokenGate from "./lib/auth";
import ChatPage from "./pages/ChatPage";
import { routes } from "./routes";

export default function App() {
  return (
    <TokenGate>
      <TooltipProvider>
        <BrowserRouter>
          <Routes>
            <Route path="/" element={<Navigate to="/chat" replace />} />
            {/* 可选参数：/chat 与 /chat/:sessionId 共用同一个 ChatPage 实例，切换会话不会中断进行中的流 */}
            <Route element={<ChatLayout />}>
              <Route path="/chat/:sessionId?" element={<ChatPage />} />
            </Route>
            <Route element={<AdminLayout />}>
              {routes.map((r) => (
                <Route key={r.path} path={r.path} element={r.element} />
              ))}
            </Route>
          </Routes>
        </BrowserRouter>
      </TooltipProvider>
    </TokenGate>
  );
}
