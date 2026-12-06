import Dock from "../dock";
import Pair from "./pair";
import "../welcome/welcome.css"; // the glass slabs (Card) and the capsule button are styled there
import "../matches/matches.css"; // the expand button and the map modal
import "./atlas.css";

export const metadata = { title: "Atlas — Prospect" };

// The earlier atlas (orbit and saved lists, atlas.js) is kept on disk but not mounted: Marc asked for it to be
// hidden for now while this pair finder takes the page.
export default function AtlasPage() {
  return (
    <main className="shell">
      <Dock />
      <Pair />
    </main>
  );
}
