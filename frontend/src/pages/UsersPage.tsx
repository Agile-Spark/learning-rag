import { useState } from "react";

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
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table";

import { api, type Role, type UserAccount } from "../lib/api";
import { notifyError, notifySuccess } from "../lib/notify";
import { useLoader } from "../lib/usePolling";

export default function UsersPage() {
  const { data, refresh } = useLoader(() => api.users(), [], null);
  const [username, setUsername] = useState("");
  const [role, setRole] = useState<Role>("employee");
  const [password, setPassword] = useState("");
  const [resetTarget, setResetTarget] = useState<UserAccount | null>(null);
  const [newPassword, setNewPassword] = useState("");

  const create = async () => {
    const issues: string[] = [];
    if (!username.trim()) issues.push("登录名不能为空。");
    if (password.length < 8) issues.push("密码至少 8 个字符。");
    if (issues.length) {
      notifyError(issues.join(" "));
      return;
    }
    try {
      await api.createUser({ username, role, password });
      setUsername("");
      setPassword("");
      notifySuccess(`已开户 ${username.trim()}。`);
      refresh();
    } catch (e) {
      setPassword("");
      notifyError(e);
    }
  };

  const reset = async () => {
    if (!resetTarget) return;
    if (newPassword.length < 8) {
      notifyError("新密码至少 8 个字符。");
      return;
    }
    try {
      await api.resetPassword(resetTarget.id, newPassword);
      notifySuccess(`已重置 ${resetTarget.username} 的密码。`);
      setNewPassword("");
      setResetTarget(null);
    } catch (e) {
      setNewPassword("");
      notifyError(e);
    }
  };

  return (
    <div className="flex flex-col gap-4">
      <Card>
        <CardHeader>
          <CardTitle>账号管理</CardTitle>
          <CardDescription>
            由管理员开户并直接设置密码。不能停用或降级最后一个可用管理员。
          </CardDescription>
        </CardHeader>
        <CardContent>
          <FieldGroup className="grid gap-3 md:grid-cols-4">
            <Field>
              <FieldLabel htmlFor="new-username">登录名</FieldLabel>
              <Input
                id="new-username"
                value={username}
                onChange={(e) => setUsername(e.target.value)}
              />
            </Field>
            <Field>
              <FieldLabel>角色</FieldLabel>
              <Select value={role} onValueChange={(v) => setRole(v as Role)}>
                <SelectTrigger>
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  <SelectItem value="employee">员工</SelectItem>
                  <SelectItem value="admin">系统管理员</SelectItem>
                </SelectContent>
              </Select>
            </Field>
            <Field>
              <FieldLabel htmlFor="new-password">初始密码</FieldLabel>
              <Input
                id="new-password"
                type="password"
                autoComplete="new-password"
                value={password}
                onChange={(e) => setPassword(e.target.value)}
              />
            </Field>
            <div className="flex items-end">
              <Button onClick={() => void create()}>开户</Button>
            </div>
          </FieldGroup>
        </CardContent>
      </Card>
      <Card>
        <CardContent>
          <Table>
            <TableHeader>
              <TableRow>
                <TableHead>登录名</TableHead>
                <TableHead>角色</TableHead>
                <TableHead>状态</TableHead>
                <TableHead>操作</TableHead>
              </TableRow>
            </TableHeader>
            <TableBody>
              {(data?.items ?? []).map((user) => (
                <TableRow key={user.id}>
                  <TableCell>{user.username}</TableCell>
                  <TableCell>{user.role === "admin" ? "系统管理员" : "员工"}</TableCell>
                  <TableCell>{user.enabled ? "启用" : "停用"}</TableCell>
                  <TableCell className="flex flex-wrap gap-2">
                    <Button
                      size="sm"
                      variant="outline"
                      onClick={() =>
                        void api
                          .patchUser(user.id, { enabled: !user.enabled })
                          .then(() => {
                            notifySuccess(user.enabled ? "已停用账号。" : "已启用账号。");
                            refresh();
                          })
                          .catch(notifyError)
                      }
                    >
                      {user.enabled ? "停用" : "启用"}
                    </Button>
                    <Button
                      size="sm"
                      variant="outline"
                      onClick={() =>
                        void api
                          .patchUser(user.id, {
                            role: user.role === "admin" ? "employee" : "admin",
                          })
                          .then(() => {
                            notifySuccess("已更新角色。");
                            refresh();
                          })
                          .catch(notifyError)
                      }
                    >
                      {user.role === "admin" ? "改为员工" : "设为管理员"}
                    </Button>
                    <Button
                      size="sm"
                      variant="outline"
                      onClick={() => {
                        setResetTarget(user);
                        setNewPassword("");
                      }}
                    >
                      重置密码
                    </Button>
                  </TableCell>
                </TableRow>
              ))}
            </TableBody>
          </Table>
        </CardContent>
      </Card>
      {resetTarget && (
        <Card>
          <CardHeader>
            <CardTitle>重置密码</CardTitle>
            <CardDescription>
              确认为账号 {resetTarget.username} 设置新密码。提交后该账号需要重新登录。
            </CardDescription>
          </CardHeader>
          <CardContent className="flex flex-col gap-3">
            <Input
              type="password"
              autoComplete="new-password"
              value={newPassword}
              onChange={(e) => setNewPassword(e.target.value)}
            />
            <div className="flex gap-2">
              <Button onClick={() => void reset()}>确认重置</Button>
              <Button
                variant="outline"
                onClick={() => {
                  setResetTarget(null);
                  setNewPassword("");
                }}
              >
                取消
              </Button>
            </div>
          </CardContent>
        </Card>
      )}
    </div>
  );
}
