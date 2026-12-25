import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useRef,
  useState,
  type FormEvent,
  type ReactNode,
} from "react";

import { Button } from "@/components/ui/button";
import { Toaster } from "@/components/ui/sonner";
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
import {
  ApiError,
  AUTH_EVENT,
  FORBIDDEN_EVENT,
  abortInflight,
  bumpGeneration,
  clearCsrfToken,
  clearLegacyToken,
  fetchMe,
  getCsrfToken,
  getGeneration,
  login,
  logout,
  setCsrfToken,
  type AuthUser,
} from "./api";
import { notifyError } from "./notify";

type Status = "loading" | "anonymous" | "authenticated" | "unavailable" | "logout-failed";

interface AuthContextValue {
  user: AuthUser | null;
  status: Status;
  generation: number;
  refresh: () => Promise<void>;
  signIn: (username: string, password: string) => Promise<void>;
  signOut: () => Promise<void>;
}

const AuthContext = createContext<AuthContextValue | null>(null);
const CHANNEL = "nexa-auth";
const LOGOUT_PENDING_KEY = "nexa_logout_pending";
const LOGOUT_PENDING_EVENT = "logout-pending";
const LOGOUT_DONE_EVENT = "logout";

const readLogoutPending = () => localStorage.getItem(LOGOUT_PENDING_KEY) === "1";
const writeLogoutPending = () => localStorage.setItem(LOGOUT_PENDING_KEY, "1");
const clearLogoutPending = () => localStorage.removeItem(LOGOUT_PENDING_KEY);

export function useAuth() {
  const value = useContext(AuthContext);
  if (!value) throw new Error("AuthProvider 缺失");
  return value;
}

