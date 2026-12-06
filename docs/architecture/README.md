# Prospect: system diagram

`prospect-architecture.mmd` imports straight into Lucidchart (File > Import > Mermaid, or paste into a Mermaid
shape). Two halves.

**Always running: the scrapers that backfill the research map.** The graph crawler walks outward from seed
researchers two hops, collecting every paper and co-author, department colleagues, lab groups, and who supervised
whom (inferred from authorship). The homepage reader finds each person's page and reads title, lab, students,
open positions, upcoming talks and whether they are still active. The headshot scraper takes one clear face per
person from faculty pages, falling back to page search and Wikidata. The embedding backfill embeds every
researcher once with the fine-tuned matcher model. All of it lands in the map: Postgres with pgvector, every
link carrying a probability that an introduction through it holds.

**When you sign up: the pipeline, one run per user.** You give a profile, a CV, a photo and three answers. Search
agents comb publication records for your field and the LLM reads the finalists' pages. The matcher model ranks
fit to your goal and keeps ten. Each is placed on the map by embedding, their real co-author hops are found, and
a route from you to them is searched. Their headshots join the map, so a photo of you together becomes a direct
link. Signals, new papers, openings, talks, students leaving, the season, become a verdict on when to approach,
and an automation fires at that moment and drafts your first message.

A rendered preview is in the workspace's `.context/architecture.png`.
