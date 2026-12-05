/**
 * A researcher's card as of an earlier date, recomputed from their dated papers with the SAME rules
 * as build_profiles.py profile(). Change a rule there and here together, or the rewound card and
 * the crawler's card disagree on what a date means. Check: node "app/r/[authorId]/rewind-check.mjs".
 *
 * Only the fields the slim papers table can support are recomputed. Co-authors per paper needs
 * authorships, and institutions, role and signals need author positions, so the page keeps those
 * at today's values and labels them "as of today".
 */
export function rewind(papers, asOf) {
  const year = Number(asOf.slice(0, 4));
  // ISO date n years earlier, compared as text — the same shortcut as since() in build_profiles.py.
  const since = n => `${year - n}${asOf.slice(4)}`;

  const byId = new Map();
  for (const p of papers) {
    // A paper with only a year is dated Dec 31 — it can be wrongly left out, NEVER leak in.
    const date = p.publication_date || `${p.year || 9999}-12-31`;
    if (date <= asOf) byId.set(p.paper_id, { ...p, date });
  }
  // Newest first; the sort is stable, so equal dates keep input order (as Python's sorted does).
  const works = [...byId.values()].sort((a, b) => (a.date < b.date ? 1 : a.date > b.date ? -1 : 0));
  const last2 = works.filter(w => w.date > since(2));
  const last5 = works.filter(w => w.date > since(5));

  return {
    as_of: asOf,
    papers: works.length,
    papers_last_2y: last2.length,
    topics: top(last5.map(w => w.primary_topic), 3),
    venues: top(last5.map(w => w.venue), 2),
    recent_papers: works.slice(0, 5).map(w => ({ paper_id: w.paper_id, title: w.title, year: w.year, venue: w.venue })),
  };
}

/**
 * Counter.most_common(n) over non-empty values: ties keep first-seen order. Here that is newest
 * first; build_profiles.py sees works-file order, so on an exact tie the pick can differ.
 */
function top(values, n) {
  const counts = new Map();
  for (const v of values) if (v) counts.set(v, (counts.get(v) || 0) + 1);
  return [...counts].sort((a, b) => b[1] - a[1]).slice(0, n).map(([v]) => v);
}
