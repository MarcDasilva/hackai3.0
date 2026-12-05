import { Suspense } from "react";
import Gallery from "./gallery";

export const metadata = { title: "Prospect — Figures", description: "Ten simple figures, one for each kind of researcher." };

export default function MiiPage() {
  return <Suspense><Gallery /></Suspense>;
}
