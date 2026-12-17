#!/usr/bin/env python3
"""Practical AI Today - static site builder.

Reads trusted AI news RSS feeds, asks the free Gemini API to write an
original "what's new and how to use it" article for each new story, keeps
everything in articles.json, and renders a static site into _site/.

Standard library only. The Gemini key is read ONLY from the environment
variable GEMINI_API_KEY (set as a GitHub Actions secret). Without a key the
site is still built from the articles already stored.
"""
import datetime as dt
import hashlib
import html
import json
import os
import re
import shutil
import signal
import sys
import time
import urllib.request
import xml.etree.ElementTree as ET
from html.parser import HTMLParser

# ---------------------------------------------------------------- settings
SITE_NAME = "Practical AI Today"
SITE_TAGLINE = "What's new in AI, and how to actually use it."
SITE_URL = os.environ.get("SITE_URL", "").rstrip("/")
CONTACT_EMAIL = os.environ.get("CONTACT_EMAIL", "")
ADSENSE_CLIENT = os.environ.get("ADSENSE_CLIENT", "")  # e.g. ca-pub-123..., empty until approved
MAX_NEW_PER_RUN = int(os.environ.get("MAX_NEW_PER_RUN", "4"))
MAX_AGE_DAYS = 4
TIME_BUDGET = int(os.environ.get("TIME_BUDGET", "540"))  # seconds of news work per run
START = time.time()
GEMINI_MODELS = [m for m in os.environ.get("GEMINI_MODEL", "gemini-flash-latest,gemini-2.5-flash").split(",") if m]
CATEGORIES = ["News", "Tools", "Tutorials", "Research", "Business"]

FEEDS = [
    ("OpenAI", "https://openai.com/news/rss.xml"),
    ("Google AI Blog", "https://blog.google/technology/ai/rss/"),
    ("Hugging Face", "https://huggingface.co/blog/feed.xml"),
    ("Ars Technica", "https://arstechnica.com/ai/feed/"),
    ("TechCrunch", "https://techcrunch.com/category/artificial-intelligence/feed/"),
    ("The Verge", "https://www.theverge.com/rss/ai-artificial-intelligence/index.xml"),
    ("VentureBeat", "https://venturebeat.com/category/ai/feed/"),
]

ROOT = os.path.dirname(os.path.abspath(__file__))
DATA_FILE = os.path.join(ROOT, "articles.json")
OUT = os.path.join(ROOT, "_site")
UA = "Mozilla/5.0 (compatible; PracticalAITodayBot/1.0)"


class ItemTimeout(BaseException):
    pass


def _alarm(signum, frame):
    raise ItemTimeout()


def save_articles(articles):
    with open(DATA_FILE, "w", encoding="utf-8") as f:
        json.dump(sorted(articles, key=lambda a: a["published"], reverse=True), f, ensure_ascii=False, indent=1)


def log(*a):
    print(*a, file=sys.stderr, flush=True)


def fetch(url, timeout=25, data=None, headers=None):
    h = {"User-Agent": UA}
    h.update(headers or {})
    req = urllib.request.Request(url, data=data, headers=h)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read()


# ---------------------------------------------------------------- feeds
def text_of(el, *names):
    for n in names:
        found = el.find(n)
        if found is not None:
            if found.text and found.text.strip():
                return found.text.strip()
            if found.get("href"):
                return found.get("href")
    return ""


def parse_date(s):
    if not s:
        return None
    from email.utils import parsedate_to_datetime
    try:
        d = parsedate_to_datetime(s)
    except Exception:
        try:
            d = dt.datetime.fromisoformat(s.replace("Z", "+00:00"))
        except Exception:
            return None
    if d.tzinfo is None:
        d = d.replace(tzinfo=dt.timezone.utc)
    return d


def strip_tags(s):
    s = re.sub(r"(?is)<(script|style).*?</\1>", " ", s or "")
    s = re.sub(r"<[^>]+>", " ", s)
    return re.sub(r"\s+", " ", html.unescape(s)).strip()


