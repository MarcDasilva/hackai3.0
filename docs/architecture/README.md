# Prospect: system diagram

`prospect-architecture.mmd` is the whole project on one page, written in Mermaid so it imports straight into
Lucidchart (File > Import > Mermaid, or paste the file into a Mermaid shape). Lucidchart keeps every box, group
and labelled arrow as a native shape; move the groups around once and the layout is yours.

## How to read it

Seven numbered groups, top to bottom in the order one run happens:

1. **The user** in the Next.js app: Welcome (profile, CV, own photo, three questions), Matches (the ten best fits
   as figures, the 3D route map, the verdict, the automation, the photo link), Prospects, and the atlas pages.
2. **Next.js server routes**: `/api/candidate` has Claude read the CV into a researcher-shaped profile;
   `/api/research` spawns the pipeline and streams its events back to the page.
3. **The pipeline**, Python and LangGraph, one run per user, four stages that hand off through the database:
   `graph.py` finds people, `connect.py` makes links, `headshots.py` collects faces, `prospect.py` decides when
   to approach and fires automations.
4. **Outside sources**: OpenAlex for authors and works; homepages fetched with browser headers and a reader proxy
   when a site blocks us; DuckDuckGo to find a faculty page from a name; Wikidata as the last-resort portrait;
   and the LLM, Claude Sonnet through OpenRouter with Exa web search, or a local Qwen through LM Studio.
5. **Models on Modal**: the matcher embedding (bge-base fine-tuned on researcher-to-goal pairs, 768-d, with the
   same weights as a local fallback), the face model (InsightFace buffalo_l), and the face service that turns a
   group photo into a user link and a `photo` hop.
6. **Supabase**: the map (researchers, papers, edges, the search copy of edges), the per-user tables, the face
   tables and buckets, and the SQL functions that do the hard work next to the data: `find_path` is a
   bidirectional best-first search whose cost is the summed `-ln p` plus a per-hop penalty; `hop_probability`
   turns an edge into a chance (recent co-author 1.0, same department 0.9, photo = the face similarity).
7. **The crawler**, a separate repo on the Windows desktop: a resumable OpenAlex queue crawl from seeds to depth
   two, `build_edges` with the co-author weight and inferred supervision, then upload and `refresh_path_edges()`.

## The technical complexities, in one line each

- **Finding people is search, not a database lookup**: query planning by the LLM, parallel search agents over
  OpenAlex, an embedding shortlist, profiles rebuilt from works, a rank by the matcher model, then a web read per
  finalist.
- **Linking an off-map person to the map**: the embedding says where on the map they belong; one OpenAlex call
  gives their co-authors; a beam search expands off-map co-authors toward that target; real hops are written and
  the bidirectional search routes from the user.
- **Routing favours chains that hold**: fewest hops lost to probability product with a hop penalty.
- **Faces are scraped where links are made**: the same run reads the person's pages, falls back to page search
  and Wikidata, upscales small portraits once, and stores one clear face per candidate and connector hop.
- **A photo is evidence**: the face service matches every face against the gallery, writes the link and a hop
  with the match similarity as its probability, and the route re-searches.
- **Prospecting is the pipeline's last word**: graph signals from SQL, web signals from the same homepage read,
  OpenAlex for new works and citations, a verdict shared number-for-number with the page, and automations that
  fire and draft the first message.

A rendered preview is in the workspace's `.context/architecture.png`.
