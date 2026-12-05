import Dock from "../../../dock";
import PathView from "./path";

export const metadata = { title: "Path — Prospect" };

export default async function PathPage({ params }) {
  const { authorId } = await params;
  return (
    <main className="shell">
      <Dock />
      <PathView target={decodeURIComponent(authorId)} />
    </main>
  );
}
