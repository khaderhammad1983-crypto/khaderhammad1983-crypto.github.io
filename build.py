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
import random
import re
import shutil
import signal
import sys
import time
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from html.parser import HTMLParser

try:  # optional: PNG copies of the article images for social sharing (Pinterest, Facebook, X)
    import cairosvg
except Exception:
    cairosvg = None

# ---------------------------------------------------------------- settings
SITE_NAME = "Practical AI Today"
SITE_TAGLINE = "New AI tools and features, and how to actually use them."
SITE_URL = os.environ.get("SITE_URL", "").rstrip("/")
CONTACT_EMAIL = os.environ.get("CONTACT_EMAIL", "")
ADSENSE_CLIENT = os.environ.get("ADSENSE_CLIENT", "")  # e.g. ca-pub-123..., empty until approved
MAX_NEW_PER_RUN = int(os.environ.get("MAX_NEW_PER_RUN", "3") or "3")
MAX_AGE_DAYS = 4
TIME_BUDGET = int(os.environ.get("TIME_BUDGET", "540"))  # seconds of news work per run
START = time.time()
GEMINI_MODELS = [m for m in os.environ.get("GEMINI_MODEL", "gemini-flash-latest,gemini-flash-lite-latest").split(",") if m]
CATEGORIES = ["Tools", "Features", "Guides", "Apps"]

FEEDS = [
    # where new AI tools and features are launched (not general tech news)
    ("Product Hunt", "https://www.producthunt.com/feed?category=artificial-intelligence"),
    ("OpenAI", "https://openai.com/news/rss.xml"),
    ("Google", "https://blog.google/technology/ai/rss/"),
    ("The Verge", "https://www.theverge.com/rss/ai-artificial-intelligence/index.xml"),
    ("TechCrunch", "https://techcrunch.com/category/artificial-intelligence/feed/"),
]

