"""Run on the LAPTOP. Uses the desktop's LM Studio over Wi-Fi; saves results on the laptop.

Each agent picks a different Wikipedia page linked from a topic article, opens it in the
laptop's browser, reads its intro, and appends a row to results.csv (next to this file).

Run:   python3 laptop_agents.py                    (8 agents, topic "LeBron James")
       python3 laptop_agents.py 4 "Taylor Swift"
       TABS=0 python3 laptop_agents.py 2           (no browser tabs)
"""
import csv, json, os, random, ssl, sys, time, urllib.parse, urllib.request, webbrowser
from concurrent.futures import ThreadPoolExecutor, as_completed

# The desktop's address changes when it rejoins the Wi-Fi — run ipconfig there and update this.
DESKTOP = "http://192.168.150.183:41234"
MODEL = "qwen/qwen3.5-4b"
OUT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "results.csv")
TABS = os.environ.get("TABS", "1") != "0"
UA = {"User-Agent": "laptop-agents/1.0 (python-urllib)"}  # Wikipedia rejects requests with no UA

# python.org builds on macOS ship with NO CA bundle — without the system one every Wikipedia
# call fails with CERTIFICATE_VERIFY_FAILED.
TLS = ssl.create_default_context()
if os.path.exists("/etc/ssl/cert.pem"):
    TLS.load_verify_locations("/etc/ssl/cert.pem")
if sys.platform == "win32":
    # Python loads EXPIRED certs from the Windows store too, and OpenSSL then builds Wikipedia's
    # chain through one — every call fails with "certificate has expired". Trust ONLY live certs.
    TLS = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    for store in ("ROOT", "CA"):
        for der, enc, _ in ssl.enum_certificates(store):
            probe = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
            try:
                probe.load_verify_locations(cadata=der)
            except (ssl.SSLError, TypeError):  # non-X.509 store entries
                continue
            info = probe.get_ca_certs()
            if info and ssl.cert_time_to_seconds(info[0]["notAfter"]) > time.time():
                TLS.load_verify_locations(cadata=der)

SCHEMA = {"type": "json_schema", "json_schema": {"name": "row", "strict": True, "schema": {
    "type": "object", "required": ["relation", "summary"], "additionalProperties": False,
    "properties": {"relation": {"type": "string"}, "summary": {"type": "string"}}}}}


def get(url, body=None, timeout=180):
    headers = dict(UA, **({"Content-Type": "application/json"} if body else {}))
    req = urllib.request.Request(url, json.dumps(body).encode() if body else None, headers)
    with urllib.request.urlopen(req, timeout=timeout, context=TLS) as r:
        return json.load(r)


def linked_titles(topic):
    q = urllib.parse.urlencode({"action": "query", "format": "json", "redirects": 1, "titles": topic,
                                "prop": "links", "plnamespace": 0, "pllimit": "max"})
    page = next(iter(get("https://en.wikipedia.org/w/api.php?" + q, timeout=30)["query"]["pages"].values()))
    # ponytail: first 500 links only, follow plcontinue if the sample needs the whole article
    return [l["title"] for l in page.get("links", [])]


def agent(topic, title):
    page = get("https://en.wikipedia.org/api/rest_v1/page/summary/"
               + urllib.parse.quote(title.replace(" ", "_"), safe=""), timeout=30)
    url = page["content_urls"]["desktop"]["page"]
    if TABS:
        webbrowser.open_new_tab(url)
    reply = get(DESKTOP + "/v1/chat/completions", {
        "model": MODEL, "temperature": 0.2, "max_tokens": 2000, "response_format": SCHEMA,
        "messages": [
            {"role": "system", "content": "Use ONLY the text given. If the text does not say how the "
             "page relates to the topic, answer 'not stated'. Reply as JSON."},
            {"role": "user", "content": f"Topic: {topic}\nPage: {title}\nText: {page.get('extract', '')}\n\n"
             "Give 'relation' (how this page relates to the topic, a few words) and "
             "'summary' (one sentence about the page)."}]})
    # With a response_format, LM Studio puts this model's JSON in reasoning_content and leaves
    # content EMPTY — reading only content fails every agent.
    msg = reply["choices"][0]["message"]
    out = json.loads(msg.get("content") or msg.get("reasoning_content") or "")
    return [title, url, out["relation"], out["summary"]]


def main():
    n = int(sys.argv[1]) if len(sys.argv) > 1 else 8
    topic = sys.argv[2] if len(sys.argv) > 2 else "LeBron James"
    titles = linked_titles(topic)
    if not titles:
        sys.exit(f"No Wikipedia article (or no links) for {topic!r}")
    picks = random.sample(titles, min(n, len(titles)))
    new = not os.path.exists(OUT)
    with open(OUT, "a", newline="", encoding="utf-8") as f, ThreadPoolExecutor(len(picks)) as pool:
        w = csv.writer(f)
        if new:
            w.writerow(["title", "url", "relation", "summary"])
        for fut in as_completed({pool.submit(agent, topic, t): t for t in picks}):
            try:
                row = fut.result()
            except Exception as e:  # one bad page or timeout must not lose the other agents' rows
                print("FAILED:", e)
                continue
            w.writerow(row)
            f.flush()
            print(f"{row[0]}: {row[3]}")
    print("Saved to", OUT)


if __name__ == "__main__":
    main()