function LoginForm({
  onSubmit,
}: {
  onSubmit: (username: string, password: string) => Promise<void>;
}) {
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const [busy, setBusy] = useState(false);

  const submit = async (e: FormEvent) => {
    e.preventDefault();
    if (!username.trim() || !password) {
      notifyError("请填写登录名和密码。");
      return;
    }
    setBusy(true);
    try {
      await onSubmit(username.trim(), password);
      setPassword("");
    } catch {
      /* 登录失败已由认证层提示 */
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="flex min-h-screen items-center justify-center p-6">
      <Card className="w-full max-w-sm">
        <CardHeader>
          <BrandLogo className="mb-2 h-12" />
          <CardTitle>登录</CardTitle>
          <CardDescription>使用管理员分配的账号和密码登录。</CardDescription>
        </CardHeader>
        <CardContent>
          <form onSubmit={(e) => void submit(e)}>
            <FieldGroup>
              <Field>
                <FieldLabel htmlFor="username">登录名</FieldLabel>
                <Input
                  id="username"
                  autoComplete="username"
                  value={username}
                  onChange={(e) => setUsername(e.target.value)}
                />
              </Field>
              <Field>
                <FieldLabel htmlFor="password">密码</FieldLabel>
                <Input
                  id="password"
                  type="password"
                  autoComplete="current-password"
                  value={password}
                  onChange={(e) => setPassword(e.target.value)}
                />
              </Field>
              <Button type="submit" disabled={busy}>
                进入
              </Button>
            </FieldGroup>
          </form>
        </CardContent>
      </Card>
    </div>
  );
}

export function AuthProvider({ children }: { children: ReactNode }) {
  const [user, setUser] = useState<AuthUser | null>(null);
  const [status, setStatus] = useState<Status>("loading");
  const [error, setError] = useState<string | null>(null);
  const [generation, setGeneration] = useState(0);
  const logoutLock = useRef(readLogoutPending());
  const loginLock = useRef(false);
  const authBusy = useRef(false);
  const refreshSeq = useRef(0);
  const statusRef = useRef<Status>(status);
  const userRef = useRef<AuthUser | null>(user);
  const channelRef = useRef<BroadcastChannel | null>(null);

  useEffect(() => {
    statusRef.current = status;
  }, [status]);

  const updateUser = useCallback((me: AuthUser | null) => {
    userRef.current = me;
    setUser(me);
  }, []);

  const resetUi = useCallback(() => {
    const next = bumpGeneration();
    setGeneration(next);
    updateUser(null);
  }, [updateUser]);

  const hideUi = useCallback(() => {
    const next = abortInflight();
    setGeneration(next);
    updateUser(null);
  }, [updateUser]);

  const lockForLogout = useCallback(() => {
    logoutLock.current = true;
    writeLogoutPending();
    refreshSeq.current += 1;
    hideUi();
    setStatus("logout-failed");
    setError("退出失败，请重试。");
  }, [hideUi]);

  const unlockAfterLogout = useCallback(() => {
    logoutLock.current = false;
    clearLogoutPending();
    clearCsrfToken();
    resetUi();
    setStatus("anonymous");
    setError(null);
  }, [resetUi]);

  const applyCurrentMe = useCallback((me: AuthUser, started: number, seq: number) => {
    if (
      logoutLock.current ||
      loginLock.current ||
      started !== getGeneration() ||
      seq !== refreshSeq.current
    ) {
      return false;
    }
    const current = userRef.current;
    if (current && (me.id !== current.id || me.role !== current.role)) hideUi();
    setCsrfToken(me.csrf_token);
    updateUser(me);
    setStatus("authenticated");
    setError(null);
    return true;
  }, [hideUi, updateUser]);

  const refresh = useCallback(async (options?: { silent?: boolean }) => {
    if (loginLock.current) return;
    const started = getGeneration();
    const seq = ++refreshSeq.current;
    if (logoutLock.current || readLogoutPending()) {
      logoutLock.current = true;
      try {
        const me = await fetchMe();
        if (loginLock.current || started !== getGeneration() || seq !== refreshSeq.current) return;
        setCsrfToken(me.csrf_token);
        setStatus("logout-failed");
        setError("退出失败，请重试。");
      } catch (e) {
        if (loginLock.current || started !== getGeneration() || seq !== refreshSeq.current) return;
        if (e instanceof ApiError && e.status === 401) {
          unlockAfterLogout();
          return;
        }
        setStatus("logout-failed");
        setError(e instanceof Error ? e.message : "退出失败，请重试。");
      }
      return;
    }
    try {
      const me = await fetchMe();
      applyCurrentMe(me, started, seq);
    } catch (e) {
      if (
        logoutLock.current ||
        loginLock.current ||
        started !== getGeneration() ||
        seq !== refreshSeq.current
      ) {
        return;
      }
      if (e instanceof DOMException && e.name === "AbortError") return;
      if (e instanceof ApiError && e.message === "请求已取消。") return;
      const statusCode = e instanceof ApiError ? e.status : undefined;
      if (statusCode === 503 || statusCode === 0) {
        const message = e instanceof ApiError ? e.message : "认证服务暂不可用，请稍后重试。";
        if (!options?.silent) {
          setStatus("unavailable");
          setError(message);
        }
        notifyError(message);
        return;
      }
      resetUi();
      setStatus("anonymous");
    }
  }, [applyCurrentMe, resetUi, unlockAfterLogout]);

  useEffect(() => {
    clearLegacyToken();
    const timer = window.setTimeout(() => {
      void refresh();
    }, 0);
    return () => window.clearTimeout(timer);
  }, [refresh]);

  useEffect(() => {
    const onAuth = () => {
      if (logoutLock.current || loginLock.current) return;
      resetUi();
      setStatus("anonymous");
    };
    const onForbidden = () => {
      if (logoutLock.current || loginLock.current) return;
      void refresh();
    };
    const onVisible = () => {
      if (document.visibilityState !== "visible") return;
      if (loginLock.current) return;
      if (logoutLock.current || readLogoutPending()) {
        logoutLock.current = true;
        hideUi();
        setStatus("logout-failed");
        void refresh();
        return;
      }
      void refresh({ silent: statusRef.current === "authenticated" && userRef.current !== null });
    };
    const onPendingLogout = () => {
      lockForLogout();
    };
    const onLogoutDone = () => {
      unlockAfterLogout();
    };
    const onStorage = (event: StorageEvent) => {
      if (event.key !== LOGOUT_PENDING_KEY) return;
      if (event.newValue === "1") onPendingLogout();
      else onLogoutDone();
    };
    window.addEventListener(AUTH_EVENT, onAuth);
    window.addEventListener(FORBIDDEN_EVENT, onForbidden);
    window.addEventListener("focus", onVisible);
    window.addEventListener("pageshow", onVisible);
    window.addEventListener("storage", onStorage);
    const channel = new BroadcastChannel(CHANNEL);
    channelRef.current = channel;
    channel.onmessage = (event: MessageEvent<string>) => {
      if (event.data === LOGOUT_PENDING_EVENT) onPendingLogout();
      if (event.data === LOGOUT_DONE_EVENT) onLogoutDone();
    };
    return () => {
      window.removeEventListener(AUTH_EVENT, onAuth);
      window.removeEventListener(FORBIDDEN_EVENT, onForbidden);
      window.removeEventListener("focus", onVisible);
      window.removeEventListener("pageshow", onVisible);
      window.removeEventListener("storage", onStorage);
      channel.close();
      channelRef.current = null;
    };
  }, [hideUi, lockForLogout, refresh, resetUi, unlockAfterLogout]);

  const signIn = useCallback(
    async (username: string, password: string) => {
      if (authBusy.current || logoutLock.current || readLogoutPending()) return;
      authBusy.current = true;
      loginLock.current = true;
      refreshSeq.current += 1;
      try {
        resetUi();
        const started = getGeneration();
        const me = await login(username, password);
        refreshSeq.current += 1;
        if (logoutLock.current || readLogoutPending() || started !== getGeneration()) return;
        setCsrfToken(me.csrf_token);
        updateUser(me);
        setStatus("authenticated");
        setError(null);
      } catch (e) {
        setStatus("anonymous");
        const message = e instanceof Error ? e.message : "登录失败。";
        setError(message);
        notifyError(message);
        throw e;
      } finally {
        loginLock.current = false;
        authBusy.current = false;
      }
    },
    [resetUi, updateUser],
  );

  const signOut = useCallback(async () => {
    if (authBusy.current) return;
    authBusy.current = true;
    logoutLock.current = true;
    writeLogoutPending();
    refreshSeq.current += 1;
    hideUi();
    setStatus("loading");
    channelRef.current?.postMessage(LOGOUT_PENDING_EVENT);
    try {
      if (!getCsrfToken()) {
        const me = await fetchMe();
        setCsrfToken(me.csrf_token);
      }
      await logout();
      unlockAfterLogout();
      channelRef.current?.postMessage(LOGOUT_DONE_EVENT);
    } catch (e) {
      if (e instanceof ApiError && e.status === 401) {
        unlockAfterLogout();
        channelRef.current?.postMessage(LOGOUT_DONE_EVENT);
        return;
      }
      const message = e instanceof Error ? e.message : "退出失败，请重试。";
      setStatus("logout-failed");
      setError(message);
      notifyError(message);
    } finally {
      authBusy.current = false;
    }
  }, [hideUi, unlockAfterLogout]);

  const value = useMemo(
    () => ({ user, status, generation, refresh, signIn, signOut }),
    [user, status, generation, refresh, signIn, signOut],
  );

  return (
    <AuthContext.Provider value={value}>
      <Toaster position="top-center" richColors closeButton />
      {status === "loading" && (
        <div className="flex min-h-screen items-center justify-center text-sm text-muted-foreground">
          正在确认登录状态…
        </div>
      )}
      {status === "unavailable" && (
        <div className="flex min-h-screen flex-col items-center justify-center gap-3 p-6">
          <p className="text-sm text-destructive">{error}</p>
          <Button onClick={() => void refresh()}>重试</Button>
        </div>
      )}
      {status === "logout-failed" && (
        <div className="flex min-h-screen flex-col items-center justify-center gap-3 p-6">
          <p className="text-sm text-destructive">{error ?? "退出失败，请重试。"}</p>
          <Button onClick={() => void signOut()}>重试退出</Button>
        </div>
      )}
      {status === "anonymous" && (
        <LoginForm
          onSubmit={async (username, password) => {
            await signIn(username, password);
          }}
        />
      )}
      {status === "authenticated" && user ? children : null}
    </AuthContext.Provider>
  );
}
