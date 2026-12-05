// node "app/r/[authorId]/rewind-check.mjs" — each case is a build_profiles.py rule that, broken, makes
// the rewound card disagree with the crawler's card for the same date.
import assert from "node:assert/strict";
import { rewind } from "./rewind.js";

const p = (paper_id, publication_date, extra = {}) => ({ paper_id, publication_date, year: Number(publication_date?.slice(0, 4)), ...extra });
const papers = [
  p("W1", "2018-12-31", { primary_topic: "A", venue: "V1" }),
  p("W2", "2016-12-31", { primary_topic: "B", venue: "V2" }), // exactly two years back: NOT in the last 2 years
  p("W3", "2017-03-01", { primary_topic: "B", venue: "V2" }),
  p("W4", "2013-12-31", { primary_topic: "C", venue: "V3" }), // exactly five years back: outside topics and venues
  p("W5", null, { year: 2018, primary_topic: "A" }),          // year only: dated Dec 31, so in at 2018-12-31
  p("W6", "2019-01-01", { primary_topic: "Z", venue: "Z" }),  // after the date: NEVER leaks in
  p("W1", "2018-12-31", { primary_topic: "A", venue: "V1" }), // the same paper twice counts once
  p("W7", "2014-06-01", { primary_topic: "D" }),
];

const r = rewind(papers, "2018-12-31");
assert.equal(r.papers, 6);
assert.equal(r.papers_last_2y, 3);                       // W1, W3, W5
assert.deepEqual(r.topics, ["A", "B", "D"]);             // A 2, B 2 (A seen first, newest first), D 1; C excluded
assert.deepEqual(r.venues, ["V2", "V1"]);                // V2 2, V1 1
assert.deepEqual(r.recent_papers.map(w => w.paper_id), ["W1", "W5", "W3", "W2", "W7"]);

const mid = rewind(papers, "2018-06-30");
assert.equal(mid.papers, 4);                             // W5 (year only) is left out mid-year
assert.ok(!mid.recent_papers.some(w => w.paper_id === "W5"));

console.log("rewind: all checks pass");