ROOT = os.path.dirname(os.path.abspath(__file__))
DATA_FILE = os.path.join(ROOT, "articles.json")
REMOVED_FILE = os.path.join(ROOT, "removed.json")  # stories taken off the site: never re-added
PHOTO_DIR = os.path.join(ROOT, "photos")  # one generated picture per article, kept in the repo
MAX_PHOTOS_PER_RUN = int(os.environ.get("MAX_PHOTOS_PER_RUN", "12") or "12")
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
PROMPT = """You are the editor of "{site}", an English website that shows readers NEW AI tools,
NEW AI apps and NEW features in AI products, and exactly how to use them - like a practical
"there's a new AI tool that does X, here is how to use it" post, written as a proper article.

Write an ORIGINAL article (do not copy sentences from the source) based only on the facts in the
source material below. Never invent numbers, prices, dates, steps, buttons or features that are not
in the source. If something (like the price) is not in the source, say it is not stated.

Audience: everyday people, creators and small business owners. Clear, friendly, practical, no hype.

Structure of article_html (use only <p>, <h2>, <h3>, <ul>, <ol>, <li>, <strong>, <em>, <code>, <blockquote>):
1. Intro paragraph: what the tool or feature is and the problem it solves, in plain words.
2. <h2>What it does</h2> - the main capabilities, from the source.
3. <h2>How to use it</h2> - numbered steps a reader can follow today (where to get it, what to click
   or type, what you get back). Only steps supported by the source.
4. <h2>3 ways to use it</h2> - three concrete, realistic examples (e.g. for a creator, a student,
   a small business), each tied to what the tool actually does.
5. <h2>Price and availability</h2> - free or paid, price, platforms, countries, waitlist - only as stated.
6. <h2>Good to know</h2> - limits, privacy points, and one or two well-known alternatives if obvious.
Length: 500 to 900 words. Do not pad: if the source has too few facts to explain how to use it,
set "relevant" to false. Do not include links, images, the title, or a sources section.

Return JSON only with these keys:
"relevant": true ONLY if the source launches or updates a specific AI tool, app or feature that an
  ordinary reader can use now or sign up for now. false for company news, strategy, funding, lawsuits,
  politics, regulation, research papers, enterprise-only or partner-only programs, opinion pieces,
  and stories mainly about controversy, misuse, privacy scares or what an AI "could be used for" against
  people. Never explain how to spy on people, guess passwords, get around safety limits or similar misuse,
"product": the tool/app name plus the feature, short and canonical (e.g. "ChatGPT Skydive", "Adobe Photoshop generative AI toggle"),
"official_url": the tool's own official website address if it appears in the source (e.g. https://lovable.dev), else "",
"title": headline under 70 characters naming the tool and what it does for the reader, not clickbait,
"meta_description": 140-160 characters,
"category": one of {cats} - Tools: a new standalone AI tool or website; Features: a new feature inside
  an existing product; Guides: a how-to for getting a result with AI; Apps: a new mobile or desktop app,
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
    last, limited = None, 0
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
                if e.code == 429:  # this model's free quota is used up: try the next model
                    limited += 1
                    break
                if e.code in (500, 503) and attempt == 0:  # busy for a moment: wait, then try once more
                    time.sleep(20)
                    continue
                if e.code in (400, 404, 500, 503):
                    time.sleep(5)
                    break  # try the next model
                time.sleep(15)
            except Exception as e:
                last = f"{model}: {e}"
                log("gemini error", last)
                time.sleep(5)
    if limited == len(GEMINI_MODELS):  # every model is out of free quota: stop this run, the next run tries again
        raise RuntimeError(f"HTTP 429 (free quota used up) {last}")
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
    removed = []
    if os.path.exists(REMOVED_FILE):
        with open(REMOVED_FILE, encoding="utf-8") as f:
            removed = json.load(f)
    seen_ids = {a["id"] for a in articles} | {r["id"] for r in removed}
    seen_titles = [norm_title(a.get("source_title", "")) for a in articles + removed]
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


def product_key(name):
    """Words that identify a tool, ignoring filler, so "ChatGPT's Skydive" matches "ChatGPT Skydive mode"."""
    stop = {"the", "new", "ai", "app", "tool", "feature", "features", "mode", "update", "for", "and",
            "with", "by", "in", "of", "on", "to", "a", "an", "s", "agent", "assistant"}
    return {w for w in re.findall(r"[a-z0-9]+", (name or "").lower()) if w not in stop and len(w) > 1}


def already_covered(product, articles, days=30):
    """True if the same tool/feature was written about in the last `days` days (or was removed)."""
    key = product_key(product)
    if not key:
        return False
    removed = []
    if os.path.exists(REMOVED_FILE):
        with open(REMOVED_FILE, encoding="utf-8") as f:
            removed = json.load(f)
    now = dt.datetime.now(dt.timezone.utc)
    for a in articles + removed:
        other = product_key(a.get("product") or "")
        if not other:
            continue
        if "published" in a:
            try:
                if (now - dt.datetime.fromisoformat(a["published"])).days > days:
                    continue
            except ValueError:
                pass
        overlap = len(key & other) / max(1, min(len(key), len(other)))
        if overlap >= 0.6:
            return True
    return False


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
        if not res.get("relevant") or len(strip_tags(body).split()) < 400:
            log("skip (not relevant / too short):", it["title"])
            return False
        product = strip_tags(res.get("product") or "")[:80]
        if already_covered(product, articles):
            log("skip (tool already covered):", product)
            return False
        title = strip_tags(res.get("title") or it["title"])[:110]
        slug = slugify(title)
        base, n = slug, 2
        while slug in used_slugs:
            slug, n = f"{base}-{n}", n + 1
        used_slugs.add(slug)
        cat = res.get("category") if res.get("category") in CATEGORIES else "Tools"
        articles.append({
            "id": iid, "slug": slug, "title": title, "product": product,
            "tool_url": clean_url(res.get("official_url")),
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


# ---------------------------------------------------------------- photos
# Real, openly licensed photos from Openverse (free, no key). Each photo is downloaded once into
# photos/ and its credit kept in photos/credits.json, shown under the picture as the licence requires.
OPENVERSE = "https://api.openverse.org/v1/images/"
CREDITS_FILE = os.path.join(PHOTO_DIR, "credits.json")
GENERIC_QUERIES = {"Tools": "laptop software", "Tutorials": "computer screen", "Research": "computer science",
                   "Business": "technology office", "News": "artificial intelligence"}


def photo_path(a):
    return os.path.join(PHOTO_DIR, f"{a['slug']}.jpg")


def load_credits():
    if os.path.exists(CREDITS_FILE):
        with open(CREDITS_FILE, encoding="utf-8") as f:
            return json.load(f)
    return {}


# Company and product names bring up photos of buildings or founders, so search by topic instead.
BRAND_WORDS = {"openai", "chatgpt", "google", "gemini", "meta", "facebook", "instagram", "adobe", "microsoft",
               "copilot", "nvidia", "anthropic", "claude", "apple", "amazon", "aws", "x", "xai", "grok",
               "tesla", "samsung", "ibm", "intel", "amd", "brex", "cognition", "deepmind", "mistral", "perplexity"}
PEOPLE_WORDS = ("portrait", "ceo", "founder", "president", "minister", "senator", "headshot", "selfie",
                "speaker", "keynote", "interview", "wikimania", "conference")


TECH_WORDS = ("computer", "laptop", "screen", "monitor", "software", "technology", "artificial", " ai",
              "digital", "data", "code", "coding", "phone", "smartphone", "tablet", "internet", "cyber",
              "robot", "network", "server", "device", "keyboard", "app", "electronic", "chip", "online")


def photo_queries(a):
    qs = []
    for t in a.get("tags", []):
        words = [w for w in re.split(r"[^a-z0-9]+", t.lower()) if w and w not in BRAND_WORDS]
        if words and len(" ".join(words)) > 2:
            qs.append(" ".join(words))
    qs = qs[:2]
    qs.append(GENERIC_QUERIES.get(a.get("category"), "artificial intelligence"))
    return qs


PHOTO_HEADERS = {"User-Agent": "PracticalAITodayBot/1.0 (https://github.com/khaderhammad1983-crypto; "
                                "practicalaitodaycontact@gmail.com)"}


def photo_download_url(url):
    """Wikimedia asks bots to fetch a standard thumbnail size instead of the full original."""
    m = re.match(r"(https://upload\.wikimedia\.org/wikipedia/commons)/(\w/\w\w)/([^/?#]+)$", url)
    if m:
        return f"{m.group(1)}/thumb/{m.group(2)}/{m.group(3)}/1280px-{m.group(3)}"
    return url


def shrink(path):
    """Keep photos light: at most 1600 px wide, good JPEG quality."""
    try:
        from PIL import Image
        im = Image.open(path).convert("RGB")
        if im.width > 1600:
            im = im.resize((1600, round(im.height * 1600 / im.width)), Image.LANCZOS)
        im.save(path, "JPEG", quality=82, optimize=True, progressive=True)
    except Exception as e:
        log("shrink skipped:", path, e)


def clean_url(u):
    u = (u or "").strip()
    return u if re.match(r'^https://[a-z0-9.-]+\.[a-z]{2,}(/[^\s"<>]*)?$', u, re.I) else ""


def add_photos(articles):
    """Give each article a real picture of the tool: a screenshot of the tool's official website, taken
    with a headless browser (free, made by us, so no copyright problem). Saved once in photos/."""
    todo = [a for a in articles if a.get("tool_url") and not os.path.exists(photo_path(a))][:MAX_PHOTOS_PER_RUN]
    if not todo:
        return 0
    try:
        from playwright.sync_api import sync_playwright
    except Exception:
        log("playwright not installed: no screenshots this run")
        return 0
    os.makedirs(PHOTO_DIR, exist_ok=True)
    made = 0
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        ctx = browser.new_context(viewport={"width": 1280, "height": 720}, device_scale_factor=1,
                                  locale="en-US", user_agent=UA.replace("compatible; ", ""))
        for a in todo:
            page = ctx.new_page()
            try:
                page.goto(a["tool_url"], wait_until="domcontentloaded", timeout=45000)
                page.wait_for_timeout(9000)
                for label in ("Accept all", "Accept", "I agree", "Allow all", "Got it", "OK"):
                    btn = page.get_by_role("button", name=label, exact=True)
                    if btn.count():
                        try:
                            btn.first.click(timeout=2000)
                            page.wait_for_timeout(1000)
                            break
                        except Exception:
                            pass
                text = (page.inner_text("body", timeout=5000) or "")[:3000].lower()
                if any(w in text for w in BLOCK_WORDS) or len(text.strip()) < 40:
                    log("blocked or empty page, no screenshot:", a["tool_url"])
                    continue
                page.screenshot(path=photo_path(a), type="jpeg", quality=85)
                if not looks_useful(photo_path(a)):
                    os.remove(photo_path(a))
                    log("screenshot looked empty:", a["tool_url"])
                else:
                    made += 1
                    log("screenshot:", a["slug"], "<-", a["tool_url"])
            except Exception as e:
                log("screenshot failed:", a["tool_url"], e)
            finally:
                page.close()
        browser.close()
    return made


BLOCK_WORDS = ("access denied", "verify you are human", "security verification", "just a moment",
               "captcha", "are you a robot", "not a robot", "unusual traffic", "403 forbidden",
               "enable javascript and cookies", "checking your browser", "page not found", "404")


def looks_useful(path):
    """Reject blank, single-colour or tiny pages (blocked sites, error pages, loading screens)."""
    try:
        from PIL import Image, ImageStat
        im = Image.open(path).convert("L").resize((160, 90))
        return ImageStat.Stat(im).stddev[0] > 14 and os.path.getsize(path) > 25000
    except Exception:
        return True


def photo_credit(a):
    if not os.path.exists(photo_path(a)):
        return ""
    c = load_credits().get(a["slug"])
    if not c:
        dom = urllib.parse.urlparse(a.get("tool_url") or "").netloc.replace("www.", "")
        return f'<p class="photo-credit">Screenshot: {E(dom)}</p>' if dom else ""

    lic = f"{(c.get('license') or '').upper()} {c.get('license_version') or ''}".strip()
    lic = "Public domain" if lic.startswith(("CC0", "PDM")) else f"CC {lic}"
    who = E(c.get("creator") or "Unknown")
    src = E(c.get("foreign_landing_url") or "")
    lurl = E(c.get("license_url") or "")
    title = E(c.get("title") or "Photo")
    return (f'<p class="photo-credit">Photo: <a href="{src}" rel="nofollow noopener" target="_blank">{title}</a> '
            f'by {who}, <a href="{lurl}" rel="nofollow noopener license" target="_blank">{E(lic)}</a></p>')


def image_rel(a):
    """The article's picture as served on the site: its photo if it has one, else the drawn illustration."""
    return f"images/{a['slug']}.jpg" if os.path.exists(photo_path(a)) else f"images/{a['slug']}.svg"


