import { Suspense } from "react";
import Dock from "../dock";
import Welcome from "./welcome";
import "./welcome.css";

export const metadata = { title: "Welcome — Prospect" };

export default function WelcomePage() {
  return (
    <main className="shell">
      <Dock />
      <section className="login-stage welcome-stage" aria-labelledby="welcome-title">
        <Suspense><Welcome /></Suspense>
      </section>
    </main>
  );
}