def read_feeds():
    atom = "{http://www.w3.org/2005/Atom}"
    items = []
    for name, url in FEEDS:
        try:
            root = ET.fromstring(fetch(url))
        except Exception as e:
            log("feed failed:", name, e)
            continue
        nodes = root.findall(".//item") or root.findall(f".//{atom}entry")
        for n in nodes[:15]:
            title = text_of(n, "title", f"{atom}title")
            link = text_of(n, "link", f"{atom}link")
            summary = text_of(n, "description", f"{atom}summary", f"{atom}content")
            date = parse_date(text_of(n, "pubDate", f"{atom}published", f"{atom}updated"))
            if title and link.startswith("http"):
                items.append({"source": name, "title": strip_tags(title), "link": link,
                              "summary": strip_tags(summary)[:1500], "date": date})
    return items


class TextGrab(HTMLParser):
    def __init__(self):
        super().__init__()
        self.skip = 0
        self.parts = []

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style", "nav", "header", "footer", "aside", "noscript", "svg"):
            self.skip += 1

    def handle_endtag(self, tag):
        if tag in ("script", "style", "nav", "header", "footer", "aside", "noscript", "svg") and self.skip:
            self.skip -= 1

    def handle_data(self, data):
        if not self.skip and data.strip():
            self.parts.append(data.strip())


def source_text(url):
    try:
        raw = fetch(url, timeout=20).decode("utf-8", "replace")
    except Exception:
        return ""
    g = TextGrab()
    try:
        g.feed(raw)
    except Exception:
        pass
    text = " ".join(p for p in g.parts if len(p) > 40)
    return text[:7000]


# ---------------------------------------------------------------- gemini
PROMPT = """You are the editor of "{site}", an English website that explains new AI
developments and shows readers how to use them in practice.

Write an ORIGINAL article (do not copy sentences from the source) based only on the
facts in the source material below. Never invent numbers, quotes, prices, dates or
features that are not in the source. If something is unknown, say so plainly.

Audience: curious professionals and creators, not engineers. Clear, friendly,
practical, no hype.

Structure of article_html (use only <p>, <h2>, <h3>, <ul>, <ol>, <li>, <strong>, <em>, <code>, <blockquote>):
1. A short intro paragraph: what happened and why it matters.
2. <h2>What's new</h2> - the key facts.
3. <h2>How to use it</h2> - concrete, numbered steps or ideas a reader can try today.
   If it cannot be used yet, explain how to prepare or what to watch for.
4. <h2>Who it's for</h2> - who benefits and any limits or costs mentioned in the source.
5. <h2>The bottom line</h2> - one short paragraph.
Length: 450 to 750 words. Do not include links, images, the title, or a sources section.

Return JSON only with these keys:
"relevant": true if the story is really about AI or an AI tool, else false,
"title": SEO-friendly headline under 70 characters, not clickbait,
"meta_description": 140-160 characters,
"category": one of {cats},
"tags": 3 to 5 short lowercase tags,
"key_takeaways": 3 short bullet strings,
"article_html": the article.

SOURCE ({source})
Title: {title}
Summary: {summary}
Page text: {page}
"""


def gemini(prompt, key):
    body = json.dumps({
        "contents": [{"parts": [{"text": prompt}]}],
        "generationConfig": {"temperature": 0.6, "responseMimeType": "application/json"},
    }).encode()
    last = None
    for model in GEMINI_MODELS:
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
        for attempt in range(2):
            try:
                raw = fetch(url, timeout=90, data=body, headers={
                    "Content-Type": "application/json", "x-goog-api-key": key})
                data = json.loads(raw)
                text = data["candidates"][0]["content"]["parts"][0]["text"]
                text = re.sub(r"^```(?:json)?|```$", "", text.strip()).strip()
                return json.loads(text)
            except urllib.error.HTTPError as e:
                last = f"{model}: HTTP {e.code}"
                log("gemini error", last)
                if e.code in (400, 404, 500, 503):
                    time.sleep(5)
                    break  # try the next model
                time.sleep(15)
            except Exception as e:
                last = f"{model}: {e}"
                log("gemini error", last)
                time.sleep(5)
    raise RuntimeError(last or "gemini failed")


# ---------------------------------------------------------------- sanitize
ALLOWED = {"p", "h2", "h3", "ul", "ol", "li", "strong", "em", "code", "blockquote", "b", "i", "br"}