# ---------------------------------------------------------------- rendering
COLORS = {"Tools": ("#059669", "#0ea5e9"), "Features": ("#7c3aed", "#2563eb"),
          "Guides": ("#ea580c", "#db2777"), "Apps": ("#0f766e", "#1e3a8a")}
E = html.escape

LOGO_SVG = ('<svg viewBox="0 0 32 32" width="30" height="30" aria-hidden="true"><defs>'
            '<linearGradient id="lg" x1="0" y1="0" x2="1" y2="1"><stop offset="0" stop-color="#6366f1"/>'
            '<stop offset="1" stop-color="#06b6d4"/></linearGradient></defs>'
            '<rect width="32" height="32" rx="9" fill="url(#lg)"/>'
            '<path d="M16 6.5l2.5 6.5 6.5 2.5-6.5 2.5L16 24.5l-2.5-6.5L7 15.5l6.5-2.5z" fill="#fff"/></svg>')


def hero_svg(a, with_text=True):
    c1, c2 = COLORS.get(a["category"], COLORS["Tools"])
    rnd = random.Random(hashlib.md5(a["slug"].encode()).hexdigest())
    pts = [(rnd.randint(60, 1140), rnd.randint(50, 580)) for _ in range(20)]
    edges = set()
    for i, (x, y) in enumerate(pts):
        near = sorted(range(len(pts)), key=lambda j: (pts[j][0] - x) ** 2 + (pts[j][1] - y) ** 2)[1:3]
        for j in near:
            edges.add(tuple(sorted((i, j))))
    lines = "".join(f'<line x1="{pts[i][0]}" y1="{pts[i][1]}" x2="{pts[j][0]}" y2="{pts[j][1]}"/>'
                    for i, j in sorted(edges))
    dots = "".join(f'<circle cx="{x}" cy="{y}" r="{rnd.choice([3, 4, 5, 7])}" '
                   f'fill-opacity="{rnd.choice([0.45, 0.65, 0.9])}"/>' for x, y in pts)
    gx1, gy1 = rnd.randint(150, 500), rnd.randint(100, 300)
    gx2, gy2 = rnd.randint(700, 1100), rnd.randint(300, 560)
    sx, sy, ss = rnd.randint(700, 860), rnd.randint(130, 230), rnd.choice([1.4, 1.7, 2.0])
    return ('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 1200 630" width="1200" height="630">'
            '<defs>'
            f'<linearGradient id="bg" x1="0" y1="0" x2="1" y2="1"><stop offset="0" stop-color="{c1}"/>'
            f'<stop offset="1" stop-color="{c2}"/></linearGradient>'
            '<radialGradient id="gl"><stop offset="0" stop-color="#fff" stop-opacity=".35"/>'
            '<stop offset="1" stop-color="#fff" stop-opacity="0"/></radialGradient>'
            '<radialGradient id="dk"><stop offset="0" stop-color="#020617" stop-opacity=".45"/>'
            '<stop offset="1" stop-color="#020617" stop-opacity="0"/></radialGradient>'
            '<pattern id="gr" width="44" height="44" patternUnits="userSpaceOnUse">'
            '<path d="M44 0H0V44" fill="none" stroke="#fff" stroke-opacity=".08"/></pattern>'
            '</defs>'
            '<rect width="1200" height="630" fill="url(#bg)"/>'
            '<rect width="1200" height="630" fill="url(#gr)"/>'
            f'<circle cx="{gx1}" cy="{gy1}" r="360" fill="url(#gl)"/>'
            f'<circle cx="{gx2}" cy="{gy2}" r="420" fill="url(#dk)"/>'
            f'<g stroke="#fff" stroke-opacity=".22" stroke-width="2">{lines}</g>'
            f'<g fill="#fff">{dots}</g>'
            f'<path transform="translate({sx} {sy}) scale({ss})" '
            'd="M0-60l15 39 39 15-39 15L0 48l-15-39-39-15 39-15z" fill="#fff" fill-opacity=".9"/>'
            + (title_text(a) if with_text else '') + '</svg>')


