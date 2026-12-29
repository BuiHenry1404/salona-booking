import { useState } from "react";
import type { FormEvent } from "react";
import { useNavigate } from "react-router-dom";
import { Button } from "../components/Button";
import { Field } from "../components/Field";
import { useAuth } from "../auth/AuthContext";
import { api, ApiError } from "../lib/api";

export function LoginScreen() {
  const { login } = useAuth();
  const navigate = useNavigate();
  const [phone, setPhone] = useState("");
  const [password, setPassword] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [recovering, setRecovering] = useState(false);
  const [recoveredNotice, setRecoveredNotice] = useState<string | null>(null);

  async function submit(event: FormEvent) {
    event.preventDefault();
    if (!phone.trim() || !password) {
      setError("Anh chị nhập đủ số điện thoại và mật khẩu giúp em ạ.");
      return;
    }
    setError(null);
    setBusy(true);
    try {
      const role = await login(phone.trim(), password);
      navigate(role === "admin" ? "/chu-tiem" : "/", { replace: true });
    } catch (err) {
      setError(err instanceof Error ? err.message : "Đăng nhập không được ạ.");
    } finally {
      setBusy(false);
    }
  }

  if (recovering) {
    return (
      <main className="screen screen--narrow">
        <h1 style={{ fontSize: 30, marginBottom: "var(--s4)" }}>Tiệm Nail &amp; Tóc</h1>
        <OwnerRecoveryForm
          onDone={() => {
            setRecovering(false);
            setRecoveredNotice("Đã đổi mật khẩu, anh chị đăng nhập lại ạ.");
          }}
          onBack={() => setRecovering(false)}
        />
      </main>
    );
  }

  return (
    <main className="screen screen--narrow">
      <h1 style={{ fontSize: 30, marginBottom: "var(--s4)" }}>Tiệm Nail &amp; Tóc</h1>

      <form onSubmit={submit} noValidate>
        <Field
          label="Số điện thoại"
          hint="Số anh chị vẫn dùng, ví dụ 0912345678"
          inputMode="numeric"
          autoComplete="tel"
          value={phone}
          onChange={(e) => setPhone(e.target.value)}
        />
        <Field
          label="Mật khẩu"
          type="password"
          autoComplete="current-password"
          value={password}
          onChange={(e) => setPassword(e.target.value)}
        />

        {/* role="alert" để trình đọc màn hình đọc lên ngay, không phải chỉ đổi màu. */}
        {error && (
          <p role="alert" className="alert alert--danger">
            {error}
          </p>
        )}
        {recoveredNotice && (
          <p role="status" className="alert alert--success">
            {recoveredNotice}
          </p>
        )}

        <Button type="submit" loading={busy}>
          Đăng nhập
        </Button>
      </form>

      <p style={{ marginTop: "var(--s4)", fontSize: 19 }}>
        Quên mật khẩu thì anh chị gọi cho tiệm, chủ tiệm đặt lại giúp ạ.
      </p>

      <Button
        type="button"
        variant="ghost"
        onClick={() => {
          setRecoveredNotice(null);
          setRecovering(true);
        }}
      >
        Tôi là chủ tiệm, quên mật khẩu
      </Button>
    </main>
  );
}

interface OwnerRecoveryFormProps {
  onDone: () => void;
  onBack: () => void;
}

function OwnerRecoveryForm({ onDone, onBack }: OwnerRecoveryFormProps) {
  const [phone, setPhone] = useState("");
  const [recoveryCode, setRecoveryCode] = useState("");
  const [newPassword, setNewPassword] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  async function submit(event: FormEvent) {
    event.preventDefault();
    const code = recoveryCode.replace(/\s+/g, "");
    if (code.length !== 6 || !/^\d{6}$/.test(code)) {
      setError("Mã khôi phục gồm 6 chữ số ạ.");
      return;
    }
    if (newPassword.length < 12) {
      setError("Mật khẩu mới cần ít nhất 12 ký tự ạ.");
      return;
    }
    setError(null);
    setBusy(true);
    try {
      await api.post("/api/v1/auth/admin/reset-password", {
        phone: phone.trim(),
        recovery_code: code,
        new_password: newPassword,
      });
      onDone();
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Đổi mật khẩu không được ạ.");
    } finally {
      setBusy(false);
    }
  }

  return (
    <form onSubmit={submit} noValidate>
      <Field
        label="Số điện thoại"
        hint="Số anh chị vẫn dùng, ví dụ 0912345678"
        inputMode="numeric"
        autoComplete="tel"
        value={phone}
        onChange={(e) => setPhone(e.target.value)}
      />
      <Field
        label="Mã khôi phục 6 số"
        inputMode="numeric"
        autoComplete="off"
        value={recoveryCode}
        onChange={(e) => setRecoveryCode(e.target.value)}
      />
      <Field
        label="Mật khẩu mới"
        type="password"
        autoComplete="new-password"
        value={newPassword}
        onChange={(e) => setNewPassword(e.target.value)}
      />

      {error && (
        <p role="alert" className="alert alert--danger">
          {error}
        </p>
      )}

      <Button type="submit" loading={busy}>
        Đổi mật khẩu
      </Button>
      <Button type="button" variant="ghost" onClick={onBack}>
        Quay lại đăng nhập
      </Button>
    </form>
  );
}
