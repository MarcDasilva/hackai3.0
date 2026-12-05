import { Suspense } from "react";
import Figures from "./figures";

export const metadata = { title: "Prospect — Figure states" };

export default function Page() {
  return <Suspense><Figures /></Suspense>;
}