def title_text(a):
    """Write the category and headline on the drawn card, so every article's picture is different."""
    import textwrap
    lines = textwrap.wrap(a["title"], 30)[:2]
    if len(textwrap.wrap(a["title"], 30)) > 2:
        lines[-1] = lines[-1].rstrip(" ,.:;") + "…"
    y0 = 630 - 150 - 66 * (len(lines) - 1)  # keep clear of the bottom, which small cards crop
    font = "font-family=\"Inter,Segoe UI,DejaVu Sans,Arial,sans-serif\""
    out = (f'<rect x="0" y="{y0 - 150}" width="1200" height="{630 - y0 + 150}" fill="#020617" fill-opacity=".35"/>'
           f'<text x="130" y="{y0 - 75}" {font} font-size="26" font-weight="700" letter-spacing="4" '
           f'fill="#fff" fill-opacity=".85">{E(a["category"].upper())} · PRACTICAL AI TODAY</text>')
    for i, line in enumerate(lines):
        out += (f'<text x="130" y="{y0 + 66 * i}" {font} font-size="56" font-weight="800" '
                f'fill="#fff">{E(line)}</text>')
    return out


def ad_slot(name):
    if ADSENSE_CLIENT:
        return (f'<div class="ad"><ins class="adsbygoogle" style="display:block" data-ad-client="{E(ADSENSE_CLIENT)}" '
                f'data-ad-format="auto" data-full-width-responsive="true"></ins>'
                f'<script>(adsbygoogle=window.adsbygoogle||[]).push({{}});</script></div>')
    return f'<!-- ad slot: {name} -->'