class Sanitizer(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.out = []
        self.skip = 0

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style", "iframe"):
            self.skip += 1
        elif tag in ALLOWED and not self.skip:
            self.out.append(f"<{tag}>")

    def handle_endtag(self, tag):
        if tag in ("script", "style", "iframe"):
            self.skip = max(0, self.skip - 1)
        elif tag in ALLOWED and tag != "br" and not self.skip:
            self.out.append(f"</{tag}>")

    def handle_data(self, data):
        if not self.skip:
            self.out.append(html.escape(data, quote=False))


def sanitize(fragment):
    s = Sanitizer()
    s.feed(fragment or "")
    s.close()
    return "".join(s.out)


def slugify(t):
    s = re.sub(r"[^a-z0-9]+", "-", t.lower()).strip("-")
    return s[:70].rstrip("-") or "article"


# ---------------------------------------------------------------- update data
def load_articles():
    if os.path.exists(DATA_FILE):
        with open(DATA_FILE, encoding="utf-8") as f:
            return json.load(f)
    return []


def norm_title(t):
    return " ".join(sorted(set(re.findall(r"[a-z0-9]{4,}", t.lower()))))


def similar(a, b):
    x, y = set(a.split()), set(b.split())
    return bool(x and y) and len(x & y) / max(1, min(len(x), len(y))) >= 0.6


def add_new_articles(articles):
    key = os.environ.get("GEMINI_API_KEY", "").strip()
    if not key:
        log("GEMINI_API_KEY not set: building site from stored articles only.")
        return 0
    seen_ids = {a["id"] for a in articles}
    seen_titles = [norm_title(a.get("source_title", "")) for a in articles]
    used_slugs = {a["slug"] for a in articles}
    now = dt.datetime.now(dt.timezone.utc)
    items = [i for i in read_feeds() if i["date"] and (now - i["date"]).days <= MAX_AGE_DAYS]
    items.sort(key=lambda i: i["date"], reverse=True)
    added = 0
    for it in items:
        if added >= MAX_NEW_PER_RUN or time.time() - START > TIME_BUDGET:
            break
        iid = hashlib.sha1(it["link"].encode()).hexdigest()[:16]
        nt = norm_title(it["title"])
        if iid in seen_ids or any(similar(nt, s) for s in seen_titles):
            continue
        seen_ids.add(iid)
        seen_titles.append(nt)
        signal.signal(signal.SIGALRM, _alarm)
        signal.alarm(170)  # hard limit per story, so one slow site or API call can't stall the run
        try:
            if add_one(it, iid, key, articles, used_slugs, now):
                added += 1
                save_articles(articles)
                time.sleep(8)  # stay well inside the free-tier rate limit
        except ItemTimeout:
            log("skip (timed out):", it["title"])
        except RuntimeError as e:
            if "HTTP 429" in str(e):
                break
        finally:
            signal.alarm(0)
    return added


def add_one(it, iid, key, articles, used_slugs, now):
        page = source_text(it["link"])
        if len(page) < 400 and len(it["summary"]) < 200:
            log("skip (too little source text):", it["title"])
            return False
        prompt = PROMPT.format(site=SITE_NAME, cats=", ".join(CATEGORIES), source=it["source"],
                               title=it["title"], summary=it["summary"], page=page)
        try:
            res = gemini(prompt, key)
        except Exception as e:
            log("skip (gemini):", it["title"], e)
            if "HTTP 429" in str(e):
                raise RuntimeError("HTTP 429")
            return False
        body = sanitize(res.get("article_html", ""))
        if not res.get("relevant") or len(strip_tags(body).split()) < 250:
            log("skip (not relevant / too short):", it["title"])
            return False
        title = strip_tags(res.get("title") or it["title"])[:110]
        slug = slugify(title)
        base, n = slug, 2
        while slug in used_slugs:
            slug, n = f"{base}-{n}", n + 1
        used_slugs.add(slug)
        cat = res.get("category") if res.get("category") in CATEGORIES else "News"
        articles.append({
            "id": iid, "slug": slug, "title": title,
            "meta": strip_tags(res.get("meta_description", ""))[:170],
            "category": cat,
            "tags": [strip_tags(t)[:30] for t in (res.get("tags") or [])][:5],
            "takeaways": [strip_tags(t)[:200] for t in (res.get("key_takeaways") or [])][:4],
            "body": body,
            "source_title": it["title"], "source_url": it["link"], "source_name": it["source"],
            "published": now.replace(microsecond=0).isoformat(),
        })
        log("added:", title)
        return True


# ---------------------------------------------------------------- rendering
COLORS = {"News": ("#2563eb", "#7c3aed"), "Tools": ("#059669", "#0ea5e9"),
          "Tutorials": ("#d97706", "#dc2626"), "Research": ("#7c3aed", "#db2777"),
          "Business": ("#0f766e", "#334155")}
E = html.escape


def hero_svg(a):
    c1, c2 = COLORS.get(a["category"], COLORS["News"])
    words, lines, cur = a["title"].split(), [], ""
    for w in words:
        if len(cur) + len(w) + 1 > 30:
            lines.append(cur)
            cur = w
        else:
            cur = f"{cur} {w}".strip()
    lines.append(cur)
    lines = lines[:4]
    y0 = 330 - (len(lines) - 1) * 34
    tspans = "".join(f'<text x="80" y="{y0 + i * 68}" font-size="54" font-weight="700" fill="#fff" '
                     f'font-family="Segoe UI,Arial,sans-serif">{E(l)}</text>' for i, l in enumerate(lines))
    return (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 1200 630" width="1200" height="630">'
            f'<defs><linearGradient id="g" x1="0" y1="0" x2="1" y2="1"><stop offset="0" stop-color="{c1}"/>'
            f'<stop offset="1" stop-color="{c2}"/></linearGradient></defs>'
            f'<rect width="1200" height="630" fill="url(#g)"/>'
            f'<circle cx="1050" cy="120" r="220" fill="#fff" opacity=".07"/>'
            f'<circle cx="1120" cy="560" r="160" fill="#fff" opacity=".06"/>'
            f'<text x="80" y="110" font-size="28" fill="#fff" opacity=".9" letter-spacing="3" '
            f'font-family="Segoe UI,Arial,sans-serif">{E(a["category"].upper())}</text>{tspans}'
            f'<text x="80" y="570" font-size="26" fill="#fff" opacity=".85" '
            f'font-family="Segoe UI,Arial,sans-serif">{E(SITE_NAME)}</text></svg>')


def ad_slot(name):
    if ADSENSE_CLIENT:
        return (f'<div class="ad"><ins class="adsbygoogle" style="display:block" data-ad-client="{E(ADSENSE_CLIENT)}" '
                f'data-ad-format="auto" data-full-width-responsive="true"></ins>'
                f'<script>(adsbygoogle=window.adsbygoogle||[]).push({{}});</script></div>')
    return f'<!-- ad slot: {name} -->'


def page(title, desc, body, root, path, extra_head=""):
    canonical = f"{SITE_URL}/{path}" if SITE_URL else ""
    ads = (f'<script async src="https://pagead2.googlesyndication.com/pagead/js/adsbygoogle.js?client={E(ADSENSE_CLIENT)}" '
           f'crossorigin="anonymous"></script>') if ADSENSE_CLIENT else ""
    nav = "".join(f'<a href="{root}category/{c.lower()}.html">{c}</a>' for c in CATEGORIES)
    year = dt.date.today().year
    return f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{E(title)}</title>
<meta name="description" content="{E(desc)}">
{f'<link rel="canonical" href="{E(canonical)}">' if canonical else ''}
<meta property="og:title" content="{E(title)}">
<meta property="og:description" content="{E(desc)}">
<meta property="og:site_name" content="{E(SITE_NAME)}">
<link rel="stylesheet" href="{root}style.css">
<link rel="alternate" type="application/rss+xml" title="{E(SITE_NAME)}" href="{root}feed.xml">
{extra_head}{ads}
</head>
<body>
<header class="top"><div class="wrap">
<a class="brand" href="{root}index.html">{E(SITE_NAME)}</a>
<nav>{nav}</nav>
</div></header>
<main class="wrap">
{body}
</main>
<footer><div class="wrap">
<p><strong>{E(SITE_NAME)}</strong> &middot; {E(SITE_TAGLINE)}</p>
<p><a href="{root}about.html">About</a> &middot; <a href="{root}contact.html">Contact</a> &middot;
<a href="{root}privacy.html">Privacy Policy</a> &middot; <a href="{root}terms.html">Terms of Use</a> &middot;
<a href="{root}feed.xml">RSS</a></p>
<p class="muted">&copy; 2026 Khader Hammad. All rights reserved. Articles are written with AI assistance and link to their original sources.</p>
</div></footer>
</body>
</html>
"""


def fmt_date(iso):
    try:
        return dt.datetime.fromisoformat(iso).strftime("%B %d, %Y")
    except Exception:
        return ""


def card(a, root, big=False):
    cls = "card big" if big else "card"
    return (f'<article class="{cls}"><a href="{root}articles/{a["slug"]}.html">'
            f'<img src="{root}images/{a["slug"]}.svg" alt="{E(a["title"])}" loading="lazy" width="1200" height="630">'
            f'</a><div class="card-body"><span class="tag">{E(a["category"])}</span>'
            f'<h{2 if big else 3}><a href="{root}articles/{a["slug"]}.html">{E(a["title"])}</a></h{2 if big else 3}>'
            f'<p>{E(a["meta"])}</p><time>{fmt_date(a["published"])}</time></div></article>')


def write(rel, content):
    p = os.path.join(OUT, rel)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, "w", encoding="utf-8") as f:
        f.write(content)


def render_article(a, articles):
    root = "../"
    related = [x for x in articles if x["category"] == a["category"] and x["slug"] != a["slug"]][:3]
    take = "".join(f"<li>{E(t)}</li>" for t in a.get("takeaways", []))
    tags = " ".join(f'<span class="chip">{E(t)}</span>' for t in a.get("tags", []))
    ld = json.dumps({
        "@context": "https://schema.org", "@type": "NewsArticle", "headline": a["title"],
        "description": a["meta"], "datePublished": a["published"], "dateModified": a["published"],
        "image": [f"{SITE_URL}/images/{a['slug']}.svg"] if SITE_URL else [],
        "publisher": {"@type": "Organization", "name": SITE_NAME},
        "author": {"@type": "Organization", "name": f"{SITE_NAME} Editorial"},
        "mainEntityOfPage": f"{SITE_URL}/articles/{a['slug']}.html" if SITE_URL else "",
    }).replace("</", "<\\/")
    body = f"""<article class="post">
<p class="crumbs"><a href="{root}index.html">Home</a> &rsaquo; <a href="{root}category/{a['category'].lower()}.html">{E(a['category'])}</a></p>
<h1>{E(a['title'])}</h1>
<p class="byline">{E(SITE_NAME)} Editorial &middot; <time datetime="{E(a['published'])}">{fmt_date(a['published'])}</time></p>
<img class="hero" src="{root}images/{a['slug']}.svg" alt="{E(a['title'])}" width="1200" height="630">
{f'<div class="takeaways"><h2>Key takeaways</h2><ul>{take}</ul></div>' if take else ''}
{ad_slot('article-top')}
<div class="content">{a['body']}</div>
{ad_slot('article-bottom')}
<div class="source"><strong>Source:</strong> <a href="{E(a['source_url'])}" rel="nofollow noopener" target="_blank">{E(a['source_title'])}</a> ({E(a['source_name'])})</div>
<p>{tags}</p>
</article>
{'<section><h2>Related</h2><div class="grid">' + ''.join(card(r, root) for r in related) + '</div></section>' if related else ''}"""
    write(f"articles/{a['slug']}.html",
          page(f"{a['title']} | {SITE_NAME}", a["meta"], body, root, f"articles/{a['slug']}.html",
               f'<script type="application/ld+json">{ld}</script>\n'))
    write(f"images/{a['slug']}.svg", hero_svg(a))


def render_home(articles):
    root = ""
    if not articles:
        body = (f'<section class="intro"><h1>{E(SITE_NAME)}</h1><p>{E(SITE_TAGLINE)}</p>'
                f'<p>Our first practical AI guides are on the way. Check back soon.</p></section>')
    else:
        lead, rest = articles[0], articles[1:]
        sections = ""
        for c in CATEGORIES:
            items = [a for a in rest if a["category"] == c][:6]
            if items:
                sections += (f'<section><h2 class="sec"><a href="category/{c.lower()}.html">{c}</a></h2>'
                             f'<div class="grid">{"".join(card(a, root) for a in items)}</div></section>')
        latest = "".join(card(a, root) for a in rest[:6])
        body = (f'<section class="lead">{card(lead, root, big=True)}</section>{ad_slot("home-top")}'
                f'{"<section><h2 class=sec>Latest</h2><div class=grid>" + latest + "</div></section>" if latest else ""}'
                f'{sections}')
    write("index.html", page(f"{SITE_NAME} - {SITE_TAGLINE}", SITE_TAGLINE, body, root, ""))


def render_categories(articles):
    root = "../"
    for c in CATEGORIES:
        items = [a for a in articles if a["category"] == c]
        grid = "".join(card(a, root) for a in items) or "<p>No articles in this section yet.</p>"
        body = f'<h1>{c}</h1>{ad_slot("category-top")}<div class="grid">{grid}</div>'
        write(f"category/{c.lower()}.html",
              page(f"{c} | {SITE_NAME}", f"The latest {c.lower()} from {SITE_NAME}.", body, root,
                   f"category/{c.lower()}.html"))


STATIC = {
    "about": ("About", f"""<h1>About {E(SITE_NAME)}</h1>
<p>{E(SITE_NAME)} follows new developments in artificial intelligence and turns them into practical,
plain-English guides. Every article answers two questions: <strong>what is new</strong>, and
<strong>how can you actually use it</strong>.</p>
<h2>How we work</h2>
<p>We monitor announcements from AI companies, research labs and established technology publications.
Each story is summarised and explained with the help of AI writing tools, then published with a clear link
to the original source so you can check the facts yourself. We do not copy other publications' text or images;
our illustrations are generated for this site.</p>
<h2>Corrections</h2>
<p>If you spot a mistake, please tell us through the <a href="contact.html">contact page</a> and we will fix it.</p>"""),
    "contact": ("Contact", None),
    "privacy": ("Privacy Policy", f"""<h1>Privacy Policy</h1>
<p>Last updated: {dt.date.today().strftime('%B %d, %Y')}</p>
<p>This policy explains what information {E(SITE_NAME)} ("we") collects when you visit this website and how it is used.</p>
<h2>Information we collect</h2>
<p>We do not ask you to create an account and we do not collect personal information directly. Our hosting provider
may keep standard server logs (such as IP address, browser type and pages visited) for security and reliability.</p>
<h2>Cookies and advertising</h2>
<p>We may show ads served by Google AdSense. Third-party vendors, including Google, use cookies to serve ads based on
your prior visits to this website or other websites. Google's use of advertising cookies enables it and its partners
to serve ads to you based on your visits to this and/or other sites on the Internet.</p>
<p>You may opt out of personalised advertising by visiting
<a href="https://www.google.com/settings/ads" rel="nofollow">Google Ads Settings</a>, or opt out of some third-party
vendors' use of cookies for personalised advertising at
<a href="https://www.aboutads.info/choices/" rel="nofollow">www.aboutads.info</a>.
For more details see <a href="https://policies.google.com/technologies/ads" rel="nofollow">how Google uses information from sites that use its services</a>.</p>
<h2>Analytics</h2>
<p>We may use privacy-friendly analytics to understand which articles are useful. This data is aggregated.</p>
<h2>External links</h2>
<p>Our articles link to original sources. We are not responsible for the privacy practices of other websites.</p>
<h2>Children</h2>
<p>This website is not directed at children under 13 and we do not knowingly collect their information.</p>
<h2>Changes</h2>
<p>We may update this policy from time to time. The date above shows the latest version.</p>
<h2>Contact</h2>
<p>Questions about this policy can be sent through our <a href="contact.html">contact page</a>.</p>"""),
    "terms": ("Terms of Use", f"""<h1>Terms of Use</h1>
<p>Last updated: {dt.date.today().strftime('%B %d, %Y')}</p>
<p>By using {E(SITE_NAME)} you agree to these terms.</p>
<h2>Information only</h2>
<p>Our content is for general information. It is written with the help of AI tools and may contain errors.
Always check the original source linked in each article before relying on any detail, and do not treat our
content as professional, legal or financial advice.</p>
<h2>Third-party products</h2>
<p>We describe products and services made by other companies. Names and trademarks belong to their owners.
Availability, prices and features can change at any time.</p>
<h2>Copyright</h2>
<p>&copy; 2026 Khader Hammad. All rights reserved. The articles, design and code of this website are protected by copyright.
You may share links to our articles. You may not copy, republish, modify or reuse our articles, design or code, in whole or in part,
without prior written permission.</p>
<h2>Liability</h2>
<p>The website is provided "as is" without warranties of any kind. We are not liable for any loss arising from
the use of this website.</p>
<h2>Changes</h2>
<p>We may update these terms at any time. Continued use of the site means you accept the updated terms.</p>"""),
}


def render_static():
    for slug, (title, body) in STATIC.items():
        if slug == "contact":
            how = (f'<p>Email us at <a href="mailto:{E(CONTACT_EMAIL)}">{E(CONTACT_EMAIL)}</a>.</p>'
                   if CONTACT_EMAIL else '<p>Our contact email will be published here shortly.</p>')
            body = (f'<h1>Contact</h1><p>Questions, corrections or partnership ideas? We read every message.</p>{how}'
                    f'<p>For corrections, please include the article link and what should be changed.</p>')
        write(f"{slug}.html", page(f"{title} | {SITE_NAME}", f"{title} - {SITE_NAME}",
                                   f'<article class="post static">{body}</article>', "", f"{slug}.html"))


def render_feeds(articles):
    base = SITE_URL or ""
    urls = ["", "about.html", "contact.html", "privacy.html", "terms.html"]
    urls += [f"category/{c.lower()}.html" for c in CATEGORIES]
    sm = ['<?xml version="1.0" encoding="UTF-8"?>',
          '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">']
    for u in urls:
        sm.append(f"<url><loc>{E(base)}/{u}</loc></url>")
    for a in articles:
        sm.append(f"<url><loc>{E(base)}/articles/{a['slug']}.html</loc><lastmod>{a['published'][:10]}</lastmod></url>")
    sm.append("</urlset>")
    write("sitemap.xml", "\n".join(sm))
    write("robots.txt", f"User-agent: *\nAllow: /\nSitemap: {base}/sitemap.xml\n")
    items = "".join(
        f"<item><title>{E(a['title'])}</title><link>{E(base)}/articles/{a['slug']}.html</link>"
        f"<guid>{E(base)}/articles/{a['slug']}.html</guid><description>{E(a['meta'])}</description>"
        f"<pubDate>{dt.datetime.fromisoformat(a['published']).strftime('%a, %d %b %Y %H:%M:%S +0000')}</pubDate></item>"
        for a in articles[:30])
    write("feed.xml", f'<?xml version="1.0" encoding="UTF-8"?><rss version="2.0"><channel>'
                      f"<title>{E(SITE_NAME)}</title><link>{E(base)}/</link><description>{E(SITE_TAGLINE)}</description>"
                      f"{items}</channel></rss>")
    if ADSENSE_CLIENT.startswith("ca-pub-"):
        write("ads.txt", f"google.com, {ADSENSE_CLIENT[3:]}, DIRECT, f08c47fec0942fa0\n")


def build():
    articles = load_articles()
    added = add_new_articles(articles)
    articles.sort(key=lambda a: a["published"], reverse=True)
    if os.path.isdir(OUT):
        shutil.rmtree(OUT)
    os.makedirs(OUT)
    shutil.copy(os.path.join(ROOT, "style.css"), os.path.join(OUT, "style.css"))
    write(".nojekyll", "")
    for a in articles:
        render_article(a, articles)
    render_home(articles)
    render_categories(articles)
    render_static()
    render_feeds(articles)
    log(f"done: {len(articles)} articles ({added} new)")


if __name__ == "__main__":
    build()
