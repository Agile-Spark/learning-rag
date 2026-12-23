import { useEffect, useState, type FormEvent, type ReactNode } from "react";

import { Button } from "@/components/ui/button";
import {
  Card,
  CardContent,
  CardDescription,
  CardHeader,
  CardTitle,
} from "@/components/ui/card";
import { Field, FieldGroup, FieldLabel } from "@/components/ui/field";
import { Input } from "@/components/ui/input";

import BrandLogo from "../components/BrandLogo";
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

  const submit = (e: FormEvent) => {
    e.preventDefault();
    const value = draft.trim();
    if (!value) return;
    setToken(value);
    setLocal(value);
  };

  return (
    <div className="flex min-h-screen items-center justify-center p-6">
      <Card className="w-full max-w-sm">
        <CardHeader>
          <BrandLogo className="mb-2 h-12" />
          <CardTitle>管理后台</CardTitle>
          <CardDescription>
            请输入 admin token（后端 RAG_ADMIN_TOKEN）。
          </CardDescription>
        </CardHeader>
        <CardContent>
          <form onSubmit={submit}>
            <FieldGroup>
              <Field>
                <FieldLabel htmlFor="admin-token" className="sr-only">
                  admin token
                </FieldLabel>
                <Input
                  id="admin-token"
                  type="password"
                  placeholder="admin token"
                  value={draft}
                  onChange={(e) => setDraft(e.target.value)}
                />
              </Field>
              <Button type="submit">进入</Button>
            </FieldGroup>
          </form>
        </CardContent>
      </Card>
    </div>
  );
}
