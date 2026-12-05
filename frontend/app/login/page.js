import Dock from "../dock";
import LoginForm from "./login-form";

export const metadata = { title: "Log in — Prospect" };

export default function Login() {
  return (
    <main className="shell">
      <Dock />
      <section className="login-stage" aria-labelledby="login-title">
        <LoginForm />
      </section>
    </main>
  );
}