def logo(root):
    return (f'<a class="logo" href="{root}index.html" aria-label="{E(SITE_NAME)} home">{LOGO_SVG}'
            f'<span>Practical<b>AI</b>Today</span></a>')


def page(title, desc, body, root, path, extra_head="", active=""):
    canonical = f"{SITE_URL}/{path}" if SITE_URL else ""
    ads = (f'<script async src="https://pagead2.googlesyndication.com/pagead/js/adsbygoogle.js?client={E(ADSENSE_CLIENT)}" '
           f'crossorigin="anonymous"></script>') if ADSENSE_CLIENT else ""
    nav = "".join(f'<a href="{root}category/{c.lower()}.html"{" class=on" if c == active else ""}>{c}</a>'
                  for c in CATEGORIES)
    cats = "".join(f'<li><a href="{root}category/{c.lower()}.html">{c}</a></li>' for c in CATEGORIES)
    today = dt.date.today().strftime("%A, %B %d, %Y")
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
<meta name="color-scheme" content="light dark">
<meta name="theme-color" content="#4f46e5">
<link rel="icon" href="{root}favicon.svg" type="image/svg+xml">
<link rel="stylesheet" href="{root}style.css">
<link rel="alternate" type="application/rss+xml" title="{E(SITE_NAME)}" href="{root}feed.xml">
{extra_head}{ads}
</head>
<body>
<div class="topbar"><div class="wrap"><span>{today}</span><span>{E(SITE_TAGLINE)}</span></div></div>
<header class="site-head"><div class="wrap head-row">
{logo(root)}
<nav class="nav" aria-label="Sections">{nav}</nav>
</div></header>
<main class="wrap">
{body}
</main>
<footer class="site-foot"><div class="wrap">
<div class="foot-grid">
<div class="foot-brand">{logo(root)}<p>{E(SITE_TAGLINE)} Clear, practical guides to the newest AI tools and ideas, with a link to every original source.</p></div>
<div><h4>Sections</h4><ul>{cats}</ul></div>
<div><h4>Site</h4><ul><li><a href="{root}about.html">About</a></li><li><a href="{root}contact.html">Contact</a></li>
<li><a href="{root}privacy.html">Privacy Policy</a></li><li><a href="{root}terms.html">Terms of Use</a></li>
<li><a href="{root}feed.xml">RSS feed</a></li></ul></div>
</div>
<div class="foot-bottom">&copy; 2026 Khader Hammad. All rights reserved. Articles are written with AI assistance and link to their original sources.</div>
</div></footer>
</body>
</html>
"""


def fmt_date(iso):
    try:
        return dt.datetime.fromisoformat(iso).strftime("%B %d, %Y")
    except Exception:
        return ""


def read_time(a):
    words = len(strip_tags(a.get("body", "")).split())
    return f"{max(1, round(words / 220))} min read"


def badge(cat, cls=""):
    return f'<span class="badge b-{cat.lower()} {cls}">{E(cat)}</span>'


def card(a, root, big=False):
    url = f'{root}articles/{a["slug"]}.html'
    img = f'<img src="{root}{image_rel(a)}" alt="{E(a['title'])}" loading="lazy" width="1200" height="630">'
    meta = f'<div class="meta"><time datetime="{E(a["published"])}">{fmt_date(a["published"])}</time><span>{read_time(a)}</span></div>'
    if big:
        # the lead card writes its headline over the picture, so use the picture without text
        eager = img.replace(' loading="lazy"', ' fetchpriority="high"').replace(
            f'images/{a["slug"]}.svg"', f'images/{a["slug"]}-plain.svg"')
        return (f'<article class="lead-card">{eager}<div class="lead-text">'
                f'{badge(a["category"], "glass")}<h1><a href="{url}">{E(a["title"])}</a></h1>'
                f'<p>{E(a["meta"])}</p>{meta}</div></article>')
    return (f'<article class="card"><div class="card-media">{img}{badge(a["category"], "glass")}</div>'
            f'<div class="card-body"><h3><a href="{url}">{E(a["title"])}</a></h3>'
            f'<p>{E(a["meta"])}</p>{meta}</div></article>')


def rank_item(a, root):
    return (f'<li><div>{badge(a["category"])}<h3><a href="{root}articles/{a["slug"]}.html">{E(a["title"])}</a></h3>'
            f'<div class="meta"><span>{read_time(a)}</span></div></div></li>')


def write(rel, content):
    p = os.path.join(OUT, rel)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, "w", encoding="utf-8") as f:
        f.write(content)


def write_images(a):
    """Write the SVG illustration and, when cairosvg is installed, a PNG copy for social sharing."""
    svg = hero_svg(a)
    write(f"images/{a['slug']}.svg", svg)
    write(f"images/{a['slug']}-plain.svg", hero_svg(a, with_text=False))  # for the big lead card
    if os.path.exists(photo_path(a)):
        shutil.copy(photo_path(a), os.path.join(OUT, "images", f"{a['slug']}.jpg"))
        return f"images/{a['slug']}.jpg"
    if cairosvg:
        try:
            out = os.path.join(OUT, "images", f"{a['slug']}.png")
            cairosvg.svg2png(bytestring=svg.encode("utf-8"), write_to=out, output_width=1200, output_height=630)
            return f"images/{a['slug']}.png"
        except Exception as e:
            log("png skipped:", a["slug"], e)
    return None


def share_meta(img_rel, kind="website"):
    tags = [f'<meta property="og:type" content="{kind}">']
    if SITE_URL and img_rel:
        url = E(f"{SITE_URL}/{img_rel}")
        tags += [f'<meta property="og:image" content="{url}">',
                 '<meta name="twitter:card" content="summary_large_image">',
                 f'<meta name="twitter:image" content="{url}">']
        if img_rel.endswith(".png"):
            tags += ['<meta property="og:image:width" content="1200">', '<meta property="og:image:height" content="630">']
    else:
        tags.append('<meta name="twitter:card" content="summary">')
    return "\n".join(tags) + "\n"


def render_article(a, articles):
    root = "../"
    related = [x for x in articles if x["category"] == a["category"] and x["slug"] != a["slug"]][:3]
    if len(related) < 3:
        related += [x for x in articles if x["slug"] != a["slug"] and x not in related][:3 - len(related)]
    png = write_images(a)
    take = "".join(f"<li>{E(t)}</li>" for t in a.get("takeaways", []))
    tags = "".join(f'<span class="chip">#{E(t)}</span>' for t in a.get("tags", []))
    ld = json.dumps({
        "@context": "https://schema.org", "@type": "NewsArticle", "headline": a["title"],
        "description": a["meta"], "datePublished": a["published"], "dateModified": a["published"],
        "image": [f"{SITE_URL}/{png or 'images/' + a['slug'] + '.svg'}"] if SITE_URL else [],
        "publisher": {"@type": "Organization", "name": SITE_NAME},
        "author": {"@type": "Organization", "name": f"{SITE_NAME} Editorial"},
        "mainEntityOfPage": f"{SITE_URL}/articles/{a['slug']}.html" if SITE_URL else "",
    }).replace("</", "<\\/")
    body = f"""<article class="post">
