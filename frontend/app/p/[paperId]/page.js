import Dock from "../../dock";
import Paper from "./paper";

export const metadata = { title: "Paper — Prospect" };

export default async function PaperPage({ params }) {
  const { paperId } = await params;
  return (
    <main className="shell">
      <Dock />
      <Paper id={decodeURIComponent(paperId)} />
    </main>
  );
}
