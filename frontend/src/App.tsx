import { BrowserRouter, Navigate, Route, Routes } from "react-router";

import { TooltipProvider } from "@/components/ui/tooltip";

import AdminLayout from "./layouts/AdminLayout";
import ChatLayout from "./layouts/ChatLayout";
import { AuthProvider, useAuth } from "./lib/auth";
import ChatPage from "./pages/ChatPage";
import { routes } from "./routes";

function AppRoutes() {
  const { user, generation } = useAuth();
  const isAdmin = user?.role === "admin";
  return (
    <BrowserRouter>
      <Routes>
        <Route path="/" element={<Navigate to="/chat" replace />} />
        <Route element={<ChatLayout key={generation} />}>
          <Route path="/chat/:sessionId?" element={<ChatPage />} />
        </Route>
        {isAdmin && (
          <Route element={<AdminLayout key={generation} />}>
            {routes.map((r) => (
              <Route key={r.path} path={r.path} element={r.element} />
            ))}
          </Route>
        )}
        <Route path="*" element={<Navigate to="/chat" replace />} />
      </Routes>
    </BrowserRouter>
  );
}

export default function App() {
  return (
    <AuthProvider>
      <TooltipProvider>
        <AppRoutes />
      </TooltipProvider>
    </AuthProvider>
  );
}
