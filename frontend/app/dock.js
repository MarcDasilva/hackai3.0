"use client";

import Brand from "./brand";
import GlassSurface from "./glass/GlassSurface";

// Sticky glass dock shared by every page that has a masthead. Height is fixed at
// 56px so .atlas can keep --mast-height in sync — change BOTH or the hero loses its fit.
export default function Dock() {
  return (
    <header className="masthead">
      <GlassSurface width="fit-content" height={56} borderRadius={31} brightness={70} opacity={0.9} blur={9} displace={0.4} distortionScale={-110} className="dock">
        <Brand />
        <nav aria-label="Main navigation">
          <a href="/#features">Features</a>
          <a className="external" href="https://github.com/MarcDasilva/hackai3.0">GitHub <span aria-hidden="true">↗</span></a>
          <a className="login" href="/login">Log in</a>
        </nav>
      </GlassSurface>
    </header>
  );
}
