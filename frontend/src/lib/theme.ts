import { useSyncExternalStore } from "react";

export type Theme = "light" | "dark" | "system";

const STORAGE_KEY = "rag_theme";
const media = window.matchMedia("(prefers-color-scheme: dark)");
const listeners = new Set<() => void>();

export const getTheme = (): Theme => {
  const value = localStorage.getItem(STORAGE_KEY);
  return value === "light" || value === "dark" ? value : "system";
};

// shadcn 主题通过 <html class="dark"> 切换；"system" 时跟随系统的深浅色偏好
function apply() {
  const theme = getTheme();
  const dark = theme === "dark" || (theme === "system" && media.matches);
  document.documentElement.classList.toggle("dark", dark);
}

function emit() {
  apply();
  listeners.forEach((l) => l());
}

export function setTheme(theme: Theme) {
  if (theme === "system") localStorage.removeItem(STORAGE_KEY);
  else localStorage.setItem(STORAGE_KEY, theme);
  emit();
}

// 在渲染前调用一次，避免首屏闪烁，并监听系统偏好变化
export function initTheme() {
  apply();
  media.addEventListener("change", emit);
}

const subscribe = (listener: () => void) => {
  listeners.add(listener);
  return () => listeners.delete(listener);
};

export const useTheme = () => useSyncExternalStore(subscribe, getTheme);
