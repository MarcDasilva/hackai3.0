"use client";

import { useEffect, useId, useLayoutEffect, useMemo, useRef, useState } from "react";
import { useRouter } from "next/navigation";
import { figureFor } from "../figure";
import { PERSONALITIES } from "../mii/personalities";
import { loadOrbit } from "./orbit-data";
import "./orbit.css";

const TAU = Math.PI * 2;
const SIZE = [64, 40, 28];
const FONT = [15, 12, 10.5];
// Below this width the outer label margin is dropped and every label is set smaller.
const NARROW = 560;
const edgeOpacity = p => Math.min(0.9, Math.max(0.15, p ?? 0));
const figureSrc = id => `/miis/${PERSONALITIES.some(p => p.id === id) ? id : "newcomer"}.png`;
const papers = n => `${n} joint paper${n === 1 ? "" : "s"}`;

/** Full name if it fits, else the surname, else the surname cut with an ellipsis. Width is estimated, not measured. */
function fitLabel(name, maxPx, fontSize) {
  const chars = Math.max(4, Math.floor(maxPx / (fontSize * 0.56)));
  if (name.length <= chars) return name;
  // Skip trailing initials, or "Sofia Waissbluth A." would be labelled "A.".
  const words = name.trim().split(/\s+/);
  const last = words.findLast(w => w.replace(/\W/g, "").length > 1) || words.at(-1);
  return last.length <= chars ? last : last.slice(0, chars - 1) + "…";
}

/**
 * Ring geometry for a W-pixel square. Narrow screens set labels smaller, keep only room for a
 * 9px ring-two name below the outer ring, and push ring one outward with a smaller centre —
 * otherwise 12 forty-pixel figures overlap each other and the centre's name lines at 390px.
 */
function rings(W) {
  const c = W / 2;
  const narrow = W < NARROW;
  const font2 = narrow ? 9 : FONT[2];
  const r2 = c - (SIZE[2] / 2 + font2 + (narrow ? 5 : 10));
  return { c, narrow, r2, r1: r2 * (narrow ? 0.67 : 0.56), centre: narrow ? 52 : SIZE[0], font1: narrow ? 11 : FONT[1], font2 };
}

/**
 * Ring-one slot order. The six parents are spread evenly round the ring so their ring-two
 * clusters fan out over the whole circle instead of piling into one half; the anchor, when
 * present, takes slot 0 and the parents share the remaining slots.
 */
function slotOrder(anchor, parents, rest) {
  const lead = anchor ? 1 : 0;
  const n = lead + parents.length + rest.length;
  const slots = Array(n).fill(null);
  if (anchor) slots[0] = anchor;
  parents.forEach((p, k) => { slots[lead + Math.floor(k * (n - lead) / parents.length)] = p; });
  let i = 0;
  return slots.map(s => s || rest[i++]);
}

function layout(data, W, anchorNode, anchorName) {
  const { c, r1, r2, font1, font2 } = rings(W);
  const at = (r, a) => [c + r * Math.cos(a), c + r * Math.sin(a)];
  const parentIds = new Set(data.ring2.map(n => n.parent));
  const parents = data.ring1.filter(n => parentIds.has(n.id));
  const ring1 = slotOrder(anchorNode, parents, data.ring1.filter(n => !parentIds.has(n.id)));

  const n1 = ring1.length;
  const step1 = TAU / Math.max(n1, 1);
  // Odd counts put a node at the top; even counts straddle it. Either way NO node sits straight
  // below the centre, where the user's name and the "via" line are drawn.
  const start = -Math.PI / 2 + (n1 % 2 ? 0 : step1 / 2);
  const fit1 = Math.min(116, r1 * step1 - 6);
  const withWhom = anchorNode ? `with ${anchorName}` : "with you";
  const nodes = [];
  const edges = [];
  const byId = new Map();
  ring1.forEach((n, slot) => {
    const angle = start + slot * step1;
    const [x, y] = at(r1, angle);
    const node = {
      ...n, ring: 1, x, y, angle,
      label: fitLabel(n.name, fit1, font1), font: font1,
      tie: n.anchor ? "Your anchor in the atlas" : `${papers(n.joint_papers)} ${withWhom}`,
    };
    nodes.push(node);
    byId.set(n.id, node);
    edges.push({ key: `1-${n.id}`, ring: 1, x1: c, y1: c, x2: x, y2: y, opacity: n.anchor ? 0.9 : edgeOpacity(n.probability) });
  });

  const spread = Math.min((TAU / Math.max(parents.length, 1)) * 0.92 / 4, (15 * Math.PI) / 180);
  const fit2 = Math.min(84, r2 * spread - 2);
  for (const parent of parents) {
    const p = byId.get(parent.id);
    const kids = data.ring2.filter(n => n.parent === parent.id);
    kids.forEach((n, j) => {
      const angle = p.angle + (j - (kids.length - 1) / 2) * spread;
      const [x, y] = at(r2, angle);
      nodes.push({
        ...n, ring: 2, x, y, angle,
        label: fitLabel(n.name, fit2, font2), font: font2,
        tie: `${papers(n.joint_papers)} with ${p.name}`,
      });
      edges.push({ key: `2-${n.id}`, ring: 2, x1: p.x, y1: p.y, x2: x, y2: y, opacity: edgeOpacity(n.probability) });
    });
  }
  return { nodes, edges };
}

