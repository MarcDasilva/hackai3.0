import { Suspense } from "react";
import Dock from "../dock";
import Welcome from "./welcome";
import AsciiField from "../ascii-field";
import "./welcome.css";

export const metadata = { title: "Welcome — Prospect" };

export default function WelcomePage() {
  return (
    <main className="shell">
      <Dock />
      <section className="login-stage welcome-stage">
        <Suspense><Welcome /></Suspense>
      </section>
      <AsciiField at="bottom" />
    </main>
  );
}
