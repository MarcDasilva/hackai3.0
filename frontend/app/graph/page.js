import { Suspense } from "react";
import Dock from "../dock";
import Graph from "./graph";
import "./graph.css";

export const metadata = { title: "Graph — Prospect" };

export default function GraphPage() {
  return (
    <main className="shell graph-shell">
      <Dock />
      <Suspense><Graph /></Suspense>
    </main>
  );
}
