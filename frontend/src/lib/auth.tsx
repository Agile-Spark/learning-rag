import { Button, Card, Input } from "@heroui/react";
import { useEffect, useState, type ReactNode } from "react";

import { AUTH_EVENT, getToken, setToken } from "./api";

// 共享 admin token 登录门：没有 token 或被后端 401 时回到输入页。登录体系后置。
export default function TokenGate({ children }: { children: ReactNode }) {
  const [token, setLocal] = useState(getToken());
  const [draft, setDraft] = useState("");

  useEffect(() => {
    const onAuth = () => setLocal("");
    window.addEventListener(AUTH_EVENT, onAuth);
    return () => window.removeEventListener(AUTH_EVENT, onAuth);
  }, []);

  if (token) return <>{children}</>;

  const submit = () => {
    const value = draft.trim();
    if (!value) return;
    setToken(value);
    setLocal(value);
  };

  return (
    <div className="flex min-h-screen items-center justify-center p-6">
      <Card className="w-full max-w-sm">
        <Card.Header>
          <Card.Title>管理后台</Card.Title>
          <Card.Description>
            请输入 admin token（后端 RAG_ADMIN_TOKEN）。
          </Card.Description>
        </Card.Header>
        <Card.Content className="flex flex-col gap-3">
          <Input
            type="password"
            aria-label="admin token"
            placeholder="admin token"
            value={draft}
            onChange={(e) => setDraft(e.target.value)}
            onKeyDown={(e) => e.key === "Enter" && submit()}
          />
          <Button onPress={submit}>进入</Button>
        </Card.Content>
      </Card>
    </div>
  );
}
