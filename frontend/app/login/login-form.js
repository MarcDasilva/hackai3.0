"use client";

import { useState } from "react";
import { useRouter } from "next/navigation";
import { supabase } from "../supabase";

export default function LoginForm() {
  const router = useRouter();
  const [mode, setMode] = useState("login");
  const [status, setStatus] = useState(null);
  const [busy, setBusy] = useState(false);

  async function submit(event) {
    event.preventDefault();
    setBusy(true);
    setStatus(null);
    const form = new FormData(event.currentTarget);
    const credentials = { email: form.get("email"), password: form.get("password") };
    const { data, error } = mode === "login"
      ? await supabase.auth.signInWithPassword(credentials)
      : await supabase.auth.signUp(credentials);
    setBusy(false);
    if (error) return setStatus(error.message);
    // /atlas sends a user with no profiles row on to /welcome. A sign-up returns a session ONLY when
    // "Confirm email" is off in Supabase; with it on there is no session until the emailed link is used.
    if (data.session) return router.push("/atlas");
    setStatus("Check your email to confirm your account.");
  }

  const login = mode === "login";
  return (
    <form className="login-card" method="post" onSubmit={submit}>
      <h1 id="login-title">{login ? "Log in" : "Create account"}</h1>
      <p className="introduction">{login ? "Pick up your atlas where you left it." : "Start your own atlas."}</p>
      <label>Email <input type="email" name="email" autoComplete="email" required /></label>
      <label>Password <input type="password" name="password" autoComplete={login ? "current-password" : "new-password"} minLength={6} required /></label>
      {status && <p className="login-status" role="status">{status}</p>}
      <button type="submit" disabled={busy}>{login ? "Continue" : "Sign up"} <span aria-hidden="true">→</span></button>
      <button type="button" className="login-switch" onClick={() => { setMode(login ? "signup" : "login"); setStatus(null); }}>
        {login ? "New here? Create an account" : "Already have an account? Log in"}
      </button>
    </form>
  );
}
