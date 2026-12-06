import Anthropic from "@anthropic-ai/sdk";
import { zodOutputFormat } from "@anthropic-ai/sdk/helpers/zod";
import { z } from "zod";

export const runtime = "nodejs";
export const maxDuration = 60;

/**
 * A talking point for every person on a route after the first, shown when their figure is hovered on the
 * matches page. Prospect's idea: your connections grow outward through common similarities. So each point is
 * about the connection itself: what ties this person to the one who introduces you (the joint paper, the
 * department, the course, the topics both work on), and what ties them to the next person, which is what
 * makes the next introduction natural. Facts only, all read from Supabase by the page.
 * Body: { me, people: [{ name, institution, works_on }], links: [{ link, both_work_on }] }; links[i] joins
 * people[i] and people[i + 1]. One Sonnet call per route; the page caches the answer.
 */
const Points = z.object({
  points: z.array(z.string().describe("A warm email opening in your own voice, starting \"Hi <first name>,\", under 60 words, no he/she/his/her.")),
});

const cache = (globalThis.__talkingPoints ||= new Map());
const clip = (s, n = 300) => String(s ?? "").slice(0, n);
const list = (xs, n) => (Array.isArray(xs) ? xs : []).slice(0, n).map(x => clip(x, 80)).join(", ");

export async function POST(req) {
  const body = await req.json().catch(() => null);
  const people = Array.isArray(body?.people) ? body.people.slice(0, 9) : [];
  const links = Array.isArray(body?.links) ? body.links.slice(0, people.length - 1) : [];
  if (people.length < 2 || links.length !== people.length - 1) return Response.json({ error: "people and links are required" }, { status: 400 });
  const key = JSON.stringify(body);
  if (cache.has(key)) return Response.json({ points: cache.get(key) });

  const llmKey = process.env.OPENROUTER_API_KEY || process.env.ANTHROPIC_API_KEY;
  if (!llmKey) return Response.json({ error: "OPENROUTER_API_KEY is not set" }, { status: 503 });

  const me = body.me || {}, n = people.length;
  const who = (p, i) => `${i}. ${clip(p.name, 80)}${p.institution ? ` (${clip(p.institution, 120)})` : ""}${p.works_on?.length ? `, works on ${list(p.works_on, 4)}` : ""}`;
  const route = people.map((p, i) => who(p, i) + (i < n - 1
    ? `\n   ${i} and ${i + 1}: ${clip(links[i].link)}${links[i].both_work_on?.length ? `; both work on ${list(links[i].both_work_on, 3)}` : ""}`
    : " (the target)")).join("\n");
  const prompt = [
    "Prospect helps people reach someone new through the people they already know. Its idea: your connections grow outward "
    + "through common similarities. Every introduction on a route works because two people already share something real.",
    `You are ${clip(me.name, 80) || "a researcher"}, ${clip(me.stage, 80) || "a researcher"} at ${clip(me.institution, 120) || "a university"}, `
    + `working on ${list(me.works_on, 6) || "related questions"}. Your goal: ${clip(me.goal) || "a conversation about shared research"}.`
    + (me.knows_first ? ` You already know ${clip(people[0].name, 80)}, who starts the route.` : ""),
    `The route, person by person, with what joins each pair (facts from the data):\n${route}`,
    `Write ${n - 1} warm introductions, one for each of persons 1 to ${n - 1}, in order. Each is the opening of an email you `
    + "send that person after the person before them on the route puts you in touch, written in your own voice (first person, "
    + "\"I\"), ready to paste. The page already shows the facts of each link (paper titles, counts, years, departments), so do not "
    + "recite them: use them only to make the note feel personal.",
    me.knows_first
      ? `- Person 1 is reached through ${clip(people[0].name, 80)}, whom you already know.`
      : "- Person 1 already knows you: the first link is between you and them directly, with no one in between. Their note is a "
        + "warm reconnection with someone you have worked with: refer to what you did together in plain words, then make the ask.",
    "- Everyone else: open warmly through the mutual connection. You are writing because of the person before them; say in plain "
    + "words what those two work on together that made you think of this person (the kind of work, not the paper title). Name the "
    + "connection once; do not repeat names.",
    "- Then one line on why your own work fits theirs. For everyone but the target, close by asking, lightly, whether they would be "
    + "open to connecting you with the next person on the route, named. For the target, close by asking for a short conversation.",
    "Rules: start with \"Hi <first name>,\". Refer to others by name only: never he, she, him, her, his or hers. Never claim the "
    + "introducer said or suggested anything, and never invent papers, meetings, roles or relationships. A course or same-problem "
    + "link is an inference, so word it as likely. Sound like a person, not a summary: no flattery, no exclamation marks, "
    + "no sign-off. Two or three sentences, under 60 words.",
  ].join("\n\n");

  try {
    const client = new Anthropic({ baseURL: "https://openrouter.ai/api", apiKey: llmKey });
    const res = await client.messages.parse({
      model: "anthropic/claude-sonnet-5.5",
      max_tokens: 2000,
      output_config: { effort: "low", format: zodOutputFormat(Points) },
      messages: [{ role: "user", content: prompt }],
    });
    const points = res.parsed_output?.points;
    if (!points?.length) return Response.json({ error: "The model did not return talking points." }, { status: 502 });
    const out = people.slice(1).map((_, i) => points[i] || null);
    if (cache.size > 500) cache.clear();
    cache.set(key, out);
    return Response.json({ points: out, usage: { input: res.usage?.input_tokens, output: res.usage?.output_tokens } });
  } catch (e) {
    console.error("talking-points", e);
    return Response.json({ error: "Talking points are unavailable right now." }, { status: 502 });
  }
}