/**
 * The user's neighbourhood on /atlas: their figure in the centre, the source node's 12 strongest
 * co-authors on ring one and up to 24 second-hop people on ring two. `sourceId` is the profile's
 * author_id, else its anchor_author_id (the page resolves it). When the user is anchored the
 * anchor is drawn as a highlighted ring-one node and every ring-one tie is the anchor's.
 */
export default function OrbitView({ sourceId, profile }) {
  return sourceId ? <Orbit key={sourceId} sourceId={sourceId} profile={profile} /> : null;
}

function Orbit({ sourceId, profile }) {
  const router = useRouter();
  const frame = useRef(null);
  const [W, setW] = useState(640);
  const [state, setState] = useState({ status: "loading" });
  const [active, setActive] = useState(null);
  const uid = useId().replace(/[^\w-]/g, "");
  const clipId = `orbit-clip-${uid}`;
  const tipId = `orbit-tip-${uid}`;
  const anchored = !profile?.author_id && Boolean(profile?.anchor_author_id);

  // 1 viewBox unit = 1 CSS pixel, so the 40px and 28px figures stay that size at every width.
  useLayoutEffect(() => {
    const el = frame.current;
    const fit = () => setW(Math.max(280, Math.round(el.clientWidth)));
    fit();
    const observer = new ResizeObserver(fit);
    observer.observe(el);
    return () => observer.disconnect();
  }, []);

  useEffect(() => {
    let live = true;
    loadOrbit(sourceId, anchored).then(
      data => live && setState({ status: "ready", data }),
      error => live && setState({ status: "error", error }),
    );
    return () => { live = false; };
  }, [sourceId, anchored]);

  const data = state.data;
  const anchorName = data?.source?.name || "your anchor";
  const anchorNode = useMemo(() => anchored && data ? {
    id: sourceId, name: anchorName, institution: data.source?.institution || null, expanded: true, anchor: true,
  } : null, [anchored, data, sourceId, anchorName]);
  const orbit = useMemo(() => data && layout(data, W, anchorNode, anchorName), [data, W, anchorNode, anchorName]);

  const { c, r1, r2, centre } = rings(W);
  // Touch NEVER opens the tooltip: iOS treats a hover-time DOM change as the first tap and would
  // need a second tap to follow the link.
  const hover = id => event => { if (event.pointerType === "mouse") setActive(id); };
  const tip = orbit?.nodes.find(n => n.id === active);
  const count = orbit?.nodes.length ?? 0;
  const name = profile?.display_name || "You";
  const own = fitLabel(name, r1 * 1.1, FONT[0]);
  const via = anchored && data ? fitLabel(`via ${anchorName}`, r1 * 1.1, 12) : null;
  // Label widths are estimates (see fitLabel); the plate only has to cover the strokes, not fit exactly.
  const plate = Math.max(own.length * FONT[0] * 0.56, (via?.length ?? 0) * 12 * 0.56) + 14;

  const go = event => {
    if (event.metaKey || event.ctrlKey || event.shiftKey || event.altKey || event.button) return;
    event.preventDefault();
    router.push(event.currentTarget.getAttribute("href"));
  };

  return (
    <figure className="orbit-view" ref={frame}>
      <svg viewBox={`0 0 ${W} ${W}`} role="group" aria-label={`${name}'s orbit, ${count} researchers`}>
        <defs>
          <clipPath id={clipId} clipPathUnits="objectBoundingBox"><circle cx=".5" cy=".5" r=".5" /></clipPath>
        </defs>
        <g aria-hidden="true">
          <circle className="orbit-guide" cx={c} cy={c} r={r1} />
          <circle className="orbit-guide" cx={c} cy={c} r={r2} />
        </g>

        {orbit && (
          <g>
            {[1, 2].map(ring => (
              <g key={ring} className="orbit-ring" data-ring={ring} aria-hidden="true">
                {orbit.edges.filter(e => e.ring === ring).map(e => (
                  <line key={e.key} className="orbit-edge" x1={e.x1} y1={e.y1} x2={e.x2} y2={e.y2} strokeOpacity={e.opacity} />
                ))}
              </g>
            ))}
            {[1, 2].map(ring => (
              <g key={ring} className="orbit-ring" data-ring={ring}>
                {orbit.nodes.filter(n => n.ring === ring).map(n => {
                  const s = SIZE[ring];
                  return (
                    <a key={n.id} href={`/r/${n.id}`} className="orbit-node" data-ring={ring}
                      data-stub={n.expanded ? undefined : ""} data-anchor={n.anchor ? "" : undefined}
                      transform={`translate(${n.x} ${n.y})`}
                      aria-label={`${n.name}, ${n.institution || "institution unknown"}`}
                      aria-describedby={active === n.id ? tipId : undefined}
                      onClick={go}
                      onPointerEnter={hover(n.id)} onPointerLeave={() => setActive(null)}
                      onFocus={() => setActive(n.id)} onBlur={() => setActive(null)}>
                      <g className="orbit-node__body">
                        {n.anchor && <circle className="orbit-halo" r={s / 2 + 4} />}
                        <circle className="orbit-node__disc" r={s / 2} />
                        <image href={figureSrc(figureFor(n.id))} x={-s / 2} y={-s / 2} width={s} height={s} clipPath={`url(#${clipId})`} />
                        <circle className="orbit-node__rim" r={s / 2} />
                      </g>
                    </a>
                  );
                })}
              </g>
            ))}
            {/* Names paint above EVERY figure so a tight ring never hides one under its neighbour. */}
            {[1, 2].map(ring => (
              <g key={ring} className="orbit-ring" data-ring={ring} aria-hidden="true">
                {orbit.nodes.filter(n => n.ring === ring).map(n => (
                  <text key={n.id} className="orbit-label" data-ring={ring} data-active={active === n.id ? "" : undefined}
                    x={n.x} y={n.y + SIZE[ring] / 2 + n.font + 3} fontSize={n.font}>{n.label}</text>
                ))}
              </g>
            ))}
          </g>
        )}

        <g className="orbit-centre" transform={`translate(${c} ${c})`}>
          <circle className="orbit-halo" r={centre / 2 + 4} />
          <circle className="orbit-node__disc" r={centre / 2} />
          <image href={figureSrc(profile?.figure)} x={-centre / 2} y={-centre / 2} width={centre} height={centre} clipPath={`url(#${clipId})`} aria-hidden="true" />
          {/* Paper backdrop: every ring-one edge leaves the centre, so without it lines strike through the name. */}
          <rect className="orbit-centre__plate" x={-plate / 2} y={centre / 2 + 4} width={plate} height={via ? 40 : 24} rx="4" />
          <text y={centre / 2 + FONT[0] + 6}>{own}</text>
          {via && <text className="orbit-via" y={centre / 2 + FONT[0] + 23}>{via}</text>}
        </g>
      </svg>

      {tip && (
        <div id={tipId} className="orbit-tip" role="tooltip"
          style={{ left: tip.x, top: tip.y - SIZE[tip.ring] / 2 - 12, "--tx": `${(tip.x / W) * 100}%` }}>
          <strong>{tip.name}</strong>
          <span>{tip.institution || "Institution unknown"}</span>
          <span>{tip.tie}</span>
          {!tip.expanded && <span>Not yet expanded by the crawler</span>}
        </div>
      )}

      <figcaption className="orbit-note" aria-live="polite">
        {state.status === "loading" && "Loading collaborators"}
        {state.status === "error" && "Could not load collaborators. Reload to try again."}
        {state.status === "ready" && (count === 0 && !anchored
          ? "No co-authors in the atlas yet."
          : "Fainter lines are weaker ties. A dashed ring means the crawler has not expanded that person yet.")}
      </figcaption>
    </figure>
  );
}