<header class="post-head">
<p class="crumbs"><a href="{root}index.html">Home</a> <span>/</span> <a href="{root}category/{a['category'].lower()}.html">{E(a['category'])}</a></p>
{badge(a['category'])}
<h1>{E(a['title'])}</h1>
<p class="dek">{E(a['meta'])}</p>
<div class="byline"><span class="avatar" aria-hidden="true">{LOGO_SVG}</span><span><strong>{E(SITE_NAME)} Editorial</strong><br><time datetime="{E(a['published'])}">{fmt_date(a['published'])}</time> &middot; {read_time(a)}</span></div>
</header>
<img class="hero" src="{root}{image_rel(a)}" alt="{E(a['title'])}" width="1200" height="630">
{photo_credit(a)}
{f'<aside class="takeaways"><h2>Key takeaways</h2><ul>{take}</ul></aside>' if take else ''}
{ad_slot('article-top')}
<div class="content">{a['body']}</div>
{ad_slot('article-bottom')}
<div class="source"><span class="src-icon" aria-hidden="true">&#8599;</span><div><strong>Original source</strong><br><a href="{E(a['source_url'])}" rel="nofollow noopener" target="_blank">{E(a['source_title'])}</a> <span class="muted">({E(a['source_name'])})</span></div></div>
{f'<div class="chips">{tags}</div>' if tags else ''}
</article>
{'<section class="block"><div class="block-head"><h2>Keep reading</h2></div><div class="grid">' + ''.join(card(r, root) for r in related) + '</div></section>' if related else ''}"""
    write(f"articles/{a['slug']}.html",
          page(f"{a['title']} | {SITE_NAME}", a["meta"], body, root, f"articles/{a['slug']}.html",
               share_meta(png, "article") + f'<script type="application/ld+json">{ld}</script>\n',
               active=a["category"]))


def render_home(articles):
    root = ""
    if not articles:
        body = (f'<section class="intro"><h1>{E(SITE_NAME)}</h1><p>{E(SITE_TAGLINE)}</p>'
                f'<p>Our first practical AI guides are on the way. Check back soon.</p></section>')
    else:
        lead, rest = articles[0], articles[1:]
        # while the site is small, show every story as a picture card instead of a text-only list
        top = rest[:4] if len(rest) >= 8 else []
        rail = (f'<aside class="rail"><h2>Top stories</h2><ol class="rank">'
                f'{"".join(rank_item(a, root) for a in top)}</ol></aside>') if top else ""
        few = len(rest) <= 8
        latest = rest[4:13] if top else rest[:9]
        shown = {lead["slug"]} | {a["slug"] for a in top} | {a["slug"] for a in latest}
        sections = ""
        for c in ([] if few else CATEGORIES):
            # category blocks only show stories not already on the page, so nothing appears twice
            items = [a for a in rest if a["category"] == c and a["slug"] not in shown][:3]
            shown |= {a["slug"] for a in items}
            if items:
                sections += (f'<section class="block b-{c.lower()}"><div class="block-head"><h2>{c}</h2>'
                             f'<a class="more" href="category/{c.lower()}.html">See all &rarr;</a></div>'
                             f'<div class="grid">{"".join(card(a, root) for a in items)}</div></section>')
        body = (f'<section class="top-grid{" solo" if not rail else ""}">{card(lead, root, big=True)}{rail}</section>'
                f'{ad_slot("home-top")}'
                + (f'<section class="block"><div class="block-head"><h2>Latest</h2></div>'
                   f'<div class="grid">{"".join(card(a, root) for a in latest)}</div></section>' if latest else "")
                + sections)
    lead_png = None
    if articles:
        for ext in ("jpg", "png"):
            if os.path.exists(os.path.join(OUT, "images", f"{articles[0]['slug']}.{ext}")):
                lead_png = f"images/{articles[0]['slug']}.{ext}"
                break
    write("index.html", page(f"{SITE_NAME} - {SITE_TAGLINE}", SITE_TAGLINE, body, root, "",
                             share_meta(lead_png)))


CAT_DESC = {"Tools": "Brand-new AI tools and websites, and exactly how to use them.",
            "Features": "New features in the AI apps you already use, and how to switch them on.",
            "Guides": "Step-by-step guides to get real results with AI.",
            "Apps": "New AI apps for your phone and computer, tried and explained."}


def render_categories(articles):
    root = "../"
    for c in CATEGORIES:
        items = [a for a in articles if a["category"] == c]
        grid = "".join(card(a, root) for a in items) or '<p class="empty">No articles in this section yet. New guides arrive every few hours.</p>'
        body = (f'<header class="page-head b-{c.lower()}"><span class="kicker">Section</span><h1>{c}</h1>'
                f'<p>{CAT_DESC.get(c, "")}</p></header>{ad_slot("category-top")}<div class="grid">{grid}</div>')
        write(f"category/{c.lower()}.html",
              page(f"{c} | {SITE_NAME}", f"The latest {c.lower()} from {SITE_NAME}.", body, root,
                   f"category/{c.lower()}.html", active=c))


STATIC = {
    "about": ("About", f"""<h1>About {E(SITE_NAME)}</h1>
