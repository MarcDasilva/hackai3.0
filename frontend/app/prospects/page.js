import Dock from "../dock";
import Prospects from "./prospects";

export const metadata = { title: "Prospects — Prospect" };

export default function ProspectsPage() {
  return (
    <main className="shell">
      <Dock />
      <Prospects />
    </main>
  );
}
