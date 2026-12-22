import { Button, Card } from "@heroui/react";
import { useEffect, useState } from "react";

type BackendState = "loading" | "ok" | "error";

export default function App() {
  const [state, setState] = useState<BackendState>("loading");
  const [attempt, setAttempt] = useState(0);

  useEffect(() => {
    let cancelled = false;
    fetch("/api/health")
      .then(async (resp) => {
        const body = (await resp.json()) as { status?: string };
        return resp.ok && body.status === "ok";
      })
      .catch(() => false)
      .then((ok) => {
        if (!cancelled) setState(ok ? "ok" : "error");
      });
    return () => {
      cancelled = true;
    };
  }, [attempt]);

  const recheck = () => {
    setState("loading");
    setAttempt((n) => n + 1);
  };

  return (
    <main className="mx-auto flex min-h-screen max-w-xl items-center justify-center p-6">
      <Card className="w-full">
        <Card.Header>
          <Card.Title>learning-rag</Card.Title>
          <Card.Description>RAG 学习工作区前端（React + TypeScript + Tailwind + HeroUI）</Card.Description>
        </Card.Header>
        <Card.Content>
          <p className="text-sm">
            后端状态：
            {state === "loading" && "检查中…"}
            {state === "ok" && "正常（/health 返回 ok）"}
            {state === "error" && "不可用（请先在 backend/ 启动 FastAPI）"}
          </p>
        </Card.Content>
        <Card.Footer>
          <Button onPress={recheck}>重新检查</Button>
        </Card.Footer>
      </Card>
    </main>
  );
}
