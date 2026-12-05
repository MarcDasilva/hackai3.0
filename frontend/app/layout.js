import localFont from "next/font/local";
import "./globals.css";
import DitherField from "./dither-field";

const chillax = localFont({
  src: "./fonts/Chillax-Variable.woff2",
  variable: "--chillax",
  weight: "200 700",
  display: "block",
});

const synonym = localFont({
  src: "./fonts/Synonym-Regular.otf",
  variable: "--synonym",
  weight: "400",
  display: "block",
});

export const metadata = {
  title: "Prospect — A research atlas",
  description: "Trace the people, papers and collaborations that connect the research world.",
};

export default function RootLayout({ children }) {
  return (
    <html lang="en" className={chillax.variable + " " + synonym.variable}>
      <body><DitherField />{children}</body>
    </html>
  );
}
