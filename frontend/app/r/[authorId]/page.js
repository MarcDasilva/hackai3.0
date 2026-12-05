import Dock from "../../dock";
import Profile from "./profile";

export const metadata = { title: "Researcher — Prospect" };

export default async function ResearcherPage({ params }) {
  const { authorId } = await params;
  return (
    <main className="shell">
      <Dock />
      <Profile id={decodeURIComponent(authorId)} />
    </main>
  );
}
