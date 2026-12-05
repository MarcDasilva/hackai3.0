"use client";
import GradientASCII from "./gradient-ascii/GradientASCII";

/**
 * The light orange horizon. On the landing page it sits behind the title and scrolls away; the mask in
 * GradientASCII.css fades it into the site-wide dither. `at="bottom"` pins the SAME field to the foot of a page,
 * flipped, for /welcome.
 */
export default function AsciiField({ at = "top" }) {
  // The bottom field is mirrored in CSS, so its drift is reversed here to keep the motion rising on screen.
  return (
    <GradientASCII className={at === "bottom" ? "ascii-field ascii-field--bottom" : "ascii-field"} drift={at === "bottom" ? -1 : 1} shape="horizon" lightMode variation={2} mouseInteraction={false} clickEffect="none"
      colors={["#fff1e6", "#fad2b4", "#f2a978", "#e37a43"]} characters=" .:-=+*#" cellSize={18} density={0.55}
      glyphOpacity={0.6} gradientOpacity={0.55} flicker={0.35} speed={2.2} flow={1.6} scale={1.15} grain={0} glow={0}
      fontFamily="ui-monospace, Menlo, Consolas, monospace" />
  );
}
