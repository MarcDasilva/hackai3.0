"""Offline checks for scrape.py's parsing and matching. Run: python test_scrape.py"""
from scrape import Page, people_links, pick_urls, same_person

# A wrong match writes a lab link between two strangers into the graph.
assert same_person("Geoffrey Hinton", "G. Hinton") and same_person("José García", "Jose Garcia")
assert not same_person("Geoffrey Hinton", "Gary Hinton") and not same_person("Li Wei", "Li Chen")

# Aggregators are NEVER fetched; the researcher's own university outranks another one.
urls = ["https://en.wikipedia.org/wiki/X", "https://www.mit.edu/~x", "https://uwaterloo.ca/scholar/x", "https://www.linkedin.com/in/x"]
assert pick_urls(urls, "University of Waterloo") == ["https://uwaterloo.ca/scholar/x", "https://www.mit.edu/~x"]

# The second hop stays on the SAME site — following an off-site "team" link would crawl the open web.
p = Page(); p.feed('<a href="/lab/people">Our team</a><a href="https://other.org/people">People</a><a href="/news">News</a><script>x</script>Hi')
assert people_links("https://a.edu/~x", p.links) == ["https://a.edu/lab/people"] and p.parts[-1] == "Hi"

print("all scrape checks passed")