<p>{E(SITE_NAME)} finds new AI tools, apps and features as they launch, and shows you exactly how to use
them. Every article answers the same questions: <strong>what does it do</strong>, <strong>how do you use it,
step by step</strong>, <strong>what can you use it for</strong>, and <strong>what does it cost</strong>.</p>
<h2>How we work</h2>
<p>We follow launch pages, product announcements and established technology publications. Each article is
written with the help of AI writing tools from the official information about the tool, then published with a
clear link to the original source so you can check the facts yourself. We do not copy other publications' text
or images; the illustrations on this site are made for it.</p>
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
    photos = add_photos(articles) if os.environ.get("MAKE_PHOTOS") == "1" else 0
    articles.sort(key=lambda a: a["published"], reverse=True)
    if os.path.isdir(OUT):
        shutil.rmtree(OUT)
    os.makedirs(OUT)
    shutil.copy(os.path.join(ROOT, "style.css"), os.path.join(OUT, "style.css"))
    write(".nojekyll", "")
    write("favicon.svg", LOGO_SVG.replace('<svg ', '<svg xmlns="http://www.w3.org/2000/svg" ', 1))
    for a in articles:
        render_article(a, articles)
    render_home(articles)
    render_categories(articles)
    render_static()
    render_feeds(articles)
    log(f"done: {len(articles)} articles ({added} new, {photos} new photos)")


if __name__ == "__main__":
    build()
