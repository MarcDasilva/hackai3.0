---
name: frontend-motion-design
description: Use when building or restyling a Prospect page or UI component to guide visual references, typography, colour, interaction design, and accessible motion.
---

# Frontend: add motion, remove AI slop

Apply this whenever you build or restyle a web page, landing page, portfolio or app UI. The goal is a site that looks designed by a person with taste: a specific visual direction, deliberate type and colour, and motion that gives it life.

## 1. Unslop the design before writing code

Generic output comes from generic input. Do these steps first.

1. **Work from a reference.** Ask the user for one or two screenshots or URLs of sites they like. Match or combine their styling (layout rhythm, type scale, spacing, colour use). If none are given, ask before inventing a look.
2. **Name a specific style.** Never build "a modern clean website". Commit to one named visual direction (for example brutalist, editorial, Swiss grid, retro-futurist, halftone print, dither/ASCII, glass, neo-skeuomorphic) and state it at the top of your plan. If the user has no preference, offer three named directions and let them pick.
3. **The user chooses fonts and colours.** Generate several variants of font pairings and palettes, show them, and let the user mix and match. Do not silently pick defaults.
4. **Lock a design system.** Once chosen, write down the tokens (fonts, type scale, colours, radii, shadows, spacing, motion timings) and build every section from them.

### Slop tropes to avoid

- No eyebrow text. Start each hero and section with its heading and omit small labels, kickers, or category lines above it.
- The default purple-to-blue gradient hero with a centred headline and two buttons
- Default system or over-used sans fonts with no pairing
- Three identical feature cards with an icon, heading and two lines
- Emoji used as icons
- Uniform rounded corners and soft grey shadows on everything
- A generic footer with four link columns and nothing else
- Every section the same height, same padding, same centre alignment
- Fade-in-on-scroll applied identically to every element

### Design rules that replace them

- **Type:** pair a thin serif with a bold sans-serif. Mixing two contrasting fonts fills a layout better than one neutral font. Good free sources: Fontshare, Collletttivo, and the fonts used on Awwwards-featured sites.
- **Accent colour:** use one accent, on the smallest area of the page (a button, a link, one word). It should take the least space and leave the strongest impression.
- **Shadows:** light from directly above. Blur should be 2 to 3 times the Y offset (Y 8px means blur 16 to 24px), with low opacity. No heavy, dark, all-direction shadows.
- **Focus by blur:** blur a full image or background, then leave an unblurred masked region where the eye should land. Put typography on top if it needs more interest.
- **One image, many pieces:** when there is only one photo, split it into fragments spread across the layout and set small text between them.
- **Texture and form:** add depth with grain and gradient textures and with deliberate SVG shapes instead of flat fills. Useful tools: Grainient (gradients and grain), Shapes (SVG forms), UI Colors (palette generation).
- **Footer:** design it as a branded section that helps navigation and conversion (large wordmark, a clear call to action, real personality), not a link dump.
- **Mockups and showcases:** prefer moving (video) mockups to static ones, and present work as a group of related pieces so colour and lighting read as one identity.

## 2. Add motion

Motion should make the site feel native and alive. Small details that need a sharp eye to notice are the ones that make the difference.

### Where to put it

- **Hero:** one signature moving element (animated logo, shader or fluid background, 3D scene, kinetic type)
- **Page and section transitions:** animated transitions between routes and between major sections
- **Scroll:** smooth scrolling, plus scroll-linked reveals that vary by element rather than one repeated fade
- **Micro-interactions:** hover, press, focus and loading states on buttons, cards, links and inputs
- **Text:** staggered or split-text entrances for headlines
- **Backgrounds:** subtle cursor-reactive or ambient movement

### Toolkit

Pick the lightest tool that achieves the effect. Verify each package name and its current docs before installing.

| Need | Tool |
|---|---|
| Ready-made animated React components | React Bits (reactbits.dev) |
| 3D scenes in React | React Three Fiber on three.js (start from its examples) |
| Smooth scrolling | Lenis |
| Page transitions | Barba.js |
| Cursor-following neon fluid background | WebGL Fluid Simulation |
| Liquid-chrome logo for a hero or intro | Liquid Logo (from the Paper Shaders team) |
| Volumetric clouds over real 3D maps | three-geospatial |
| WebGPU effects driven by an agent | vgpu |
| Particles, halftone, dither and ASCII effects | generate with a dedicated effect tool, export, then embed |
| Programmatic launch or motion-graphics video | Remotion |

High-end marketing sites are commonly built from this stack: React, three.js with React Three Fiber, Lenis, Barba.js, and WebP images.

### Remotion for video

1. `npx create-video@latest` to start a project.
2. `npx skills add remotion-dev/skills` to add Remotion's agent skills.
3. Build each scene as a React composition.
4. Preview in Remotion Studio, then render to MP4.

### Motion guardrails

- Honour `prefers-reduced-motion`: disable or simplify non-essential animation.
- Animate `transform` and `opacity`; avoid animating layout properties.
- Keep UI transitions short (roughly 150 to 400ms) with easing; save long, expressive motion for the hero.
- Lazy-load heavy 3D and shader code and provide a static fallback.
- Serve images as WebP.
- One signature effect per view. Motion everywhere is its own kind of slop.

## 3. Final check before delivering

- Can you name the visual style in two words?
- Did the user choose or approve the fonts and colours?
- Is the accent colour used sparingly?
- Do shadows follow the blur rule?
- Is there one signature motion moment, plus micro-interactions on interactive elements?
- Is the footer designed?
- Does anything on the page match the slop list above? If so, redo that part.
