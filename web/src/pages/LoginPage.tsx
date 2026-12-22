import { useState, type FormEvent } from "react";
import { api } from "../api/endpoints";
import type { User } from "../api/types";
import { ErrorView } from "../components/States";
import { toApiError } from "../state/useResource";
import type { ApiError } from "../api/client";
import { LangToggle, tr, useLang } from "../i18n";

/** Credentials go to `/auth/login` only; the session lives in HttpOnly cookies. Nothing is stored in JS. */
export function LoginPage({
  onLoggedIn,
}: {
  onLoggedIn: (user: User) => void;
}) {
  useLang();
  const [username, setUsername] = useState("");
  const [pw, setPw] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<ApiError | null>(null);

  async function submit(e: FormEvent): Promise<void> {
    e.preventDefault();
    setBusy(true);
    setError(null);
    try {
      const env = await api.login(username, pw);
      setPw("");
      if (env.data?.user) onLoggedIn(env.data.user);
    } catch (err) {
      setPw("");
      setError(toApiError(err));
    } finally {
      setBusy(false);
    }
  }

  return (
    <main className="login">
      <form
        className="panel login-form"
        onSubmit={submit}
        aria-label={tr("登录", "Sign in")}
      >
        <div style={{ display: "flex", justifyContent: "flex-end" }}>
          <LangToggle />
        </div>
        <h1>{tr("PQP 投研平台", "PQP Research")}</h1>
        <p className="muted">
          {tr(
            "仅用于研究与分析，本应用无法下单交易。",
            "Research and analysis only. This application cannot place orders.",
          )}
        </p>
        <label>
          {tr("用户名", "Username")}
          <input
            name="username"
            autoComplete="username"
            value={username}
            onChange={(e) => setUsername(e.target.value)}
            required
          />
        </label>
        <label>
          {tr("密码", "Password")}
          <input
            name="password"
            type="password"
            autoComplete="current-password"
            value={pw}
            onChange={(e) => setPw(e.target.value)}
            required
          />
        </label>
        <button type="submit" disabled={busy}>
          {busy ? tr("正在登录…", "Signing in…") : tr("登录", "Sign in")}
        </button>
        {error && <ErrorView error={error} />}
      </form>
    </main>
  );
}
