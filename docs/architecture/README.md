# Prospect: system diagram

`prospect-architecture.mmd` is the project as one flow, in Mermaid, so it imports straight into Lucidchart
(File > Import > Mermaid, or paste into a Mermaid shape). Seven steps left to right, plus the two things every
step leans on: the map (crawled from OpenAlex, kept in Supabase) and the models (embedding and face recognition
on Modal, Claude or a local LLM).

1. **You** give a profile, a CV, a photo and three answers.
2. **Find people**: search agents over OpenAlex, and the LLM reads the finalists' homepages.
3. **Rank**: a fine-tuned embedding model scores fit to your goal and keeps the ten best.
4. **Connect**: the embedding places each person on the map, a co-author search finds the real hops, and a
   bidirectional path search routes from you to them.
5. **Faces**: each person's headshot is scraped, so a photo of you with them becomes a direct link.
6. **When to approach**: signals (new papers, openings, talks, students leaving, the season) become a verdict.
7. **Act**: an automation fires at the right moment and drafts your first message.

A rendered preview is in the workspace's `.context/architecture.png`.
