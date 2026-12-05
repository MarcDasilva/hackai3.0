import { getNeighbours, getResearchersByIds } from "../atlas-data";

const RING_ONE = 12;
const PARENTS = 6;
const PER_PARENT = 4;
const RING_TWO = 24;

const node = (n, rows) => {
  const row = rows.get(n.other);
  return {
    id: n.other, name: n.name || row?.name || "Unknown researcher",
    institution: n.institution || row?.institution || null,
    // getNeighbours knows only the b-side far ends; a researchers row is the ONLY other proof of expansion.
    expanded: n.expanded === true || Boolean(row),
    joint_papers: n.joint_papers, probability: n.probability,
  };
};

/**
 * Everyone drawn on the orbit, in three round trips: the source's top 12, then the first six
 * ring-one nodes' neighbours, then ONE researchers lookup for expansion and missing institutions.
 * When `anchored`, the anchor itself takes a ring-one slot, so only 11 neighbours are kept and
 * ring two is grown from the neighbours, NEVER from the anchor — its next-best neighbours are
 * already ring one. A pair stored in both directions is counted once, so each fetch over-asks
 * and trims AFTER removing repeats.
 */
export async function loadOrbit(sourceId, anchored) {
  const seen = new Set([sourceId]);
  const first = (await getNeighbours(sourceId, RING_ONE * 2))
    .filter(n => !seen.has(n.other) && seen.add(n.other))
    .slice(0, anchored ? RING_ONE - 1 : RING_ONE);
  const placed = new Set([sourceId, ...first.map(n => n.other)]);

  const parents = first.slice(0, PARENTS);
  // A parent's strongest ties are mostly ring one and earlier parents' picks; asking for every
  // id that could already be placed plus four guarantees four fresh ones whenever they exist.
  const batches = await Promise.all(parents.map(p => getNeighbours(p.other, RING_ONE + 1 + RING_TWO + PER_PARENT)));
  // Parents claim in rank order so a shared collaborator sits under the STRONGER parent.
  const second = [];
  parents.forEach((p, i) => {
    let taken = 0;
    for (const n of batches[i]) {
      if (taken === PER_PARENT || second.length === RING_TWO) break;
      if (placed.has(n.other)) continue;
      placed.add(n.other);
      second.push({ ...n, parent: p.other });
      taken++;
    }
  });

  const rows = new Map((await getResearchersByIds([...placed])).map(r => [r.author_id, r]));
  return {
    source: rows.get(sourceId) || null,
    ring1: first.map(n => node(n, rows)),
    ring2: second.map(n => ({ ...node(n, rows), parent: n.parent })),
  };
}
