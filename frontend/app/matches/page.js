import Dock from "../dock";
import Matches from "./matches";

export const metadata = { title: "Your matches — Prospect" };

export default function MatchesPage() {
  return (
    <main className="shell">
      <Dock />
      <Matches />
    </main>
  );
}
