import { Suspense } from "react";
import Editor from "./editor";

export const metadata = { title: "Prospect — Mii editor", description: "Build a simple 3D avatar from a handful of face options." };

export default function MiiPage() {
  return <Suspense><Editor /></Suspense>;
}
