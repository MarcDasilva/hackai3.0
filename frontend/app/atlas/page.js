import Dock from "../dock";
import Atlas from "./atlas";
import "./atlas.css";

export const metadata = { title: "Your atlas — Prospect" };

export default function AtlasPage() {
  return (
    <main className="shell">
      <Dock />
      <Atlas />
    </main>
  );
}
