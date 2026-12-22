import { useCallback, useEffect, useRef, useState } from "react";

// 加载一次，并在 intervalMs 非空时按间隔轮询。deps 变化时重新加载。返回最新数据、错误与手动刷新。
export function useLoader<T>(
  load: () => Promise<T>,
  deps: unknown[],
  intervalMs: number | null,
) {
  const [data, setData] = useState<T | null>(null);
  const [error, setError] = useState<string | null>(null);
  const loadRef = useRef(load);

  useEffect(() => {
    loadRef.current = load;
  });

  const refresh = useCallback(() => {
    loadRef.current().then(
      (value) => {
        setData(value);
        setError(null);
      },
      (e: unknown) => setError(e instanceof Error ? e.message : String(e)),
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
