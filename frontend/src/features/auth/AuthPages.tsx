import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ArrowRight, Eye, EyeOff } from "lucide-react";
import { useState, type FormEvent, type ReactNode } from "react";
import { Navigate, useNavigate, useSearchParams } from "react-router";
import { LogoMark } from "@/components/layout/Logo";
import { Button, Callout, Field, Input } from "@/components/ui";
import { api, errorMessage } from "@/lib/api";
import { cn } from "@/lib/cn";
import { qk } from "@/lib/queryKeys";
import { FullScreenLoader } from "./AuthGate";

function AuthFrame({ title, subtitle, children, footer }: { title: string; subtitle: ReactNode; children: ReactNode; footer?: ReactNode }) {
  return (
    <div className="flex min-h-dvh flex-col bg-bg">
      <div className="flex flex-1 items-center justify-center px-6 py-16">
        <div className="w-full max-w-[360px]">
          <LogoMark className="size-9" />
          <h1 className="mt-6 text-xl font-semibold tracking-[-0.02em] text-fg">{title}</h1>
          <p className="mt-1.5 text-sm leading-5 text-fg-3">{subtitle}</p>
          <div className="mt-7">{children}</div>
          {footer && <div className="mt-6 text-xs text-fg-3">{footer}</div>}
        </div>
      </div>
      <div className="flex items-center justify-between px-6 py-4 text-2xs text-fg-4">
        <span>Atlas Apply · self-hosted career automation</span>
        <span>Single owner workspace</span>
      </div>
    </div>
  );
}

function PasswordInput({ id, value, onChange, autoComplete, placeholder }: { id: string; value: string; onChange: (v: string) => void; autoComplete: string; placeholder?: string }) {
  const [show, setShow] = useState(false);
  return (
    <Input
      id={id}
      type={show ? "text" : "password"}
      value={value}
      onChange={(e) => onChange(e.target.value)}
      autoComplete={autoComplete}
      placeholder={placeholder}
      required
      className="[&_input]:h-9"
      trailing={
        <button
          type="button"
          onClick={() => setShow((s) => !s)}
          aria-label={show ? "Hide password" : "Show password"}
          className="flex size-6 items-center justify-center rounded text-fg-3 hover:text-fg [&_svg]:size-3.5"
        >
          {show ? <EyeOff /> : <Eye />}
        </button>
      }
    />
  );
}

export function LoginPage() {
  const [params] = useSearchParams();
  const navigate = useNavigate();
  const qc = useQueryClient();
  const setup = useQuery({ queryKey: qk.setupStatus, queryFn: api.auth.setupStatus, retry: 1 });
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const login = useMutation({
    mutationFn: api.auth.login,
    meta: { silentError: true },
    onSuccess: (user) => {
      qc.setQueryData(qk.me, user);
      const next = params.get("next");
      navigate(next && next.startsWith("/") ? next : "/", { replace: true });
    },
  });

  if (setup.isLoading) return <FullScreenLoader />;
  if (setup.data?.needs_setup) return <Navigate to="/setup" replace />;

  const submit = (e: FormEvent) => {
    e.preventDefault();
    login.mutate({ email: email.trim(), password });
  };

  return (
    <AuthFrame title="Sign in to Atlas Apply" subtitle="Your agents keep working while you're away. Sign in to review what they found.">
      <form onSubmit={submit} className="space-y-4">
        {login.error && <Callout tone="crit">{errorMessage(login.error)}</Callout>}
        <Field label="Email" htmlFor="email">
          <Input
            id="email"
            type="email"
            autoComplete="username"
            value={email}
            onChange={(e) => setEmail(e.target.value)}
            required
            autoFocus
            className="h-9"
          />
        </Field>
        <Field label="Password" htmlFor="password">
          <PasswordInput id="password" value={password} onChange={setPassword} autoComplete="current-password" />
        </Field>
        <Button type="submit" variant="primary" size="lg" className="w-full" loading={login.isPending} trailing={!login.isPending && <ArrowRight />}>
          Sign in
        </Button>
      </form>
    </AuthFrame>
  );
}

function strength(pw: string): { score: number; label: string } {
  let s = 0;
  if (pw.length >= 10) s++;
  if (pw.length >= 14) s++;
  if (/[A-Z]/.test(pw) && /[a-z]/.test(pw)) s++;
  if (/\d/.test(pw) && /[^A-Za-z0-9]/.test(pw)) s++;
  return { score: s, label: ["Too short", "Weak", "Fair", "Good", "Strong"][s] ?? "" };
}

export function SetupPage() {
  const navigate = useNavigate();
  const qc = useQueryClient();
  const setup = useQuery({ queryKey: qk.setupStatus, queryFn: api.auth.setupStatus, retry: 1 });
  const [name, setName] = useState("");
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [token, setToken] = useState("");
  const create = useMutation({
    mutationFn: api.auth.setup,
    meta: { silentError: true },
    onSuccess: (user) => {
      qc.setQueryData(qk.me, user);
      qc.setQueryData(qk.setupStatus, { needs_setup: false, setup_token_required: false });
      navigate("/", { replace: true });
    },
  });

  if (setup.isLoading) return <FullScreenLoader />;
  if (setup.data && !setup.data.needs_setup) return <Navigate to="/login" replace />;

  const st = strength(password);
  const tooShort = password.length > 0 && password.length < 10;

  return (
    <AuthFrame
      title="Set up your workspace"
      subtitle="Create the owner account. Atlas Apply is single-user: this account approves every application and message before anything leaves the system."
      footer="Your password is hashed with Argon2. Integration secrets you add later are encrypted at rest."
    >
      <form
        onSubmit={(e) => {
          e.preventDefault();
          if (password.length < 10) return;
          create.mutate({ email: email.trim(), password, name: name.trim() || undefined, setup_token: token.trim() || undefined });
        }}
        className="space-y-4"
      >
        {create.error && <Callout tone="crit">{errorMessage(create.error)}</Callout>}
        <Field label="Name" htmlFor="name">
          <Input id="name" value={name} onChange={(e) => setName(e.target.value)} autoComplete="name" className="h-9" autoFocus />
        </Field>
        <Field label="Email" htmlFor="email">
          <Input id="email" type="email" value={email} onChange={(e) => setEmail(e.target.value)} autoComplete="username" required className="h-9" />
        </Field>
        <Field
          label="Password"
          htmlFor="password"
          error={tooShort ? "Use at least 10 characters." : undefined}
          aside={password ? <span className="text-xs text-fg-3">{st.label}</span> : null}
        >
          <PasswordInput id="password" value={password} onChange={setPassword} autoComplete="new-password" />
          <div className="mt-1 grid grid-cols-4 gap-1" aria-hidden>
            {[0, 1, 2, 3].map((i) => (
              <span key={i} className={cn("h-0.5 rounded-full transition-colors", i < st.score ? (st.score >= 3 ? "bg-good" : "bg-warn") : "bg-surface-3")} />
            ))}
          </div>
        </Field>
        {setup.data?.setup_token_required && (
          <Field label="Setup token" htmlFor="token" hint="Printed in the server logs / set as SETUP_TOKEN on the server.">
            <Input id="token" value={token} onChange={(e) => setToken(e.target.value)} required className="h-9 font-mono" />
          </Field>
        )}
        <Button type="submit" variant="primary" size="lg" className="w-full" loading={create.isPending} disabled={password.length < 10}>
          Create owner account
        </Button>
      </form>
    </AuthFrame>
  );
}
