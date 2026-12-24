import { useCallback, useEffect, useRef, useState } from "react";

import { getGeneration } from "./api";
import { notifyError } from "./notify";

// 加载一次，并在 intervalMs 非空时按间隔轮询。deps 变化时重新加载。返回最新数据、错误与手动刷新。
export function useLoader<T>(
  load: () => Promise<T>,
  deps: unknown[],
  intervalMs: number | null,
) {
  const [data, setData] = useState<T | null>(null);
  const [error, setError] = useState<string | null>(null);
  const loadRef = useRef(load);
  const lastErrorRef = useRef<string | null>(null);

  useEffect(() => {
    loadRef.current = load;
  });

  const refresh = useCallback(() => {
    const started = getGeneration();
    loadRef.current().then(
      (value) => {
        if (started !== getGeneration()) return;
        setData(value);
        setError(null);
        lastErrorRef.current = null;
      },
      (e: unknown) => {
        if (started !== getGeneration()) return;
        if (e instanceof Error && e.message === "请求已取消。") return;
        const message = e instanceof Error ? e.message : String(e);
        setError(message);
        if (lastErrorRef.current !== message) {
          lastErrorRef.current = message;
          notifyError(message);
        }
      },
    );
  }, []);

  useEffect(() => {
    refresh();
    if (intervalMs === null) return;
    const timer = setInterval(refresh, intervalMs);
    return () => clearInterval(timer);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [...deps, intervalMs, refresh]);

  return { data, error, refresh };
}
