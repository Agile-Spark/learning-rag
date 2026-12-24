import { toast } from "sonner";

const CANCELLED = "请求已取消。";

export function errorMessage(error: unknown, fallback = "操作失败。"): string {
  if (error instanceof Error && error.message) return error.message;
  if (typeof error === "string" && error) return error;
  return fallback;
}

export function notifyError(error: unknown, fallback?: string): void {
  const message = errorMessage(error, fallback);
  if (message === CANCELLED) return;
  toast.error(message);
}

export function notifySuccess(message: string): void {
  toast.success(message);
}
