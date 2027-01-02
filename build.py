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
LANG = "en"          # switched to "ar" while the Arabic edition (/ar/) is written
AR_SLUGS = set()     # articles that have an Arabic version
AR_NAME = "الذكاء الاصطناعي العملي"
AR_TAGLINE = "أحدث أدوات وميزات الذكاء الاصطناعي، وكيف تستخدمها فعلاً."
CAT_AR = {"Tools": "أدوات", "Features": "ميزات", "Guides": "شروحات", "Apps": "تطبيقات"}
PLAT_AR = {"Web": "الويب", "Windows": "ويندوز", "Mac": "ماك", "Linux": "لينكس", "iPhone": "آيفون",
           "Android": "أندرويد", "Chrome": "كروم"}
UI_AR = {
    "Sections": "الأقسام", "Site": "الموقع", "About": "من نحن", "Contact": "اتصل بنا",
    "Privacy Policy": "سياسة الخصوصية", "Terms of Use": "شروط الاستخدام", "RSS feed": "خلاصة RSS",
    "Home": "الرئيسية", "Key takeaways": "أهم النقاط", "Original source": "المصدر الأصلي",
    "Keep reading": "اقرأ أيضاً", "How to use it": "كيف تستخدمها", "Price": "السعر", "Works on": "يعمل على",
    "Open": "افتح", "Open website": "افتح الموقع", "Price not stated": "السعر غير مذكور",
    "Latest": "الأحدث", "Today": "اليوم", "Section": "قسم", "Editorial": "فريق التحرير",
    "Search tools, e.g. video, voice, apps...": "ابحث عن أداة، مثلاً: فيديو، صوت، تطبيقات...",
    "Search tools": "ابحث عن أداة", "No tools match your search yet.": "لا توجد أدوات تطابق بحثك حالياً.",
    "No tools in this section yet. New guides arrive twice a day.": "لا توجد أدوات في هذا القسم بعد. تُضاف شروحات جديدة مرتين يومياً.",
    "min read": "دقائق قراءة", "Screenshot": "لقطة شاشة", "Image": "الصورة",
    "Inside the tool": "من داخل الأداة", "How it looks on the official website": "هكذا تبدو على الموقع الرسمي",
    "Share": "شارك", "Share on": "شارك على", "Copy link": "انسخ الرابط", "Follow us": "تابعنا",
    "Found it useful? Share it with a friend": "استفدت؟ شاركها مع صديق", "Top story": "أبرز ما نشرناه",
    "Editor&#39;s picks": "اختيارات المحرر", "Free to try": "جرّبها مجاناً", "Tools with a free plan": "أدوات فيها خطة مجانية",
    "All tools and features": "كل الأدوات والميزات",
}
AR_MONTHS = ["يناير", "فبراير", "مارس", "أبريل", "مايو", "يونيو", "يوليو", "أغسطس", "سبتمبر",
             "أكتوبر", "نوفمبر", "ديسمبر"]


def T(text):
    """Interface text in the language being written."""
    return UI_AR.get(text, text) if LANG == "ar" else text


def CL(cat):
    """Category label in the language being written (file names stay English)."""
    return CAT_AR.get(cat, cat) if LANG == "ar" else cat


def L(a, field):
    """An article field in the language being written (Arabic falls back to English)."""
    if LANG == "ar" and a.get("ar") and a["ar"].get(field):
        return a["ar"][field]
    if LANG == "ar" and field == "price":
        return T(a.get("price") or "Price not stated") if a.get("price") in (None, "", "Price not stated") else a.get("price")
    return a.get(field)
SITE_TAGLINE = "New AI tools and features, and how to actually use them."
SITE_URL = os.environ.get("SITE_URL", "").rstrip("/")
CONTACT_EMAIL = os.environ.get("CONTACT_EMAIL", "")
ADSENSE_CLIENT = os.environ.get("ADSENSE_CLIENT", "")  # e.g. ca-pub-123..., empty until approved
MAX_NEW_PER_RUN = int(os.environ.get("MAX_NEW_PER_RUN", "3") or "3")
MAX_AGE_DAYS = 4
TIME_BUDGET = int(os.environ.get("TIME_BUDGET", "900"))  # seconds of news work per run
START = time.time()
GEMINI_MODELS = [m for m in os.environ.get("GEMINI_MODEL", "gemini-flash-latest,gemini-flash-lite-latest").split(",") if m]
# Extra free models tried after the two above when their daily free quota is used up. Each model has its own
# free quota; the open Gemma models have a much larger daily allowance. Only models this key can see are used.
EXTRA_MODELS = ["gemini-2.5-flash-lite", "gemini-2.0-flash", "gemini-2.0-flash-lite",
                "gemma-4-31b-it", "gemma-4-26b-a4b-it", "gemma-3-27b-it", "gemma-3-12b-it"]
EXHAUSTED = set()   # models that answered 429 in this run: not asked again until the next run
BUSY = {}          # model -> how many times it was overloaded (503) or too slow in this run
BUSY_LIMIT = 2     # after this many, the model is skipped for the rest of the run (saves the time budget)
LAST_MODEL = [""]  # the model that wrote the last answer (for the log)
MODELS_READY = [False]


def setup_models(key):
    """Build the model list once per run from the models this key can use (free list call, no quota used)."""
    if MODELS_READY[0]:
        return
    MODELS_READY[0] = True
    try:
        names, token = set(), ""
        for _ in range(5):
            url = "https://generativelanguage.googleapis.com/v1beta/models?pageSize=1000" + (f"&pageToken={token}" if token else "")
            data = json.loads(fetch(url, timeout=30, headers={"x-goog-api-key": key}))
            for m in data.get("models", []):
                if "generateContent" in m.get("supportedGenerationMethods", []):
                    names.add(m["name"].split("/", 1)[-1])
            token = data.get("nextPageToken", "")
            if not token:
                break
    except Exception as e:
        log("model list error (keeping the default list):", e)
        names = None
    chain = list(GEMINI_MODELS)
    for m in EXTRA_MODELS:
        if m not in chain and (names is None or m in names):
            chain.append(m)
    if names:  # any newer Gemma model the key offers, largest first, as a last resort
        def size(n):
            g = re.search(r"-(\d+)b", n)
            return int(g.group(1)) if g else 0
        for m in sorted((n for n in names if n.startswith("gemma-") and n.endswith("-it") and n not in chain),
                        key=size, reverse=True):
            if size(m) >= 12:
                chain.append(m)
    GEMINI_MODELS[:] = chain
    log("models in use:", ", ".join(GEMINI_MODELS))
CATEGORIES = ["Tools", "Features", "Guides", "Apps"]

FEEDS = [
    # where new AI tools and features are launched (not general tech news)
    ("Product Hunt", "https://www.producthunt.com/feed?category=artificial-intelligence"),
    ("OpenAI", "https://openai.com/news/rss.xml"),
    ("Google", "https://blog.google/technology/ai/rss/"),
    ("The Verge", "https://www.theverge.com/rss/ai-artificial-intelligence/index.xml"),
    ("TechCrunch", "https://techcrunch.com/category/artificial-intelligence/feed/"),
    # makers posting their own AI tools; each entry links to the tool's own website (readable, unlike Product Hunt pages)
    ("Show HN", "https://hnrss.org/show?q=AI+OR+LLM+OR+GPT+OR+agent&points=15"),
]
# Text of a bot-check or "verify you are human" page: not the tool's page, so it is never used as a source
BLOCK_PAGE = re.compile(r"performing security verification|verify you are human|just a moment\.\.\.|attention required|"
                        r"enable javascript and cookies to continue|checking your browser", re.I)

ROOT = os.path.dirname(os.path.abspath(__file__))
DATA_FILE = os.path.join(ROOT, "articles.json")
REMOVED_FILE = os.path.join(ROOT, "removed.json")
# Khader's list of tools (Google Sheet, shared as "anyone with the link can view"): one row per tool
SHEET_CSV_URL = os.environ.get("SHEET_CSV_URL") or (
    "https://docs.google.com/spreadsheets/d/1OXpgCr3sv6kcZXQb99oHtbrRd24RndRhjDqf8r9VB5A/export?format=csv&gid=0")
QUEUE_FILE = os.path.join(ROOT, "tools_queue.csv")  # tools Claude adds to the repo directly
SHEET_DONE_FILE = os.path.join(ROOT, "sheet_done.json")  # rows already handled (added or skipped, with reason)
MAX_SHEET_PER_RUN = int(os.environ.get("MAX_SHEET_PER_RUN", "3") or "3")  # stories taken off the site: never re-added
PHOTO_DIR = os.path.join(ROOT, "photos")  # one generated picture per article, kept in the repo
MAX_PHOTOS_PER_RUN = int(os.environ.get("MAX_PHOTOS_PER_RUN", "12") or "12")
OUT = os.path.join(ROOT, "_site")
try:  # changes whenever style.css changes, so browsers never keep an old copy
    with open(os.path.join(ROOT, "style.css"), "rb") as _f:
        CSS_VER = hashlib.md5(_f.read()).hexdigest()[:8]
except OSError:
    CSS_VER = "1"
UA = "Mozilla/5.0 (compatible; PracticalAITodayBot/1.0)"
# Google Search Console "HTML tag" code (only the content="..." part); empty until Khader verifies the site.
GSC_TOKEN = os.environ.get("GOOGLE_SITE_VERIFICATION", "").strip()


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



def browser_text(url):
    """The visible text of a page that builds itself with scripts (a plain fetch sees almost nothing).
    Uses the headless browser the workflow already installs; returns "" when it is not there."""
    try:
        from playwright.sync_api import sync_playwright
    except Exception:
        return ""
    try:
        with sync_playwright() as pw:
            b = pw.chromium.launch()
            pg = b.new_page(viewport={"width": 1280, "height": 900})
            pg.goto(url, wait_until="networkidle", timeout=45000)
            pg.wait_for_timeout(2000)
            text = pg.inner_text("body")
            b.close()
        text = re.sub(r"\s+", " ", text).strip()
        return text[:7000]
    except Exception as e:
        log("browser text error", url, e)
        return ""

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
"skip_reason": when "relevant" is false, a few words on why (e.g. "company news", "no usable tool in the source", "page is an error or login screen"), else "",
"product": the tool/app name plus the feature, short and canonical (e.g. "ChatGPT Skydive", "Adobe Photoshop generative AI toggle"),
"tagline": what the tool does for the reader in at most 60 characters, plain words (e.g. "Build phone apps by describing them"),
"price": short price line only as stated, e.g. "Free", "Free + paid plans", "From $20/mo", "Price not stated",
"platforms": list of where it works, only as stated, from: "Web", "Windows", "Mac", "Linux", "iPhone", "Android", "Chrome",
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
    setup_models(key)
    json_body = json.dumps({
        "contents": [{"parts": [{"text": prompt}]}],
        "generationConfig": {"temperature": 0.6, "responseMimeType": "application/json"},
    }).encode()
    # Gemma models have no JSON mode: ask for JSON in words and read the first JSON object of the answer
    plain_body = json.dumps({
        "contents": [{"parts": [{"text": prompt + "\n\nReply with ONE valid JSON object only, no other text."}]}],
        "generationConfig": {"temperature": 0.6},
    }).encode()
    last, limited = None, 0
    skipped = 0
    for model in GEMINI_MODELS:
        if model in EXHAUSTED:
            limited += 1
            continue
        if BUSY.get(model, 0) >= BUSY_LIMIT:
            skipped += 1
            continue
        body = plain_body if model.startswith("gemma") else json_body
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
        for attempt in range(3):
            try:
                raw = fetch(url, timeout=120, data=body, headers={
                    "Content-Type": "application/json", "x-goog-api-key": key})
                data = json.loads(raw)
                # some models (Gemma) send their thinking as separate parts first: keep only the answer
                parts = data["candidates"][0]["content"].get("parts", [])
                text = "".join(p.get("text", "") for p in parts if not p.get("thought")) or \
                    (parts[-1].get("text", "") if parts else "")
                text = re.sub(r"^```(?:json)?|```$", "", text.strip()).strip()
                # the model sometimes adds text after the JSON: read only the first JSON object
                out = json.JSONDecoder().raw_decode(text[text.find("{"):])[0]
                LAST_MODEL[0] = model
                return out
            except urllib.error.HTTPError as e:
                last = f"{model}: HTTP {e.code}"
                log("gemini error", last)
                if e.code == 429:  # this model's free quota is used up: try the next model
                    limited += 1
                    EXHAUSTED.add(model)
                    break
                if e.code in (500, 503):  # overloaded: go to the next model at once; skip it after a few
                    BUSY[model] = BUSY.get(model, 0) + 1
                    break
                if e.code == 404:  # this model was retired or is not offered to this key: drop it for the run
                    limited += 1
                    EXHAUSTED.add(model)
                    break
                if e.code == 400:
                    time.sleep(5)
                    break  # try the next model
                time.sleep(15)
            except Exception as e:
                last = f"{model}: {e}"
                log("gemini error", last)
                BUSY[model] = BUSY.get(model, 0) + 1
                break  # slow or broken answer: move to the next model at once (a retry costs minutes)
    if limited == len(GEMINI_MODELS):  # every model is out of free quota: stop this run, the next run tries again
        raise RuntimeError(f"HTTP 429 (free quota used up) {last}")
    if limited + skipped == len(GEMINI_MODELS):  # nothing left that answers today: stop, the next run tries again
        raise RuntimeError(f"HTTP 429 (every model busy or out of quota) {last}")
    raise RuntimeError(last or "gemini failed")


RESEARCH_PROMPT = """Research this newly launched AI product using Google Search and write plain factual notes
(no marketing, no guessing) for a writer: what it is, who makes it, its official website URL, what it does,
main features, how to start using it (steps), platforms (web/iOS/Android/desktop), price or free plan, and
any limits or availability notes. If you cannot find reliable information, reply with exactly: NOT FOUND.

Product: {title}
Launch blurb: {summary}
Listing page: {link}
"""


GROUNDING_OK = [True]   # switched off for the rest of the run after the first 429 (no free search quota)


def reader(url):
    """A page's readable text through the free r.jina.ai reader, which also renders script-built pages."""
    try:
        txt = fetch("https://r.jina.ai/" + url, timeout=60, headers={"Accept": "text/plain", "X-Return-Format": "text"})
        return txt if isinstance(txt, str) else txt.decode("utf-8", "ignore")
    except Exception as e:
        log("reader error", url, e)
        return ""


def research(it, key):
    """Facts about a tool whose feed entry is only a line long: its listing page and its own website,
    read through a page reader; Google Search grounding only as a last try."""
    notes = ""
    listing = reader(it.get("link", "")) if it.get("link") else ""
    if listing and BLOCK_PAGE.search(listing[:1500]):
        log("listing page shows a bot check, not used:", it.get("link", ""))
        listing = ""
    if listing:
        notes += listing[:4000]
        site = None
        for u in re.findall(r"https?://[^\s)\]\"'<>]+", listing):
            host = urllib.parse.urlparse(u).netloc.lower()
            if host and not any(x in host for x in ("producthunt", "ph-files", "imgix", "jina.ai", "google",
                                                    "twitter", "x.com", "linkedin", "facebook", "youtube",
                                                    "github.com/producthunt", "cloudfront", "apple.com/app")):
                site = u.split("?")[0]
                break
        if site:
            own = reader(site)
            if own and not BLOCK_PAGE.search(own[:1500]):
                notes += "\n\nOFFICIAL WEBSITE (" + site + "):\n" + own[:4000]
    if len(notes) >= 400 or not GROUNDING_OK[0]:
        return notes[:8000]
    body = json.dumps({
        "contents": [{"parts": [{"text": RESEARCH_PROMPT.format(**it)}]}],
        "tools": [{"google_search": {}}],
        "generationConfig": {"temperature": 0.2},
    }).encode()
    setup_models(key)
    for model in [m for m in GEMINI_MODELS if m.startswith("gemini") and m not in EXHAUSTED]:
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
        try:
            data = json.loads(fetch(url, timeout=120, data=body, headers={
                "Content-Type": "application/json", "x-goog-api-key": key}))
            text = "".join(p.get("text", "") for p in data["candidates"][0]["content"]["parts"])
            return notes if "NOT FOUND" in text[:40] else text[:6000]
        except Exception as e:
            log("research error", model, e)
            if "429" not in str(e):
                break
    GROUNDING_OK[0] = False  # no search quota left today: skip search for the rest of the run
    return notes


# ---------------------------------------------------------------- Arabic translation
AR_PROMPT = """Translate this English article for the Arabic edition of a website about new AI tools.
Write clear, natural Modern Standard Arabic for everyday readers. Keep product, company and brand names
in their original Latin spelling (e.g. Claude, Lovable, ChatGPT, Photoshop). Keep every number, price,
currency and date exactly, but translate the words around them (the "price" line too, e.g.
"From $20/mo" becomes "من 20 دولاراً شهرياً", "Price not stated" becomes "السعر غير مذكور"). Do not add or remove facts. In article_html keep exactly the same HTML tags and
structure and translate only the text between the tags.

Return JSON only with these keys: "title", "meta_description" (an Arabic summary of 120-160 characters),
"tagline" (at most 60 characters), "price", "key_takeaways" (list of strings), "article_html",
"product" (the tool's name for the card heading, fully in Arabic letters: write the brand as it sounds in
Arabic and translate any describing words, e.g. "Claude Desktop App Quick Write" becomes
"الكتابة السريعة في تطبيق كلود", "Pollo AI" becomes "بولو للذكاء الاصطناعي"; at most 45 characters),
"tags" (the same tags, translated to short Arabic words).

ARTICLE (JSON):
{article}
"""
MAX_TRANSLATIONS_PER_RUN = int(os.environ.get("MAX_TRANSLATIONS_PER_RUN", "10") or "10")


def add_translations(articles):
    """Translate articles that have no Arabic version yet (free Gemini key). Saved in articles.json."""
    key = os.environ.get("GEMINI_API_KEY", "").strip()
    if not key:
        return 0
    done = 0
    for a in articles:
        if a.get("ar") or done >= MAX_TRANSLATIONS_PER_RUN or time.time() - START > TIME_BUDGET + 240:
            continue
        src = json.dumps({"title": a["title"], "meta_description": a["meta"], "tagline": a.get("tagline", ""),
                          "price": a.get("price", ""), "key_takeaways": a.get("takeaways", []),
                          "product": a.get("product", ""), "tags": a.get("tags", []),
                          "article_html": a["body"]}, ensure_ascii=False)
        try:
            res = gemini(AR_PROMPT.format(article=src), key)
            body = sanitize(res.get("article_html") or "")
            if len(strip_tags(body).split()) < 150 or not res.get("title"):
                raise ValueError("translation too short")
            a["ar"] = {"title": strip_tags(res["title"])[:120],
                       "meta": strip_tags(res.get("meta_description") or "")[:200],
                       "tagline": strip_tags(res.get("tagline") or "")[:80],
                       "price": strip_tags(res.get("price") or "")[:50],
                       "takeaways": [strip_tags(t)[:220] for t in (res.get("key_takeaways") or [])][:5],
                       "body": body,
                       "product": strip_tags(res.get("product") or "")[:60],
                       "tags": [strip_tags(t)[:30] for t in (res.get("tags") or [])][:5]}
            done += 1
            log("translated:", a["slug"])
        except Exception as e:
            log("translation skipped:", a["slug"], e)
            if "429" in str(e):
                break
    if done:
        save_articles(articles)
    return done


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


def read_sheet():
    """Rows from Khader's tool list: name, website, App Store, Google Play, note, reel link."""
    import csv, io
    texts = []
    if os.path.exists(QUEUE_FILE):  # the repo's own list: works without sharing the sheet
        with open(QUEUE_FILE, encoding="utf-8-sig") as f:
            texts.append(f.read())
    try:
        t = fetch(SHEET_CSV_URL, timeout=30).decode("utf-8-sig", "replace")
        if t.lstrip().startswith("<"):
            log("sheet not shared yet; using tools_queue.csv only")
        else:
            texts.append(t)
    except Exception as e:
        log("sheet not readable; using tools_queue.csv only:", e)
    rows, seen = [], set()
    for r in [r for t in texts for r in list(csv.reader(io.StringIO(t)))[1:]]:
        r = (r + [""] * 6)[:6]
        name, url = r[0].strip(), clean_url(r[1].strip())
        if not name or not url:
            continue
        app = r[2].strip() if r[2].strip().startswith("https://apps.apple.com/") else ""
        play = r[3].strip() if r[3].strip().startswith("https://play.google.com/") else ""
        if url in seen:
            continue
        seen.add(url)
        rows.append({"name": name[:80], "url": url, "app_store": app, "play": play, "note": r[4].strip()})
    # Khader's own picks come first; then the tools from our Shorts (their viewers land on the article)
    for w in wamda_short_rows():
        if w["url"] not in seen:
            seen.add(w["url"])
            rows.append(w)
    return rows


def add_from_sheet(articles, key, used_slugs, now):
    done = {}
    if os.path.exists(SHEET_DONE_FILE):
        with open(SHEET_DONE_FILE, encoding="utf-8") as f:
            done = json.load(f)
    added = 0
    for row in read_sheet():
        rkey = row["url"].rstrip("/").lower()
        if rkey in done or added >= MAX_SHEET_PER_RUN or time.time() - START > TIME_BUDGET:
            continue
        iid = hashlib.sha1(("sheet:" + rkey).encode()).hexdigest()[:16]
        it = {"title": row["name"], "link": row["url"], "summary": row["note"],
              "source": urllib.parse.urlparse(row["url"]).netloc.replace("www.", "")}
        signal.signal(signal.SIGALRM, _alarm)
        signal.alarm(300)
        try:
            ok = add_one(it, iid, key, articles, used_slugs, now, manual=row)
            done[rkey] = {"name": row["name"], "date": now.date().isoformat(),
                          "result": "added" if ok else "skipped: " + row.get("reason", "the page did not show a usable AI tool")}
            if ok:
                added += 1
                save_articles(articles)
                time.sleep(8)
        except ItemTimeout:
            log("skip (timed out):", row["name"])
        except RuntimeError as e:
            if "HTTP 429" in str(e):
                break
        finally:
            signal.alarm(0)
        with open(SHEET_DONE_FILE, "w", encoding="utf-8") as f:
            json.dump(done, f, ensure_ascii=False, indent=1)
    return added


# Headline words of company, money, legal, security and opinion stories. The site only covers new tools and
# features, so these are skipped without spending the free model quota on them.
NEWS_WORDS = re.compile(r"\b(acquir\w*|acquisition|lawsuit|sues?|sued|court|judge|funding|raises?|valuation|ipo|"
                        r"investors?|layoffs?|ceo|founder|hack\w*|breach|attack\w*|cyber\w*|scam\w*|study|"
                        r"researchers?|report(s|ed|edly)?|says|warns?|federal|government|regulat\w*|policy|"
                        r"election|why|opinion|year in review|employees|stocks?|shares|earnings|poet\w*)\b", re.I)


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
    added = add_from_sheet(articles, key, used_slugs, now) if MAX_NEW_PER_RUN > 0 else 0  # Khader's picks first
    items = [i for i in read_feeds() if i["date"] and (now - i["date"]).days <= MAX_AGE_DAYS]
    items.sort(key=lambda i: i["date"], reverse=True)
    for it in items:
        if added >= MAX_NEW_PER_RUN or time.time() - START > TIME_BUDGET:
            break
        iid = hashlib.sha1(it["link"].encode()).hexdigest()[:16]
        nt = norm_title(it["title"])
        if iid in seen_ids or any(similar(nt, s) for s in seen_titles):
            continue
        seen_ids.add(iid)
        seen_titles.append(nt)
        if it["source"] != "Product Hunt" and NEWS_WORDS.search(it["title"]):
            log("skip (company or general news, no model call):", it["title"])
            continue
        signal.signal(signal.SIGALRM, _alarm)
        signal.alarm(300)  # hard limit per story, so one slow site or API call can't stall the run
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


MANUAL_NOTE = """
EDITOR'S CHOICE: the site editor picked this tool himself. Set "relevant" to true if the source shows a real AI
tool, app or feature that an ordinary person can use or sign up for now, even if it is not brand new. Set it to
false only if the page is not about an AI tool, is unreachable/empty, or the tool is not available to the public.
Editor's note (may be empty, use only as a hint, never as a fact): {note}
"""


EXPAND_NOTE = """

YOUR FIRST DRAFT WAS TOO SHORT ({words} words). Write the whole JSON again with article_html of 550 to 850
words: explain each step and each feature from the source in more detail, add the three concrete examples,
and fill every section. Still use ONLY facts from the source above, never invent anything.
First draft (for reference):
{draft}
"""


def add_one(it, iid, key, articles, used_slugs, now, manual=None):
        page = source_text(it["link"])
        if BLOCK_PAGE.search(page[:1500]):
            page = ""
        if len(page) < 400 and manual is not None:  # an editor's pick: read the page in the browser too
            shown = browser_text(it["link"])
            if len(shown) > len(page):
                log("read with the browser:", it["title"], len(shown), "chars")
                page = shown
        if len(page) < 400 and manual is not None and len(it["summary"]) >= 300:
            # the site blocks automatic readers; the editor read the official page in a browser and wrote down its facts
            log("using the editor's notes from the official page:", it["title"])
            page = "EDITOR'S NOTES, WRITTEN WHILE READING THE OFFICIAL PAGE IN A BROWSER: " + it["summary"]
            it = dict(it, summary="")
        if len(page) < 400 and len(it["summary"]) < 200:
            found = research(it, key)  # short feed entry (e.g. Product Hunt): look the tool up first
            if len(found) < 400:
                log("skip (too little source text, nothing found):", it["title"])
                return False
            log("researched (listing + website):", it["title"])
            page = found
        prompt = PROMPT.format(site=SITE_NAME, cats=", ".join(CATEGORIES), source=it["source"],
                               title=it["title"], summary=it["summary"], page=page)
        if manual is not None:
            prompt += MANUAL_NOTE.format(note=(manual.get("note") or "")[:300])
        try:
            res = gemini(prompt, key)
        except Exception as e:
            log("skip (gemini):", it["title"], e)
            if "HTTP 429" in str(e):
                raise RuntimeError("HTTP 429")
            return False
        body = sanitize(res.get("article_html", ""))
        relevant = res.get("relevant") is True or str(res.get("relevant")).strip().lower() == "true"
        words = len(strip_tags(body).split())
        if relevant and 150 <= words < 400:
            # the smaller free models often write too short: ask once for a fuller version from the same facts
            log(f"short draft ({words} words by {LAST_MODEL[0]}), asking for a fuller version:", it["title"])
            try:
                more = gemini(prompt + EXPAND_NOTE.format(words=words, draft=body[:6000]), key)
                body2 = sanitize(more.get("article_html", ""))
                if len(strip_tags(body2).split()) > words:
                    res.update({k: v for k, v in more.items() if v})
                    body, words = body2, len(strip_tags(body2).split())
            except Exception as e:
                log("expand error:", e)
                if "HTTP 429" in str(e):
                    raise RuntimeError("HTTP 429")
        if not relevant or words < 400:
            log(f"skip (not relevant / too short: relevant={res.get('relevant')!r}, {words} words, by {LAST_MODEL[0]}):", it["title"])
            if res.get("skip_reason"):
                log("   why:", str(res.get("skip_reason"))[:120], "| source starts:", re.sub(r"\s+", " ", page[:140]))
            return False
        product = strip_tags(res.get("product") or "")[:80]
        if already_covered(product, articles):
            log("skip (tool already covered):", product)
            if manual is not None:
                manual["reason"] = "already on the site"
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
            "tool_url": (manual or {}).get("url") or clean_url(res.get("official_url")),
            "app_store_url": (manual or {}).get("app_store", ""),
            "play_url": (manual or {}).get("play", ""),
            "tagline": strip_tags(res.get("tagline") or "")[:70],
            "price": strip_tags(res.get("price") or "Price not stated")[:40],
            "platforms": [strip_tags(x)[:12] for x in (res.get("platforms") or [])][:7],
            "meta": strip_tags(res.get("meta_description", ""))[:170],
            "category": cat,
            "tags": [strip_tags(t)[:30] for t in (res.get("tags") or [])][:5],
            "takeaways": [strip_tags(t)[:200] for t in (res.get("key_takeaways") or [])][:4],
            "body": body,
            "source_title": it["title"], "source_url": it["link"], "source_name": it["source"],
            "published": now.replace(microsecond=0).isoformat(),
        })
        if not articles[-1]["tool_url"]:
            found = find_official_links(product, it["link"]) or {"url": "", "app_store": "", "play": ""}
            articles[-1].update({"tool_url": found["url"], "url_checked": True})
            articles[-1]["app_store_url"] = articles[-1]["app_store_url"] or found["app_store"]
            articles[-1]["play_url"] = articles[-1]["play_url"] or found["play"]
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


def photo2_path(a):
    """The second, in-article picture (a different page of the tool, or further down its page)."""
    return os.path.join(PHOTO_DIR, f"{a['slug']}-2.jpg")


SKIP_LINK_HOSTS = ("theverge.com", "techcrunch.com", "producthunt.com", "twitter.com", "x.com", "facebook.com",
                   "instagram.com", "linkedin.com", "youtube.com", "tiktok.com", "reddit.com", "threads.net",
                   "bsky.app", "amazon.com/dp", "amzn.to", "linktwin.co", "google.com/url", "voxmedia.com",
                   "vox.com", "wikipedia.org", "bloomberg.com", "reuters.com", "doubleclick.net", "disqus.com")


class _Links(HTMLParser):
    def __init__(self):
        super().__init__()
        self.links, self._href, self._txt = [], None, []

    def handle_starttag(self, tag, attrs):
        if tag == "a":
            self._href, self._txt = dict(attrs).get("href"), []

    def handle_endtag(self, tag):
        if tag == "a" and self._href:
            self.links.append((self._href, " ".join(self._txt).strip()))
            self._href = None

    def handle_data(self, data):
        if self._href is not None:
            self._txt.append(data)


def find_official_links(product, source_url):
    """Read the news story and pick the link it gives to the maker's own site (and app-store pages)."""
    out = {"url": "", "app_store": "", "play": ""}
    if not source_url:
        return out
    try:
        raw = fetch(source_url).decode("utf-8", "ignore")
    except Exception as e:
        log("official link: could not read", source_url, e)
        return None
    p = _Links()
    try:
        p.feed(raw)
    except Exception:
        pass
    words = [w for w in re.split(r"[^a-z0-9]+", (product or "").lower()) if len(w) > 2 and w not in
             ("the", "and", "app", "for", "new", "mobile", "integration", "update", "version", "feature")]
    src_host = urllib.parse.urlparse(source_url).netloc.replace("www.", "")
    best, best_score = "", 0
    for href, txt in p.links:
        href = (href or "").strip()
        if not href.startswith("https://"):
            continue
        host = urllib.parse.urlparse(href).netloc.lower().replace("www.", "")
        if src_host and src_host in host:
            continue
        if host.startswith("apps.apple.com") and not out["app_store"]:
            if any(w in (href + " " + txt).lower() for w in words):
                out["app_store"] = href.split("?")[0]
            continue
        if host.startswith("play.google.com") and not out["play"]:
            if any(w in (href + " " + txt).lower() for w in words):
                out["play"] = href
            continue
        if any(k in href.lower() for k in SKIP_LINK_HOSTS):
            continue
        score = sum(3 for w in words if w in host) + sum(1 for w in words if w in txt.lower())
        if score > best_score:
            best, best_score = href, score
    out["url"] = clean_url(best.split("#")[0]) if best_score >= 2 else ""
    return out


def fill_official_links(articles, limit=6):
    """Articles from news sites often come without the tool's own link: find it once, from the story."""
    done = 0
    for a in articles:
        if done >= limit or a.get("tool_url") or a.get("url_checked"):
            continue
        found = find_official_links(a.get("product"), a.get("source_url"))
        if found is None:
            continue  # try again next run
        a["url_checked"] = True
        if found["url"]:
            a["tool_url"] = found["url"]
            log("official link:", a["slug"], "->", found["url"])
        if found["app_store"] and not a.get("app_store_url"):
            a["app_store_url"] = found["app_store"]
        if found["play"] and not a.get("play_url"):
            a["play_url"] = found["play"]
        done += 1
    return done


def og_image(url):
    """The share picture a company publishes for its own page (used only if a screenshot is impossible)."""
    try:
        raw = fetch(url).decode("utf-8", "ignore")
    except Exception:
        return ""
    m = (re.search(r'<meta[^>]+property=["\']og:image(?::secure_url)?["\'][^>]+content=["\']([^"\']+)', raw, re.I)
         or re.search(r'<meta[^>]+content=["\']([^"\']+)["\'][^>]+property=["\']og:image', raw, re.I))
    if not m:
        return ""
    return urllib.parse.urljoin(url, html.unescape(m.group(1)))


def save_credit(slug, info):
    c = load_credits()
    c[slug] = info
    with open(CREDITS_FILE, "w", encoding="utf-8") as f:
        json.dump(c, f, ensure_ascii=False, indent=1)


def try_og_fallback(a):
    for target in shot_targets(a):
        img = og_image(target)
        if not img:
            continue
        try:
            data = fetch(img)
            with open(photo_path(a), "wb") as f:
                f.write(data)
            shrink(photo_path(a))
            if looks_useful(photo_path(a)):
                save_credit(a["slug"], {"kind": "official",
                                        "domain": urllib.parse.urlparse(target).netloc.replace("www.", ""),
                                        "page": target})
                log("official picture:", a["slug"], "<-", img)
                return True
            os.remove(photo_path(a))
        except Exception as e:
            log("official picture failed:", img, e)
            if os.path.exists(photo_path(a)):
                os.remove(photo_path(a))
    return False


def _shoot(ctx, target, path, scroll=0):
    """Open a page in the headless browser and save a screenshot; False if blocked, empty or broken."""
    page = ctx.new_page()
    try:
        page.goto(target, wait_until="domcontentloaded", timeout=45000)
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
            log("blocked or empty page, no screenshot:", target)
            return False
        if scroll:
            height = page.evaluate("document.body.scrollHeight") or 0
            if height < 720 + scroll // 2:
                return False
            page.evaluate(f"window.scrollTo(0, {scroll})")
            page.wait_for_timeout(2500)
        page.screenshot(path=path, type="jpeg", quality=85)
        if not looks_useful(path):
            os.remove(path)
            log("screenshot looked empty:", target)
            return False
        return True
    except Exception as e:
        log("screenshot failed:", target, e)
        if os.path.exists(path):
            os.remove(path)
        return False
    finally:
        page.close()


def too_similar(p1, p2):
    """True when the second picture is (almost) the same as the main one, e.g. a page that did not scroll."""
    try:
        from PIL import Image, ImageChops, ImageStat
        a = Image.open(p1).convert("L").resize((160, 90))
        b = Image.open(p2).convert("L").resize((160, 90))
        return ImageStat.Stat(ImageChops.difference(a, b)).mean[0] < 12
    except Exception:
        return False


def add_photos(articles):
    """Give each article real pictures of the tool, taken with a headless browser (made by us, so no
    copyright problem): a main screenshot of the tool's official page, and a second one for inside the
    article (another official page, or further down the same page). If every page blocks the browser,
    the company's own share picture is used, with credit. Saved once in photos/."""
    todo = [a for a in articles if shot_targets(a) and
            not (os.path.exists(photo_path(a)) and os.path.exists(photo2_path(a)))
            and not a.get("photo2_tried")][:MAX_PHOTOS_PER_RUN]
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
            targets = shot_targets(a)
            hero_from = None
            if not os.path.exists(photo_path(a)):
                for t in targets:
                    if _shoot(ctx, t, photo_path(a)):
                        hero_from, made = t, made + 1
                        log("screenshot:", a["slug"], "<-", t)
                        break
                if not os.path.exists(photo_path(a)) and try_og_fallback(a):
                    made += 1
            if not os.path.exists(photo2_path(a)):
                first = hero_from or targets[0]
                # only real pages about the tool (not a bare home page of a big site like github.com)
                explicit = [u for u in (a.get("tool_url"), a.get("source_url"), *(a.get("extra_pages") or []))
                            if u and not any(n in u for n in NEWS_SITES)]
                others = [t for t in explicit if t.rstrip("/") != first.rstrip("/")]
                ok = any(_shoot(ctx, t, photo2_path(a)) for t in others[:2])
                if not ok:
                    ok = _shoot(ctx, hero_from or targets[0], photo2_path(a), scroll=760)
                if ok and os.path.exists(photo_path(a)) and too_similar(photo_path(a), photo2_path(a)):
                    os.remove(photo2_path(a))
                    ok = False
                    log("second screenshot same as the first, dropped:", a["slug"])
                if ok:
                    made += 1
                    log("second screenshot:", a["slug"])
                a["photo2_tried"] = True
        browser.close()
    return made


NEWS_SITES = ("theverge.com", "techcrunch.com", "producthunt.com", "reuters.com", "bloomberg.com")


def shot_targets(a):
    """Pages to try for the article's picture: the tool's page, its home page, an official source page."""
    from urllib.parse import urlsplit
    out = []
    for u in (a.get("tool_url"), a.get("source_url"), *(a.get("extra_pages") or [])):
        if not u or any(n in u for n in NEWS_SITES):
            continue
        p = urlsplit(u)
        for t in (u, f"{p.scheme}://{p.netloc}/"):
            if t not in out:
                out.append(t)
    return out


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
    if c and c.get("kind") == "official":
        return f'<p class="photo-credit">{T("Image")}: {E(c.get("domain") or "")}</p>'
    if not c:
        dom = urllib.parse.urlparse(a.get("tool_url") or "").netloc.replace("www.", "")
        return f'<p class="photo-credit">{T("Screenshot")}: {E(dom)}</p>' if dom else ""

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
    return cover_rel(a) or (f"images/{a['slug']}.jpg" if os.path.exists(photo_path(a)) else f"images/{a['slug']}.svg")


# ---------------------------------------------------------------- videos
# One explainer video per language from YouTube (embedding is allowed and free): an English video on the
# English page, an Arabic video on the Arabic page. Found by reading YouTube's public search page (no key),
# kept only if the title names the tool, the language matches, it is recent and the owner allows embedding.
YT_UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
                       "Chrome/131.0 Safari/537.36", "Cookie": "CONSENT=YES+1; SOCS=CAI"}
GENERIC_WORDS = {"the", "and", "app", "for", "new", "mobile", "integration", "update", "version", "feature",
                 "features", "tool", "plugin", "agent", "model", "models", "with", "your", "live", "chat", "video"}
AR_RE = re.compile(r"[\u0600-\u06ff]")


def _walk(o, key):
    if isinstance(o, dict):
        if key in o:
            yield o[key]
        for v in o.values():
            yield from _walk(v, key)
    elif isinstance(o, list):
        for v in o:
            yield from _walk(v, key)


def youtube_search(query, lang):
    url = ("https://www.youtube.com/results?sp=EgIQAQ%253D%253D&search_query=" + urllib.parse.quote(query)
           + ("&hl=ar&gl=JO" if lang == "ar" else "&hl=en&gl=US"))
    raw = fetch(url, headers={**YT_UA, "Accept-Language": "ar,en;q=0.5" if lang == "ar" else "en-US,en;q=0.9"}).decode("utf-8", "ignore")
    m = re.search(r"var ytInitialData = (\{.*?\});</script>", raw) or re.search(r'ytInitialData"\] = (\{.*?\});', raw)
    if not m:
        return []
    out = []
    for v in _walk(json.loads(m.group(1)), "videoRenderer"):
        try:
            out.append({
                "id": v["videoId"],
                "title": "".join(r.get("text", "") for r in v["title"]["runs"]),
                "channel": "".join(r.get("text", "") for r in (v.get("ownerText") or {}).get("runs", [])),
                "length": (v.get("lengthText") or {}).get("simpleText", ""),
                "age": (v.get("publishedTimeText") or {}).get("simpleText", ""),
            })
        except Exception:
            continue
    return out


def _age_days(text):
    """'3 days ago' / 'منذ 3 أيام' -> days (None when unknown)."""
    t = (text or "").lower()
    short = re.search(r"(\d+)\s*(mo|min|h|d|w|y)\b", t)  # YouTube's short English form: '8d ago', '5mo ago'
    if short:
        return int(short.group(1)) * {"mo": 30, "min": 0, "h": 0, "d": 1, "w": 7, "y": 365}[short.group(2)]
    n = re.search(r"\d+", t)
    n = int(n.group()) if n else 1
    for words, days in ((("minute", "hour", "دقيق", "ساع"), 0), (("day", "يوم", "أيام", "ايام"), 1),
                        (("week", "أسبوع", "أسابيع", "اسبوع"), 7), (("month", "شهر", "أشهر"), 30),
                        (("year", "سنة", "سنوات", "عام"), 365)):
        if any(w in t for w in words):
            return n * days
    return None


def _seconds(length):
    parts = [int(x) for x in re.findall(r"\d+", length or "")]
    total = 0
    for p in parts:
        total = total * 60 + p
    return total


def _name_ok(title, a, lang):
    t = title.lower()
    words = [w for w in re.split(r"[^a-z0-9]+", (a.get("product") or "").lower()) if len(w) > 2]
    key = a.get("video_terms") or [w for w in words if w not in GENERIC_WORDS] or words
    if not key:
        return False
    if sum(w in t for w in key) >= (len(key) if len(key) <= 2 else 2):
        return True
    if lang == "ar":  # the Arabic name, e.g. "بروتون ترانسليت"
        ar_words = [w for w in re.split(r"\s+", ((a.get("ar") or {}).get("product") or "")) if len(w) > 2]
        ar_key = [w for w in ar_words if w not in ("تطبيق", "أداة", "ميزة", "في", "من", "تحديث")]
        return bool(ar_key) and ar_key[0] in title
    return False


def embeddable(vid):
    try:
        fetch(f"https://www.youtube.com/oembed?format=json&url=https://www.youtube.com/watch?v={vid}", headers=YT_UA)
        return True
    except Exception:
        return False


def pick_video(a, lang):
    product = a.get("product") or ""
    if lang == "ar":
        ar_name = (a.get("ar") or {}).get("product") or ""
        queries = [f"شرح {product}", f"{product} بالعربي"] + ([f"شرح {ar_name}"] if ar_name else [])
    else:
        queries = [f"{product} how to use", f"{product}"]
    seen = set()
    for q in queries:
        try:
            results = youtube_search(q, lang)
        except Exception as e:
            log("youtube search failed:", q, e)
            return None  # try again next run
        stats = {"results": len(results), "lang": 0, "age/length": 0, "name": 0, "embed": 0}
        for v in results[:15]:
            if v["id"] in seen:
                continue
            seen.add(v["id"])
            title = v["title"]
            arabic = len(AR_RE.findall(title)) >= 4
            if (lang == "ar") != arabic:
                stats["lang"] += 1
                continue
            age, secs = _age_days(v["age"]), _seconds(v["length"])
            if age is None or age > 90 or not (45 <= secs <= 40 * 60):
                stats["age/length"] += 1
                if stats["age/length"] <= 2:
                    log("  skip age/length:", repr(v["age"]), repr(v["length"]), v["title"][:60])
                continue
            if not _name_ok(title, a, lang):
                stats["name"] += 1
                continue
            if not embeddable(v["id"]):
                stats["embed"] += 1
                continue
            return {"id": v["id"], "title": title[:140], "channel": v["channel"][:80]}
        log("  video search", lang, repr(q), stats)
    return {}


def add_videos(articles, limit=30):
    """Look for missing videos; a language with no good video yet is tried again every 2 days, 5 times."""
    today = dt.date.today()
    searches = 0
    for a in articles:
        for lang in ("en", "ar"):
            field = f"video_{lang}"
            if a.get(field) or searches >= limit:
                continue
            tries = a.get(f"{field}_tries", 0)
            last = a.get(f"{field}_last")
            if tries >= 5 or (last and (today - dt.date.fromisoformat(last)).days < 2):
                continue
            searches += 1
            got = pick_video(a, lang)
            if got is None:
                continue
            a[f"{field}_tries"], a[f"{field}_last"] = tries + 1, today.isoformat()
            if got:
                a[field] = got
                log(f"video {lang}:", a["slug"], "->", got["id"], got["title"], "|", got["channel"])
            else:
                log(f"no {lang} video yet:", a["slug"])
    return searches


# ---------------------------------------------------------------- our own Shorts (Wamda AI)
WAMDA_CHANNEL_ID = "UCjT3JoGw0iFTzLsmp3FKU9w"
WAMDA_URL = "https://www.youtube.com/@WamdaAI_AR"


def _host_path(url):
    u = urllib.parse.urlparse(url or "")
    h = (u.netloc or "").lower().split(":")[0]
    return (h[4:] if h.startswith("www.") else h), (u.path or "/").rstrip("/")


_WAMDA_ROOT = []


def _wamda_feed():
    """The ومضة channel's public feed (no key, no quota), fetched once per build."""
    if _WAMDA_ROOT:
        return _WAMDA_ROOT[0]
    root = None
    for attempt, feed in enumerate([f"channel_id={WAMDA_CHANNEL_ID}", f"playlist_id=UU{WAMDA_CHANNEL_ID[2:]}"] * 2):
        try:
            root = ET.fromstring(fetch(f"https://www.youtube.com/feeds/videos.xml?{feed}", headers=YT_UA))
            break
        except Exception as exc:  # noqa: BLE001 - a bonus, never a reason to fail the build
            log("wamda feed:", feed, exc)
            time.sleep(3 + attempt * 3)
    _WAMDA_ROOT.append(root)
    return root


def wamda_short_rows():
    """Growth plan (Dec 31, Khader approved): every ومضة Short gets a companion how-to article.
    Rows in the same shape as read_sheet(), from the official link each Short's description gives."""
    try:
        root = _wamda_feed()
    except Exception as exc:  # noqa: BLE001
        log("wamda rows:", exc)
        return []
    if root is None:
        return []
    ns = {"a": "http://www.w3.org/2005/Atom", "m": "http://search.yahoo.com/mrss/"}
    rows = []
    for e in root.findall("a:entry", ns):
        desc = e.findtext("m:group/m:description", "", ns) or ""
        m = re.search(r"المصدر الرسمي[^\n]*?(https?://\S+)", desc)
        if not m:
            continue
        url = clean_url(m.group(1).rstrip(").,،").split("?")[0].split("#")[0])
        host = urllib.parse.urlparse(url).netloc.replace("www.", "")
        if not host or any(h in host for h in ("youtube.", "youtu.be", "github.io", "instagram.", "tiktok.")):
            continue
        rows.append({"name": host.split(".")[0].capitalize()[:80], "url": url, "app_store": "", "play": "",
                     "note": "From the ومضة AI Short: " + (e.findtext("a:title", "", ns) or "")[:120]})
    return rows


def add_own_shorts(articles):
    """Put the channel's own Short about the same tool on the Arabic article (in place of a stranger's video).
    Matched by the article's link, or the tool's official page, written in the Short's description.
    Uses the channel's public feed: no key, no quota. Returns how many articles changed."""
    root = _wamda_feed()
    if root is None:
        return 0  # no guessing by search: other channels share the name
    ns = {"a": "http://www.w3.org/2005/Atom", "yt": "http://www.youtube.com/xml/schemas/2015",
          "m": "http://search.yahoo.com/mrss/"}
    shorts = []
    for e in root.findall("a:entry", ns):
        vid = e.findtext("yt:videoId", "", ns)
        desc = e.findtext("m:group/m:description", "", ns) or ""
        if vid:
            shorts.append({"id": vid, "title": e.findtext("a:title", "", ns), "desc": desc,
                           "links": re.findall(r"https?://\S+", desc)})
    changed = 0
    for a in articles:
        if not a.get("ar"):
            continue
        th, tp = _host_path(a.get("tool_url", ""))
        for sh in shorts:  # newest first
            hit = f"/articles/{a['slug']}.html" in sh["desc"]
            if not hit and th:
                for link in sh["links"]:
                    lh, lp = _host_path(link)
                    if lh and (lh == th or lh.endswith("." + th) or th.endswith("." + lh)) and (lp == tp or not lp or not tp):
                        if "khaderhammad1983-crypto.github.io" not in lh:
                            hit = True
                            break
            if hit:
                got = {"id": sh["id"], "title": sh["title"], "channel": "ومضة AI"}
                if (a.get("wamda_short") or {}).get("id") != sh["id"]:
                    a["wamda_short"] = got
                    changed += 1
                    log("wamda short:", a["slug"], "->", sh["id"], sh["title"])
                break
    return changed



def video_block(a, root):
    own = LANG == "ar" and isinstance(a.get("wamda_short"), dict) and a["wamda_short"].get("id")
    v = a["wamda_short"] if own else a.get("video_ar" if LANG == "ar" else "video_en")
    if not v or not isinstance(v, dict) or not v.get("id"):
        return ""
    vid = E(v["id"])
    frame = (f"<iframe src=&quot;https://www.youtube-nocookie.com/embed/{vid}?autoplay=1&amp;rel=0&quot; "
             f"title=&quot;{E(E(v.get('title', '')))}&quot; allow=&quot;autoplay; encrypted-media; picture-in-picture&quot; "
             f"allowfullscreen></iframe>")
    head = "شاهد الشرح بالفيديو" if LANG == "ar" else "Watch it in action"
    via = "فيديو من يوتيوب" if LANG == "ar" else "Video on YouTube"
    return (f'<figure class="video"><h3>{head}</h3><a class="yt" href="https://www.youtube.com/watch?v={vid}" '
            f'target="_blank" rel="noopener" onclick="this.outerHTML=\'{frame}\';return false;">'
            f'<img src="https://i.ytimg.com/vi/{vid}/hqdefault.jpg" alt="{E(v.get("title", ""))}" loading="lazy" '
            f'width="480" height="360"><span class="play" aria-hidden="true"></span></a>'
            + (f'<figcaption>{E(v.get("title", ""))} &middot; فيديو قصير من قناتنا '
               f'<a href="{WAMDA_URL}?sub_confirmation=1" target="_blank" rel="noopener">ومضة AI &ndash; اشترك</a></figcaption></figure>'
               if own else
               f'<figcaption>{E(v.get("title", ""))} &middot; {via}: {E(v.get("channel", ""))}</figcaption></figure>'))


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
    title, ar = L(a, "title"), LANG == "ar"
    lines = textwrap.wrap(title, 30)[:2]
    if len(textwrap.wrap(title, 30)) > 2:
        lines[-1] = lines[-1].rstrip(" ,.:;") + "…"
    y0 = 630 - 150 - 66 * (len(lines) - 1)  # keep clear of the bottom, which small cards crop
    font = ("font-family=\"Tajawal,Noto Sans Arabic,Segoe UI,Tahoma,Arial,sans-serif\" direction=\"rtl\" "
            "text-anchor=\"start\"") if ar else "font-family=\"Inter,Segoe UI,DejaVu Sans,Arial,sans-serif\""
    x = 1070 if ar else 130
    label = f'{CL(a["category"])} · الذكاء الاصطناعي العملي' if ar else f'{a["category"].upper()} · PRACTICAL AI TODAY'

    out = (f'<rect x="0" y="{y0 - 150}" width="1200" height="{630 - y0 + 150}" fill="#020617" fill-opacity=".35"/>'
           f'<text x="{x}" y="{y0 - 75}" {font} font-size="26" font-weight="700" letter-spacing="{0 if ar else 4}" '
           f'fill="#fff" fill-opacity=".85">{E(label)}</text>')
    for i, line in enumerate(lines):
        out += (f'<text x="{x}" y="{y0 + 66 * i}" {font} font-size="56" font-weight="800" '
                f'fill="#fff">{E(line)}</text>')
    return out


def ad_slot(name):
    if ADSENSE_CLIENT:
        return (f'<div class="ad"><ins class="adsbygoogle" style="display:block" data-ad-client="{E(ADSENSE_CLIENT)}" '
                f'data-ad-format="auto" data-full-width-responsive="true"></ins>'
                f'<script>(adsbygoogle=window.adsbygoogle||[]).push({{}});</script></div>')
    return f'<!-- ad slot: {name} -->'


def site_name():
    return AR_NAME if LANG == "ar" else SITE_NAME


def site_tagline():
    return AR_TAGLINE if LANG == "ar" else SITE_TAGLINE


def logo(root):
    return (f'<a class="logo" href="{root}index.html" aria-label="{E(site_name())}">{LOGO_SVG}'
            + (f'<span>الذكاء الاصطناعي <b>العملي</b></span></a>' if LANG == "ar" else
               f'<span>Practical<b>AI</b>Today</span></a>'))


def page(title, desc, body, root, path, extra_head="", active=""):
    canonical = (f"{SITE_URL}/ar/{path}" if LANG == "ar" else f"{SITE_URL}/{path}") if SITE_URL else ""
    ads = (f'<script async src="https://pagead2.googlesyndication.com/pagead/js/adsbygoogle.js?client={E(ADSENSE_CLIENT)}" '
           f'crossorigin="anonymous"></script>') if ADSENSE_CLIENT else ""
    nav = "".join(f'<a href="{root}category/{c.lower()}.html"{" class=on" if c == active else ""}>{CL(c)}</a>'
                  for c in CATEGORIES)
    cats = "".join(f'<li><a href="{root}category/{c.lower()}.html">{CL(c)}</a></li>' for c in CATEGORIES)
    # the same page in the other language (articles without a translation point to the other home page)
    slug = path[len("articles/"):-len(".html")] if path.startswith("articles/") else ""
    other_path = path if (not slug or slug in AR_SLUGS) else ""
    if LANG == "ar":
        switch = f'<a class="lang" href="{root}../{other_path}" hreflang="en" lang="en">English</a>'
    else:
        switch = (f'<a class="lang" href="{root}ar/{other_path}" hreflang="ar" lang="ar">العربية</a>'
                  if AR_SLUGS else "")
    en_url = f"{SITE_URL}/{path}" if SITE_URL else ""
    ar_url = f"{SITE_URL}/ar/{path}" if SITE_URL else ""
    alternates = (f'<link rel="alternate" hreflang="en" href="{E(en_url)}">'
                  f'<link rel="alternate" hreflang="ar" href="{E(ar_url)}">'
                  f'<link rel="alternate" hreflang="x-default" href="{E(en_url)}">\n'
                  if SITE_URL and AR_SLUGS and (not slug or slug in AR_SLUGS) else "")
    font = ('<link rel="preconnect" href="https://fonts.googleapis.com">'
            '<link rel="stylesheet" href="https://fonts.googleapis.com/css2?family=IBM+Plex+Sans+Arabic:wght@400;600;700&display=swap">\n'
            if LANG == "ar" else "")
    today = dt.date.today().strftime("%A, %B %d, %Y")
    return f"""<!doctype html>
<html lang="{LANG}" dir="{'rtl' if LANG == 'ar' else 'ltr'}">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
{f'<meta name="google-site-verification" content="{E(GSC_TOKEN)}">' if GSC_TOKEN and not path.startswith(("articles/", "ar/")) else ''}
<title>{E(title)}</title>
<meta name="description" content="{E(desc)}">
{f'<link rel="canonical" href="{E(canonical)}">' if canonical else ''}
<meta property="og:title" content="{E(title)}">
<meta property="og:description" content="{E(desc)}">
<meta property="og:site_name" content="{E(site_name())}">
<meta property="og:locale" content="{'ar_AR' if LANG == 'ar' else 'en_US'}">
{f'<meta property="og:url" content="{E(canonical)}">' if canonical else ''}
<meta name="twitter:title" content="{E(title)}">
<meta name="twitter:description" content="{E(desc)}">
<link rel="manifest" href="{root}{'../' if LANG == 'ar' else ''}manifest.webmanifest">
<link rel="apple-touch-icon" href="{root}{'../' if LANG == 'ar' else ''}logo-512.png">
<link rel="preconnect" href="https://www.google.com">
<meta name="color-scheme" content="dark">
<meta name="theme-color" content="#0b0f1c">
<link rel="icon" href="{root}favicon.svg" type="image/svg+xml">
<link rel="stylesheet" href="{root}style.css?v={CSS_VER}">
<link rel="alternate" type="application/rss+xml" title="{E(SITE_NAME)}" href="{root}{'../' if LANG == 'ar' else ''}feed.xml">
{alternates}{font}
{extra_head}{ads}
</head>
<body>
<div class="topbar"><div class="wrap"><span>{today}</span><span>{E(site_tagline())}</span></div></div>
<header class="site-head"><div class="wrap head-row">
{logo(root)}
<nav class="nav" aria-label="{T('Sections')}">{nav}{switch}</nav>
<div class="social" aria-label="{T('Follow us')}">{"".join(f'<a class="so so-{k}" href="{h}" target="_blank" rel="noopener" title="{E(nar if LANG == "ar" else n)}" aria-label="{E(nar if LANG == "ar" else n)}">{icon(k, 20)}</a>' for k, n, nar, h in FOLLOW)}</div>
</div></header>
<main class="wrap">
{body}
</main>
<footer class="site-foot"><div class="wrap">
<div class="foot-grid">
<div class="foot-brand">{logo(root)}<p>{E(site_tagline())} {"شروحات عملية وواضحة لأحدث أدوات الذكاء الاصطناعي، مع رابط لكل مصدر أصلي." if LANG == "ar" else "Clear, practical guides to the newest AI tools and ideas, with a link to every original source."}</p></div>
<div><h4>{T('Sections')}</h4><ul>{cats}</ul></div>
<div><h4>{T('Site')}</h4><ul><li><a href="{root}about.html">{T('About')}</a></li><li><a href="{root}contact.html">{T('Contact')}</a></li>
<li><a href="{root}privacy.html">{T('Privacy Policy')}</a></li><li><a href="{root}terms.html">{T('Terms of Use')}</a></li>
<li><a href="{root}{'../' if LANG == 'ar' else ''}feed.xml">{T('RSS feed')}</a></li></ul></div>
<div><h4>{T('Follow us')}</h4><ul>{"".join(f'<li><a class="foot-so" href="{h}" target="_blank" rel="noopener">{icon(k, 18)} {nar if LANG == "ar" else n}</a></li>' for k, n, nar, h in FOLLOW)}</ul></div>
</div>
<div class="foot-bottom">{"&copy; 2026 الذكاء الاصطناعي العملي. دليلك اليومي لأحدث أدوات الذكاء الاصطناعي وطريقة استخدامها. جميع الحقوق محفوظة." if LANG == "ar" else "&copy; 2026 Practical AI Today. Your daily guide to the newest AI tools and how to use them. All rights reserved."}</div>
</div></footer>
</body>
</html>
"""


def fmt_date(iso):
    try:
        d = dt.datetime.fromisoformat(iso)
        if LANG == "ar":
            return f"{d.day} {AR_MONTHS[d.month - 1]} {d.year}"
        return d.strftime("%B %d, %Y")
    except Exception:
        return ""


def read_time(a):
    words = len(strip_tags(a.get("body", "")).split())
    return f"{max(1, round(words / 220))} {T('min read')}"


def badge(cat, cls=""):
    return f'<span class="badge b-{cat.lower()} {cls}">{E(CL(cat))}</span>'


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
    return tool_card(a, root)


CAT_EMOJI = {"Tools": "🧰", "Features": "✨", "Guides": "📘", "Apps": "📱"}


def tool_icon(a, root, size=44):
    dom = urllib.parse.urlparse(a.get("tool_url") or "").netloc
    if dom:
        return (f'<img class="t-icon" src="https://www.google.com/s2/favicons?domain={E(dom)}&amp;sz=128" '
                f'alt="" width="{size}" height="{size}" loading="lazy">')
    return f'<span class="t-icon t-icon-logo" aria-hidden="true">{LOGO_SVG}</span>'


AFFILIATE_FILE = os.path.join(ROOT, "affiliates.json")  # {"proton.me": "https://...your link", ...}


def affiliate_link(a):
    """Khader's affiliate link for the tool's website, if he has one (matched by domain)."""
    try:
        with open(AFFILIATE_FILE, encoding="utf-8") as f:
            links = {k.lower(): v for k, v in json.load(f).items() if not k.startswith("_") and v}
    except Exception:
        return ""
    host = urllib.parse.urlparse(a.get("tool_url") or "").netloc.lower()
    for dom, link in links.items():
        if host == dom or host.endswith("." + dom):
            return link
    return ""


def tool_link(a):
    """(href, rel) for buttons that open the tool: the affiliate link when there is one."""
    aff = affiliate_link(a)
    if aff:
        return aff, "sponsored nofollow noopener"
    return a.get("tool_url") or "", "nofollow noopener"


def affiliate_note(a):
    if not affiliate_link(a):
        return ""
    txt = ("قد نحصل على عمولة صغيرة إذا اشتركت عبر هذا الرابط، دون أي تكلفة إضافية عليك. لا يؤثر ذلك على تقييمنا."
           if LANG == "ar" else
           "We may earn a small commission if you sign up through this link, at no extra cost to you. It never changes our review.")
    return f'<p class="aff-note">{txt}</p>'


def tool_card(a, root):
    """A compact tool card: icon, name, one-line pitch, picture, section, price, links."""
    url = f'{root}articles/{a["slug"]}.html'
    name = L(a, "product") or a["title"]
    pitch = L(a, "tagline") or L(a, "meta")
    href, rel = tool_link(a)
    site = (f'<a class="t-open" href="{E(href)}" target="_blank" rel="{rel}" '
            f'title="{T("Open website")}" aria-label="{T("Open website")}: {E(name)}">&#8599;</a>') if a.get("tool_url") else ""
    tags = "".join(f'<span class="pill">#{E(t)}</span>' for t in (L(a, "tags") or [])[:2])
    search = E(" ".join([name, a["title"], L(a, "title"), pitch, a["category"], CL(a["category"])]
                        + (a.get("tags") or []) + (L(a, "tags") or [])).lower())
    return (f'<article class="tcard b-{a["category"].lower()}" data-search="{search}">'
            f'<div class="t-head">{tool_icon(a, root)}<div class="t-name"><h3><a href="{url}">{E(name)}</a></h3>'
            f'<p>{E(pitch)}</p></div>{site}</div>'
            f'<a class="t-shot" href="{url}" tabindex="-1" aria-hidden="true">'
            f'<img src="{root}{image_rel(a)}" alt="" loading="lazy" width="1200" height="630"></a>'
            f'<div class="t-pills"><a class="pill cat" href="{root}category/{a["category"].lower()}.html">'
            f'{CAT_EMOJI.get(a["category"], "")} {E(CL(a["category"]))}</a>{tags}</div>'
            f'<div class="t-foot"><span><time datetime="{E(a["published"])}">{fmt_date(a["published"])}</time></span>'
            f'<span class="t-price">{E(L(a, "price") or T("Price not stated"))}</span></div>'
            f'<a class="t-read" href="{url}">{T("How to use it")} {"&larr;" if LANG == "ar" else "&rarr;"}</a></article>')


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
    if os.path.exists(photo2_path(a)):
        shutil.copy(photo2_path(a), os.path.join(OUT, "images", f"{a['slug']}-2.jpg"))
    if os.path.exists(photo_path(a)):
        shutil.copy(photo_path(a), os.path.join(OUT, "images", f"{a['slug']}.jpg"))
    if cover_rel(a):
        shutil.copy(cover_file(a, LANG), os.path.join(OUT, cover_rel(a)))
        return cover_rel(a)
    if os.path.exists(photo_path(a)):
        return f"images/{a['slug']}.jpg"
    if cairosvg:
        try:
            out = os.path.join(OUT, "images", f"{a['slug']}.png")
            cairosvg.svg2png(bytestring=svg.encode("utf-8"), write_to=out, output_width=1200, output_height=630)
            return f"images/{a['slug']}.png"
        except Exception as e:
            log("png skipped:", a["slug"], e)
    return None


# ---------------------------------------------------------------- cover pictures
# Every article gets a designed cover (1200x630) in each language: the tool's own screenshot in a browser
# frame, its icon, the tool name, a one-line pitch and the section, on the site's dark brand background.
# Drawn from HTML with the headless browser that already takes the screenshots (free, no AI images, no
# stock photos). Used on the cards, at the top of the article and as the picture shown when a link is shared.
# Kept in covers/ and redrawn only when the article's name, pitch, price or screenshot changes.
COVER_VER = "c4"
COVER_DIR = os.path.join(ROOT, "covers")
COVER_INDEX = os.path.join(COVER_DIR, "index.json")
COVER_KIND = {"Tools": ("NEW AI TOOL", "أداة ذكاء اصطناعي جديدة"), "Features": ("NEW FEATURE", "ميزة جديدة"),
              "Guides": ("STEP-BY-STEP GUIDE", "شرح خطوة بخطوة"), "Apps": ("NEW AI APP", "تطبيق ذكاء اصطناعي جديد")}
COVER_ACC = {"Tools": ("#34d399", "#06b6d4"), "Features": ("#a78bfa", "#6366f1"),
             "Guides": ("#fb923c", "#ec4899"), "Apps": ("#2dd4bf", "#3b82f6")}
FREE_RE = re.compile(r"\bfree\b|مجان", re.I)


def cover_file(a, lang):
    return os.path.join(COVER_DIR, lang, f"{a['slug']}.jpg")


def cover_rel(a):
    """The cover as served from the page being written ('' if it has not been drawn yet)."""
    return f"images/{a['slug']}-cover.jpg" if os.path.exists(cover_file(a, LANG)) else ""


def price_badge(a):
    price = (L(a, "price") or "").strip()
    if not price or price in ("Price not stated", T("Price not stated")):
        return ""
    if FREE_RE.search(price):
        return "فيها خطة مجانية" if LANG == "ar" else "FREE PLAN"
    return price if len(price) <= 18 else ""


def cover_key(a, lang):
    global LANG
    old, LANG = LANG, lang
    try:
        parts = [COVER_VER, lang, a["category"], L(a, "product") or "", L(a, "tagline") or L(a, "meta") or "",
                 L(a, "title") or "", price_badge(a), a.get("tool_url") or ""]
    finally:
        LANG = old
    h = hashlib.md5(json.dumps(parts, ensure_ascii=False).encode("utf-8"))
    if os.path.exists(photo_path(a)):
        with open(photo_path(a), "rb") as f:
            h.update(f.read())
    return h.hexdigest()[:16]


def _data_uri(raw, mime):
    import base64
    return f"data:{mime};base64," + base64.b64encode(raw).decode("ascii")


def tool_icon_uri(a):
    dom = urllib.parse.urlparse(a.get("tool_url") or "").netloc
    if not dom:
        return ""
    try:
        raw = fetch(f"https://www.google.com/s2/favicons?domain={dom}&sz=128", timeout=15)
        if isinstance(raw, str):
            raw = raw.encode("latin-1")
        return _data_uri(raw, "image/png") if raw and len(raw) > 200 else ""
    except Exception:
        return ""


def cover_html(a, icon_uri):
    """The cover page for the language being written (LANG)."""
    ar = LANG == "ar"
    c1, c2 = COVER_ACC.get(a["category"], COVER_ACC["Tools"])
    name = L(a, "product") or L(a, "title")
    pitch = L(a, "tagline") or L(a, "meta") or ""
    kind = COVER_KIND.get(a["category"], COVER_KIND["Tools"])[1 if ar else 0]
    n = len(name)
    size = 86 if n <= 12 else 72 if n <= 20 else 60 if n <= 30 else 50 if n <= 42 else 42
    dom = urllib.parse.urlparse(a.get("tool_url") or "").netloc.replace("www.", "")
    badge = price_badge(a)
    logo = LOGO_SVG.replace('width="30" height="30"', 'width="46" height="46"')
    brand = (f'<div class="brand">{logo}<b>{E(AR_NAME if ar else SITE_NAME)}</b>'
             f'<span class="cta">{"طريقة الاستخدام" if ar else "How to use it"} {"&larr;" if ar else "&rarr;"}</span></div>')
    icon = (f'<img src="{icon_uri}" alt="">' if icon_uri else logo.replace('width="46" height="46"', 'width="100%" height="100%"'))
    if os.path.exists(photo_path(a)):
        with open(photo_path(a), "rb") as f:
            shot = _data_uri(f.read(), "image/jpeg")
        visual = (f'<div class="win"><div class="bar"><i></i><i></i><i></i><span>{E(dom or name)}</span></div>'
                  f'<img src="{shot}" alt=""></div><div class="tile">{icon}</div>')
        vis_cls = "vis"
    else:
        visual = (f'<div class="rings"><span></span><span></span><span></span></div>'
                  f'<div class="tile big">{icon}</div>' + (f'<div class="dom">{E(dom)}</div>' if dom else ""))
        vis_cls = "vis solo"
    font = ("https://fonts.googleapis.com/css2?family=Tajawal:wght@500;700;800;900&display=block" if ar else
            "https://fonts.googleapis.com/css2?family=Inter:wght@500;700;800;900&display=block")
    family = "'Tajawal',sans-serif" if ar else "'Inter',sans-serif"
    side, other = ("right", "left") if ar else ("left", "right")
    tilt = "14deg" if ar else "-14deg"
    return f"""<!doctype html><html lang="{LANG}" dir="{'rtl' if ar else 'ltr'}"><head><meta charset="utf-8">
<link rel="stylesheet" href="{font}"><style>
*{{box-sizing:border-box;margin:0;padding:0}}
html,body{{width:1200px;height:630px;overflow:hidden}}
body{{position:relative;background:#060a16;font-family:{family};color:#fff}}
.bg{{position:absolute;inset:0;background:
 radial-gradient(620px 520px at {'22%' if ar else '78%'} 52%,{c1}55,transparent 70%),
 radial-gradient(520px 420px at {'92%' if ar else '8%'} 0%,{c2}40,transparent 70%),
 linear-gradient(135deg,#0b1224,#060a16 60%)}}
.grid{{position:absolute;inset:0;background-image:linear-gradient(rgba(255,255,255,.05) 1px,transparent 1px),
 linear-gradient(90deg,rgba(255,255,255,.05) 1px,transparent 1px);background-size:48px 48px;
 -webkit-mask-image:radial-gradient(ellipse at center,#000 30%,transparent 80%)}}
.text{{position:absolute;{side}:64px;top:62px;width:540px;z-index:3}}
.kind{{display:inline-flex;align-items:center;gap:12px;padding:10px 20px;border-radius:999px;font-size:21px;font-weight:800;
 letter-spacing:{'0' if ar else '.14em'};color:{c1};background:rgba(255,255,255,.06);border:2px solid {c1}88}}
.kind:before{{content:"";width:11px;height:11px;border-radius:50%;background:{c1};box-shadow:0 0 14px {c1}}}
h1{{font-size:{size}px;line-height:{'1.2' if ar else '1.04'};font-weight:900;letter-spacing:{'0' if ar else '-.035em'};margin:26px 0 18px;
 display:-webkit-box;-webkit-line-clamp:3;-webkit-box-orient:vertical;overflow:hidden;text-shadow:0 4px 24px rgba(0,0,0,.45)}}
p{{font-size:{'27' if ar else '28'}px;line-height:1.4;color:#cdd6e8;font-weight:{'600' if ar else '500'};
 display:-webkit-box;-webkit-line-clamp:2;-webkit-box-orient:vertical;overflow:hidden}}
.price{{display:inline-block;margin-top:22px;padding:9px 18px;border-radius:12px;font-size:22px;font-weight:800;
 color:#04121f;background:linear-gradient(135deg,{c1},{c2})}}
.brand{{position:absolute;{side}:64px;bottom:44px;display:flex;align-items:center;gap:14px;font-size:25px;z-index:3}}
.brand b{{font-weight:800}}
.cta{{margin-{'right' if ar else 'left'}:10px;padding:8px 16px;border-radius:999px;background:rgba(255,255,255,.1);
 border:1px solid rgba(255,255,255,.22);font-size:19px;font-weight:700;color:#e6ebf5}}
.vis{{position:absolute;{other}:-70px;top:64px;width:660px;height:440px;z-index:2;perspective:1500px}}
.win{{position:absolute;inset:0;border-radius:20px;overflow:hidden;background:#0f172a;transform:rotateY({tilt}) rotateX(4deg);
 transform-origin:{other} center;box-shadow:0 40px 90px rgba(0,0,0,.65),0 0 0 2px {c1}66,0 0 60px {c1}33}}
.bar{{height:42px;background:#1e293b;display:flex;align-items:center;gap:8px;padding:0 16px;direction:ltr}}
.bar i{{width:12px;height:12px;border-radius:50%;background:#ef4444}}.bar i:nth-child(2){{background:#f59e0b}}.bar i:nth-child(3){{background:#22c55e}}
.bar span{{margin-left:14px;flex:1;max-width:330px;padding:5px 14px;border-radius:8px;background:#0f172a;color:#94a3b8;
 font:600 15px Inter,sans-serif;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}}
.win img{{width:100%;height:calc(100% - 42px);object-fit:cover;object-position:top;display:block}}
.tile{{position:absolute;{side}:-30px;bottom:-26px;width:124px;height:124px;border-radius:30px;background:#fff;padding:20px;
 box-shadow:0 18px 40px rgba(0,0,0,.55),0 0 0 6px rgba(255,255,255,.08);z-index:4}}
.tile img,.tile svg{{width:100%;height:100%;object-fit:contain;display:block;border-radius:10px}}
.solo{{{other}:70px;width:440px}}
.tile.big{{{side}:auto;left:50%;top:50%;bottom:auto;width:230px;height:230px;margin:-130px 0 0 -115px;border-radius:52px;padding:38px;
 box-shadow:0 30px 80px rgba(0,0,0,.6),0 0 90px {c1}66}}
.rings span{{position:absolute;left:50%;top:50%;border-radius:50%;border:2px solid {c1}55;transform:translate(-50%,-62%)}}
.rings span:nth-child(1){{width:320px;height:320px}}.rings span:nth-child(2){{width:430px;height:430px;border-color:{c1}33}}
.rings span:nth-child(3){{width:540px;height:540px;border-color:{c1}1f}}
.dom{{position:absolute;left:0;right:0;bottom:6px;text-align:center;font:700 24px Inter,sans-serif;color:#cbd5e1;direction:ltr}}
</style></head><body><div class="bg"></div><div class="grid"></div>
<div class="text"><span class="kind">{E(kind)}</span><h1>{E(name)}</h1><p>{E(pitch)}</p>
{f'<span class="price">{E(badge)}</span>' if badge else ''}</div>
<div class="{vis_cls}">{visual}</div>{brand}</body></html>"""


def make_covers(articles):
    """Draw the missing or out-of-date covers (both languages) with the headless browser."""
    global LANG
    try:
        from playwright.sync_api import sync_playwright
    except Exception:
        log("covers: no headless browser here; cards keep their current pictures")
        return 0
    try:
        with open(COVER_INDEX, encoding="utf-8") as f:
            index = json.load(f)
    except Exception:
        index = {}
    todo = []
    for a in articles:
        for lang in (["en", "ar"] if a.get("ar") else ["en"]):
            key = cover_key(a, lang)
            if index.get(f"{lang}/{a['slug']}") != key or not os.path.exists(cover_file(a, lang)):
                todo.append((a, lang, key))
    logo_png = os.path.join(COVER_DIR, "logo-512.png")
    if not todo and os.path.exists(logo_png):
        return 0
    made, icons, old = 0, {}, LANG
    try:
        with sync_playwright() as p:
            browser = p.chromium.launch()
            pg = browser.new_page(viewport={"width": 1200, "height": 630})
            if not os.path.exists(logo_png):  # app icon and publisher logo (PNG) for phones and search engines
                os.makedirs(COVER_DIR, exist_ok=True)
                pg.set_viewport_size({"width": 512, "height": 512})
                pg.set_content('<html><body style="margin:0;background:transparent">'
                               + LOGO_SVG.replace('width="30" height="30"', 'width="512" height="512"') + "</body></html>")
                pg.screenshot(path=logo_png, omit_background=True)
                pg.set_viewport_size({"width": 1200, "height": 630})
            for a, lang, key in todo:
                if time.time() - START > TIME_BUDGET + 600:
                    log("covers: out of time, the rest next run")
                    break
                LANG = lang
                try:
                    if a["slug"] not in icons:
                        icons[a["slug"]] = tool_icon_uri(a)
                    os.makedirs(os.path.dirname(cover_file(a, lang)), exist_ok=True)
                    pg.set_content(cover_html(a, icons[a["slug"]]), wait_until="networkidle", timeout=30000)
                    pg.evaluate("document.fonts.ready.then(() => true)")
                    pg.wait_for_timeout(150)
                    pg.screenshot(path=cover_file(a, lang), type="jpeg", quality=84)
                    index[f"{lang}/{a['slug']}"] = key
                    made += 1
                except Exception as e:
                    log("cover failed:", lang, a["slug"], str(e)[:160])
            browser.close()
    except Exception as e:
        log("covers: browser failed:", str(e)[:200])
    finally:
        LANG = old
    # forget covers of articles that were removed
    live = {f"{l}/{a['slug']}" for a in articles for l in ("en", "ar")}
    for k in [k for k in index if k not in live]:
        index.pop(k, None)
        try:
            os.remove(os.path.join(COVER_DIR, k + ".jpg"))
        except OSError:
            pass
    os.makedirs(COVER_DIR, exist_ok=True)
    with open(COVER_INDEX, "w", encoding="utf-8") as f:
        json.dump(index, f, ensure_ascii=False, indent=0, sort_keys=True)
    log(f"covers: {made} drawn")
    return made


def share_meta(img_rel, kind="website", alt=""):
    tags = [f'<meta property="og:type" content="{kind}">']
    if SITE_URL and img_rel:
        url = E(f"{SITE_URL}/{'ar/' if LANG == 'ar' else ''}{img_rel}")
        tags += [f'<meta property="og:image" content="{url}">',
                 '<meta name="twitter:card" content="summary_large_image">',
                 f'<meta name="twitter:image" content="{url}">']
        if alt:
            tags += [f'<meta property="og:image:alt" content="{E(alt)}">', f'<meta name="twitter:image:alt" content="{E(alt)}">']
        if img_rel.endswith(".png") or img_rel.endswith("-cover.jpg"):
            tags += ['<meta property="og:image:width" content="1200">', '<meta property="og:image:height" content="630">']
    else:
        tags.append('<meta name="twitter:card" content="summary">')
    return "\n".join(tags) + "\n"


def tool_box(a, root):
    name = L(a, "product") or ""
    if not name:
        return ""
    plats = "".join(f'<span class="pill">{E(PLAT_AR.get(x, x) if LANG == "ar" else x)}</span>'
                    for x in a.get("platforms", []))
    href, rel = tool_link(a)
    btn = (f'<a class="btn" href="{E(href)}" target="_blank" rel="{rel}">{T("Open")} {E(name)} &#8599;</a>'
           if href else "")
    # app store links for phone apps
    if (a.get("app_store_url") or "").startswith("https://apps.apple.com/"):
        btn += (f'<a class="btn store" href="{E(a["app_store_url"])}" target="_blank" rel="nofollow noopener">'
                f'&#63743; {"آب ستور" if LANG == "ar" else "App Store"}</a>')
    if (a.get("play_url") or "").startswith("https://play.google.com/"):
        btn += (f'<a class="btn store" href="{E(a["play_url"])}" target="_blank" rel="nofollow noopener">'
                f'&#9654; {"جوجل بلاي" if LANG == "ar" else "Google Play"}</a>')
    if btn:
        btn = f'<div class="tb-btns">{btn}</div>'
    return (f'<aside class="toolbox">{tool_icon(a, root, 56)}<div class="tb-main"><div class="tb-name">{E(name)}</div>'
            f'<div class="tb-pitch">{E(L(a, "tagline") or "")}</div>'
            f'<div class="tb-facts"><span><b>{T("Price")}</b> {E(L(a, "price") or T("Price not stated"))}</span>'
            f'{"<span><b>" + T("Works on") + "</b> " + plats + "</span>" if plats else ""}</div></div>{btn}</aside>')


def body_with_pictures(a, root):
    """The article text with its second screenshot placed inside it, before the third section
    (after "What it does" and "How to use it"), so readers see the tool while they read the steps."""
    body = L(a, "body") or ""
    heads = [m.start() for m in re.finditer(r"<h2", body)]
    at = heads[2] if len(heads) >= 3 else (heads[-1] if heads else len(body))
    vid = video_block(a, root)
    if vid:
        body = body[:at] + vid + body[at:]
    dom = urllib.parse.urlparse(a.get("tool_url") or "").netloc.replace("www.", "")
    name = L(a, "product") or a.get("product") or ""

    def fig(src):
        return (f'<figure class="shot"><img src="{root}images/{src}" alt="{E(name)} - {T("Screenshot")}" '
                f'loading="lazy" width="1280" height="720"><figcaption>{T("Inside the tool")}: {E(name)} &middot; '
                f'{T("How it looks on the official website")}{(" (" + E(dom) + ")") if dom else ""}</figcaption></figure>')
    if os.path.exists(photo2_path(a)):
        body = body[:at] + fig(f'{a["slug"]}-2.jpg') + body[at:]  # the screenshot first, then the video
    # with a designed cover at the top, the real screenshot goes inside the text, after "What it does"
    if cover_rel(a) and os.path.exists(photo_path(a)) and len(heads) >= 2:
        body = body[:heads[1]] + fig(f'{a["slug"]}.jpg') + body[heads[1]:]
    return body



# ---------------------------------------------------------------- sharing and following
# Khader's short-video channel "ومضة AI" (same subject: new AI tools), linked from every page.
FOLLOW = [("youtube", "YouTube", "يوتيوب", "https://www.youtube.com/@WamdaAI_AR"),
          ("instagram", "Instagram", "إنستغرام", "https://www.instagram.com/wamdaai_ar/"),
          ("facebook", "Facebook", "فيسبوك", "https://www.facebook.com/profile.php?id=61597747457906"),
          ("telegram", "Telegram", "تيليغرام", "https://t.me/wamdaai_ar")]   # Dec 31: the channel the growth plan opened
ICONS = {
    "whatsapp": '<path d="M12 3a9 9 0 0 0-7.8 13.5L3 21l4.6-1.2A9 9 0 1 0 12 3z" fill="none" stroke="currentColor" stroke-width="1.8"/>'
                '<path d="M8.8 7.9c.3-.4.8-.4 1 0l.9 1.8c.1.3 0 .6-.2.8l-.6.6c.6 1.3 1.6 2.3 2.9 2.9l.6-.6c.2-.2.5-.3.8-.2l1.8.9c.4.2.4.7 0 1l-.8.7c-.5.5-1.3.6-2 .3-2.5-1-4.4-2.9-5.4-5.4-.3-.7-.2-1.5.3-2z" fill="currentColor"/>',
    "telegram": '<path d="M21 4.5 3.2 11.3c-.9.4-.9 1 .1 1.3l4.5 1.4 1.7 5.3c.2.6.4.8.9.8.4 0 .6-.2.9-.5l2.2-2.1 4.6 3.4c.8.5 1.4.2 1.6-.8L22.6 6c.3-1.3-.5-1.9-1.6-1.5zM9.5 14l8.4-5.3-6.6 6.4-.3 3z" fill="currentColor"/>',
    "facebook": '<path d="M14 8.2h2.3V5h-2.7C10.9 5 10 6.8 10 9.1V11H7.8v3.1H10V21h3.2v-6.9h2.6l.4-3.1h-3V9.4c0-.8.3-1.2.8-1.2z" fill="currentColor"/>',
    "x": '<path d="M4 4h4.6l11.4 16h-4.6z" fill="currentColor"/><path d="M19.3 4l-5.9 6.8M10.6 13.2 4.7 20" stroke="currentColor" stroke-width="1.9" stroke-linecap="round"/>',
    "linkedin": '<path d="M6 9.5h3V19H6zM7.5 5a1.7 1.7 0 1 1 0 3.4A1.7 1.7 0 0 1 7.5 5zM11 9.5h2.9v1.3c.5-.9 1.6-1.6 3-1.6 3 0 3.6 1.9 3.6 4.4V19h-3v-4.8c0-1.1 0-2.5-1.6-2.5s-1.9 1.2-1.9 2.4V19h-3z" fill="currentColor"/>',
    "link": '<path d="M10 14a4 4 0 0 0 5.7 0l3-3a4 4 0 0 0-5.7-5.7l-1 1M14 10a4 4 0 0 0-5.7 0l-3 3a4 4 0 0 0 5.7 5.7l1-1" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round"/>',
    "share": '<path d="M12 3v12M7.5 7.5 12 3l4.5 4.5M5 13v6a2 2 0 0 0 2 2h10a2 2 0 0 0 2-2v-6" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round"/>',
    "youtube": '<rect x="2.5" y="5.5" width="19" height="13" rx="4" fill="currentColor"/><path d="M10 9v6l5.2-3z" fill="#0b0f1c"/>',
    "instagram": '<rect x="3.5" y="3.5" width="17" height="17" rx="5" fill="none" stroke="currentColor" stroke-width="1.9"/>'
                 '<circle cx="12" cy="12" r="4" fill="none" stroke="currentColor" stroke-width="1.9"/><circle cx="17.2" cy="6.8" r="1.2" fill="currentColor"/>',
}


def icon(name, size=20):
    return f'<svg viewBox="0 0 24 24" width="{size}" height="{size}" aria-hidden="true">{ICONS[name]}</svg>'


def article_url(a):
    return f"{SITE_URL}/{'ar/' if LANG == 'ar' else ''}articles/{a['slug']}.html" if SITE_URL else ""


def share_bar(a, end=False):
    url = article_url(a)
    if not url:
        return ""
    q = urllib.parse.quote
    title = L(a, "title")
    links = [("whatsapp", "WhatsApp", "واتساب", f"https://wa.me/?text={q(title + ' ' + url)}"),
             ("telegram", "Telegram", "تيليجرام", f"https://t.me/share/url?url={q(url)}&text={q(title)}"),
             ("facebook", "Facebook", "فيسبوك", f"https://www.facebook.com/sharer/sharer.php?u={q(url)}"),
             ("x", "X", "إكس", f"https://twitter.com/intent/tweet?url={q(url)}&text={q(title)}"),
             ("linkedin", "LinkedIn", "لينكدإن", f"https://www.linkedin.com/sharing/share-offsite/?url={q(url)}")]
    ar = LANG == "ar"
    btns = "".join(f'<a class="sh sh-{k}" href="{E(h)}" target="_blank" rel="noopener nofollow" '
                   f'title="{T("Share on")} {E(nar if ar else n)}" aria-label="{T("Share on")} {E(nar if ar else n)}">{icon(k)}</a>'
                   for k, n, nar, h in links)
    btns += (f'<button class="sh sh-copy" type="button" data-url="{E(url)}" title="{T("Copy link")}" '
             f'aria-label="{T("Copy link")}">{icon("link")}<span>{T("Copy link")}</span></button>'
             f'<button class="sh sh-native" type="button" data-url="{E(url)}" data-title="{E(title)}" hidden '
             f'aria-label="{T("Share")}">{icon("share")}<span>{T("Share")}</span></button>')
    label = T("Found it useful? Share it with a friend") if end else T("Share")
    return f'<div class="sharebar{" end" if end else ""}"><span class="sh-label">{label}</span>{btns}</div>'


def follow_box(compact=False):
    ar = LANG == "ar"
    head = "تابع «ومضة AI» على السوشال ميديا" if ar else "Follow us for 30-second AI tool videos"
    txt = ("فيديوهات قصيرة يومية تشرح أحدث أدوات الذكاء الاصطناعي بطريقة بسيطة وسريعة."
           if ar else "Daily short videos showing the newest AI tools in action, from our Arabic channel Wamda AI.")
    btns = "".join(f'<a class="fbtn f-{k}" href="{h}" target="_blank" rel="noopener">{icon(k, 22)}'
                   f'<span>{nar if ar else n}</span></a>' for k, n, nar, h in FOLLOW)
    return (f'<aside class="follow{" compact" if compact else ""}"><div class="f-text"><strong>{head}</strong>'
            f'<p>{txt}</p></div><div class="f-btns">{btns}</div></aside>')


def related_for(a, articles, n=3):
    """The closest articles: shared tags and product words count most, then same section, then newest."""
    def words(x):
        w = {t.lower() for t in (x.get("tags") or [])}
        w |= {t for t in re.findall(r"[a-z0-9]{4,}", (x.get("product") or "").lower()) if t not in GENERIC_WORDS}
        return w
    mine = words(a)
    scored = []
    for i, x in enumerate(articles):
        if x["slug"] == a["slug"]:
            continue
        score = 3 * len(mine & words(x)) + (2 if x["category"] == a["category"] else 0) - i * 0.01
        scored.append((score, x))
    scored.sort(key=lambda t: -t[0])
    return [x for _, x in scored[:n]]


PAGE_JS = ("<script>(function(){"
           "var b=document.getElementById('pg');if(b){var f=function(){var h=document.documentElement;"
           "var m=h.scrollHeight-h.clientHeight;b.style.width=(m>0?Math.min(100,h.scrollTop/m*100):0)+'%';};"
           "addEventListener('scroll',f,{passive:true});f();}"
           "[].forEach.call(document.querySelectorAll('.sh-copy'),function(el){el.addEventListener('click',function(){"
           "var u=el.getAttribute('data-url');var done=function(){el.classList.add('ok');setTimeout(function(){el.classList.remove('ok')},1800);};"
           "if(navigator.clipboard){navigator.clipboard.writeText(u).then(done);}else{var t=document.createElement('input');"
           "t.value=u;document.body.appendChild(t);t.select();document.execCommand('copy');t.remove();done();}});});"
           "if(navigator.share){[].forEach.call(document.querySelectorAll('.sh-native'),function(el){el.hidden=false;"
           "el.addEventListener('click',function(){navigator.share({title:el.getAttribute('data-title'),url:el.getAttribute('data-url')}).catch(function(){});});});}"
           "})();</script>")


def render_article(a, articles):
    root = "../"
    related = related_for(a, articles, 3)
    png = write_images(a)
    take = "".join(f"<li>{E(t)}</li>" for t in (L(a, "takeaways") or []))
    tags = "".join(f'<span class="chip">#{E(t)}</span>' for t in (L(a, "tags") or []))
    pre = f"{SITE_URL}/{'ar/' if LANG == 'ar' else ''}" if SITE_URL else ""
    img_url = f"{pre}{png or 'images/' + a['slug'] + '.svg'}"
    logo_url = f"{SITE_URL}/logo-512.png" if SITE_URL and os.path.exists(os.path.join(COVER_DIR, "logo-512.png")) else ""
    org = {"@type": "Organization", "name": site_name(), "url": pre or None,
           "sameAs": [h for *_, h in FOLLOW]}
    if logo_url:
        org["logo"] = {"@type": "ImageObject", "url": logo_url, "width": 512, "height": 512}
    ld = json.dumps({"@context": "https://schema.org", "@graph": [
        {"@type": "NewsArticle", "headline": L(a, "title")[:110], "inLanguage": LANG,
         "description": L(a, "meta"), "datePublished": a["published"], "dateModified": a["published"],
         "image": [img_url] if SITE_URL else [], "articleSection": CL(a["category"]),
         "keywords": ", ".join(L(a, "tags") or []),
         "publisher": org, "author": {"@type": "Organization", "name": f"{site_name()} {T('Editorial')}", "url": pre or None},
         "mainEntityOfPage": article_url(a)},
        {"@type": "BreadcrumbList", "itemListElement": [
            {"@type": "ListItem", "position": 1, "name": T("Home"), "item": f"{pre}index.html"},
            {"@type": "ListItem", "position": 2, "name": CL(a["category"]), "item": f"{pre}category/{a['category'].lower()}.html"},
            {"@type": "ListItem", "position": 3, "name": L(a, "title"), "item": article_url(a)}]},
    ]}, ensure_ascii=False).replace("</", "<\\/")
    hero_alt = f"{L(a, 'product') or L(a, 'title')} - {L(a, 'tagline') or L(a, 'meta') or ''}"
    body = f"""<div class="progress" aria-hidden="true"><i id="pg"></i></div>
<article class="post">
<header class="post-head">
<p class="crumbs"><a href="{root}index.html">{T('Home')}</a> <span>/</span> <a href="{root}category/{a['category'].lower()}.html">{E(CL(a['category']))}</a></p>
{badge(a['category'])}
<h1>{E(L(a, 'title'))}</h1>
<p class="dek">{E(L(a, 'meta'))}</p>
<div class="byline"><span class="avatar" aria-hidden="true">{LOGO_SVG}</span><span><strong>{('فريق تحرير ' + AR_NAME) if LANG == 'ar' else E(SITE_NAME) + ' Editorial'}</strong><br><time datetime="{E(a['published'])}">{fmt_date(a['published'])}</time> &middot; {read_time(a)}</span></div>
{share_bar(a)}
</header>
<img class="hero" src="{root}{image_rel(a)}" alt="{E(hero_alt)}" width="1200" height="630" fetchpriority="high">
{photo_credit(a)}
{tool_box(a, root)}{affiliate_note(a)}
{f'<aside class="takeaways"><h2>{T('Key takeaways')}</h2><ul>{take}</ul></aside>' if take else ''}
{ad_slot('article-top')}
<div class="content">{body_with_pictures(a, root)}</div>
{ad_slot('article-bottom')}
{share_bar(a, end=True)}
<div class="source"><span class="src-icon" aria-hidden="true">&#8599;</span><div><strong>{T('Original source')}</strong><br><a href="{E(a['source_url'])}" rel="nofollow noopener" target="_blank">{E(a['source_title'])}</a> <span class="muted">({E(a['source_name'])})</span></div></div>
{f'<div class="chips">{tags}</div>' if tags else ''}
{follow_box()}
</article>
{'<section class="block"><div class="block-head"><h2>' + T('Keep reading') + '</h2></div><div class="tgrid">' + ''.join(card(r, root) for r in related) + '</div></section>' if related else ''}
{PAGE_JS}"""
    head = (share_meta(png, "article", hero_alt)
            + f'<meta property="article:published_time" content="{E(a["published"])}">'
            + f'<meta property="article:section" content="{E(CL(a["category"]))}">'
            + "".join(f'<meta property="article:tag" content="{E(t)}">' for t in (L(a, "tags") or [])[:6])
            + (f'\n<link rel="preload" as="image" href="{root}{image_rel(a)}" fetchpriority="high">' if png else "")
            + f'\n<script type="application/ld+json">{ld}</script>\n')
    write(f"articles/{a['slug']}.html",
          page(f"{L(a, 'title')} | {site_name()}", L(a, "meta"), body, root, f"articles/{a['slug']}.html",
               head, active=a["category"]))


def pick_score(a, i):
    """Editor's picks: articles with a real screenshot, an explainer video and a free plan come first."""
    v = a.get("video_ar" if LANG == "ar" else "video_en")
    return ((2 if os.path.exists(photo_path(a)) else 0) + (1.5 if isinstance(v, dict) and v.get("id") else 0)
            + (1 if FREE_RE.search(L(a, "price") or "") else 0) + (0.5 if os.path.exists(photo2_path(a)) else 0)
            - i * 0.12)


def mini_item(a, root):
    url = f'{root}articles/{a["slug"]}.html'
    return (f'<li class="mini"><a class="m-img" href="{url}" tabindex="-1" aria-hidden="true"><img src="{root}{image_rel(a)}" '
            f'alt="" loading="lazy" width="1200" height="630"></a><div>{badge(a["category"])}'
            f'<h3><a href="{url}">{E(L(a, "product") or L(a, "title"))}</a></h3>'
            f'<p>{E(L(a, "tagline") or L(a, "meta") or "")}</p></div></li>')


def lead_block(a, root):
    url = f'{root}articles/{a["slug"]}.html'
    return (f'<article class="feature b-{a["category"].lower()}"><a class="f-img" href="{url}" tabindex="-1" aria-hidden="true">'
            f'<img src="{root}{image_rel(a)}" alt="" width="1200" height="630" fetchpriority="high"></a>'
            f'<div class="f-body">{badge(a["category"])}<h2><a href="{url}">{E(L(a, "title"))}</a></h2>'
            f'<p>{E(L(a, "meta") or "")}</p><div class="meta"><time datetime="{E(a["published"])}">{fmt_date(a["published"])}</time>'
            f'<span>{read_time(a)}</span></div><a class="t-read" href="{url}">{T("How to use it")} '
            f'{"&larr;" if LANG == "ar" else "&rarr;"}</a></div></article>')


def wamda_strip():
    """YouTube links in Shorts can't be clicked, only the channel's profile link, which opens this site:
    so both home pages lead ومضة viewers straight to the tools page (Dec 31)."""
    if LANG == "ar":
        return ('<a class="w-strip" href="../wamda/#tools"><b>جاي من ومضة AI؟</b> '
                '<span>أدوات تقدر تجربها ببلاش، من هنا &larr;</span></a>')
    return ('<a class="w-strip" href="wamda/#tools" lang="ar" dir="rtl"><b>جاي من ومضة AI؟</b> '
            '<span>الأدوات بالعربي من هنا &larr;</span></a>')


def render_home(articles):
    root = ""
    counts = {c: sum(1 for a in articles if a["category"] == c) for c in CATEGORIES}
    quick = "".join(f'<a class="qpill" href="category/{c.lower()}.html">{CAT_EMOJI.get(c, "")} {CL(c)} '
                    f'<span>{counts[c]}</span></a>' for c in CATEGORIES if counts[c])
    hero = (f'<section class="hero-x"><h1>{E(site_name())}</h1>'
            f'<p class="sub">{E(site_tagline())}</p>'
            f'<div class="search"><input id="q" type="search" placeholder="{T('Search tools, e.g. video, voice, apps...')}" '
            f'aria-label="{T('Search tools')}" autocomplete="off"><span aria-hidden="true">&#9906;</span></div>'
            f'<div class="quick">{quick}</div>{wamda_strip()}</section>')
    featured = ""
    if len(articles) >= 4:
        # top story: the newest article with a real screenshot (from the last 3 days), else simply the newest
        newest = dt.datetime.fromisoformat(articles[0]["published"])
        lead = next((a for a in articles[:6] if os.path.exists(photo_path(a))
                     and (newest - dt.datetime.fromisoformat(a["published"])).days <= 3), articles[0])
        rest = [a for a in articles if a is not lead]
        picks = [a for _, a in sorted(((pick_score(a, i), a) for i, a in enumerate(rest[:20])), key=lambda t: -t[0])][:4]
        featured = (f'<section class="top-x"><div class="top-main"><div class="block-head"><h2>{T("Top story")}</h2></div>'
                    f'{lead_block(lead, root)}</div><aside class="top-side"><div class="block-head"><h2>{T("Editor&#39;s picks")}</h2></div>'
                    f'<ul class="minis">{"".join(mini_item(a, root) for a in picks)}</ul></aside></section>')
    free = [a for a in articles if FREE_RE.search(L(a, "price") or "")][:10]
    free_rail = (f'<section class="block rail-x"><div class="block-head"><h2>{T("Free to try")}</h2>'
                 f'<span class="muted">{T("Tools with a free plan")}</span></div>'
                 f'<div class="hscroll">{"".join(tool_card(a, root) for a in free)}</div></section>') if len(free) >= 3 else ""
    today = dt.date.today().isoformat()
    n_today = sum(1 for a in articles if a["published"][:10] == today)
    tabs = (f'<div class="block-head latest-head"><h2>{T("All tools and features")}</h2></div>'
            f'<div class="tabs"><span class="tab on"><i class="dot"></i>{T('Latest')} <b>{len(articles)}</b></span>'
            + (f'<span class="tab">{T('Today')} <b>{n_today}</b></span>' if n_today else "")
            + "".join(f'<a class="tab" href="category/{c.lower()}.html">{CL(c)} <b>{counts[c]}</b></a>' for c in CATEGORIES if counts[c])
            + '</div>')
    grid = (f'<div class="tgrid" id="tools">{"".join(tool_card(a, root) for a in articles[:60])}</div>'
            f'<p class="empty" id="noresults" hidden>{T("No tools match your search yet.")}</p>') if articles else \
        f'<p class="empty">{"أول شروحات الأدوات في الطريق، عُد قريباً." if LANG == "ar" else "Our first AI tool guides are on the way. Check back soon."}</p>'
    # the search box filters the cards; ?q=word in the address fills it (used by search engines too)
    script = ("<script>(function(){var q=document.getElementById('q');if(!q)return;"
              "var cards=[].slice.call(document.querySelectorAll('#tools .tcard'));var none=document.getElementById('noresults');"
              "var hide=[].slice.call(document.querySelectorAll('.top-x,.rail-x,.follow'));"
              "function run(){var v=q.value.trim().toLowerCase();var shown=0;"
              "cards.forEach(function(c){var ok=!v||c.getAttribute('data-search').indexOf(v)>-1;c.hidden=!ok;if(ok)shown++;});"
              "hide.forEach(function(h){h.hidden=!!v;});if(none)none.hidden=shown>0;}"
              "q.addEventListener('input',run);var p=new URLSearchParams(location.search).get('q');"
              "if(p){q.value=p;run();}})();</script>")
    body = (hero + featured + ad_slot("home-top") + free_rail + follow_box(compact=True) + tabs + grid + script)
    lead_png = None
    if articles:
        lead_png = cover_rel(articles[0]) or None
        if lead_png:
            shutil.copy(cover_file(articles[0], LANG), os.path.join(OUT, lead_png))
        else:
            for ext in ("jpg", "png"):
                if os.path.exists(os.path.join(OUT, "images", f"{articles[0]['slug']}.{ext}")):
                    lead_png = f"images/{articles[0]['slug']}.{ext}"
                    break
    pre = f"{SITE_URL}/{'ar/' if LANG == 'ar' else ''}" if SITE_URL else ""
    ld = json.dumps({"@context": "https://schema.org", "@graph": [
        {"@type": "WebSite", "name": site_name(), "url": pre, "inLanguage": LANG,
         "potentialAction": {"@type": "SearchAction", "target": f"{pre}index.html?q={{search_term_string}}",
                             "query-input": "required name=search_term_string"}},
        {"@type": "Organization", "name": site_name(), "url": pre, "sameAs": [h for *_, h in FOLLOW],
         **({"logo": f"{SITE_URL}/logo-512.png"} if os.path.exists(os.path.join(COVER_DIR, "logo-512.png")) else {})},
    ]}, ensure_ascii=False).replace("</", "<\\/")
    write("index.html", page(f"{site_name()} - {site_tagline()}", site_tagline(), body, root, "",
                             share_meta(lead_png) + f'<script type="application/ld+json">{ld}</script>\n'))


CAT_DESC = {"Tools": "Brand-new AI tools and websites, and exactly how to use them.",
            "Features": "New features in the AI apps you already use, and how to switch them on.",
            "Guides": "Step-by-step guides to get real results with AI.",
            "Apps": "New AI apps for your phone and computer, tried and explained."}


CAT_DESC_AR = {"Tools": "أدوات ومواقع ذكاء اصطناعي جديدة، وكيف تستخدمها بالضبط.",
               "Features": "ميزات جديدة في تطبيقات الذكاء الاصطناعي التي تستخدمها، وكيف تفعّلها.",
               "Guides": "شروحات خطوة بخطوة لتحصل على نتائج حقيقية بالذكاء الاصطناعي.",
               "Apps": "تطبيقات ذكاء اصطناعي جديدة للجوال والكمبيوتر، مجرّبة ومشروحة."}


def render_categories(articles):
    root = "../"
    for c in CATEGORIES:
        items = [a for a in articles if a["category"] == c]
        grid = "".join(card(a, root) for a in items) or f'<p class="empty">{T("No tools in this section yet. New guides arrive twice a day.")}</p>'
        body = (f'<header class="page-head b-{c.lower()}"><span class="kicker">{T("Section")}</span><h1>{CL(c)}</h1>'
                f'<p>{(CAT_DESC_AR if LANG == "ar" else CAT_DESC).get(c, "")}</p></header>{ad_slot("category-top")}<div class="tgrid">{grid}</div>')
        write(f"category/{c.lower()}.html",
              page(f"{CL(c)} | {site_name()}", (f"أحدث {CL(c)} من {AR_NAME}." if LANG == "ar" else f"The latest {c.lower()} from {SITE_NAME}."), body, root,
                   f"category/{c.lower()}.html", active=c))


STATIC = {
    "wamda-privacy": ("Wamda AI Shorts Privacy Policy", f"""<h1>Wamda AI Shorts – Privacy Policy</h1>
<p>Last updated: {dt.date.today().strftime('%B %d, %Y')}</p>
<p>"Wamda AI Shorts" is a private publishing tool used only by the team behind the Arabic channel Wamda AI (ومضة AI).
It posts the channel's own short videos about AI tools to the channel's own Instagram account (@wamdaai_ar) and its own
Facebook Page "ومضة AI". It is not offered to the public and has no other users.</p>
<h2>What the app accesses</h2>
<ul><li>The list of Facebook Pages the owner manages, to find the Page "ومضة AI".</li>
<li>Basic information about the Instagram business account linked to that Page (its ID and username).</li>
<li>Permission to publish videos (Reels) to that Instagram account and that Facebook Page.</li></ul>
<h2>What the app does not do</h2>
<p>It does not read, collect, sell or share information about any other person. It does not read messages, comments,
followers or insights, and it does not run ads.</p>
<h2>How data is stored</h2>
<p>The only data kept is the access key needed to publish, stored encrypted in a private repository and never shown in logs.</p>
<h2 id="deletion">Data deletion</h2>
<p>To remove the app's access, open Facebook Settings &rarr; Business integrations and remove "Wamda AI Shorts".
The stored key then stops working. You can also ask us to delete any stored data by writing to
<a href="mailto:practicalaitodaycontact@gmail.com">practicalaitodaycontact@gmail.com</a>; we delete it within 30 days.</p>
<h2>Contact</h2>
<p><a href="mailto:practicalaitodaycontact@gmail.com">practicalaitodaycontact@gmail.com</a></p>"""),
    "about": ("About", f"""<h1>About {E(SITE_NAME)}</h1>
<p>{E(SITE_NAME)} finds new AI tools, apps and features as they launch, and shows you exactly how to use
them. Every article answers the same questions: <strong>what does it do</strong>, <strong>how do you use it,
step by step</strong>, <strong>what can you use it for</strong>, and <strong>what does it cost</strong>.</p>
<h2>Our sources</h2>
<p>Every article is based on the tool's official information and links to the original source, so you can
check the facts yourself. Articles are prepared with the help of AI tools.</p>
<h2>Corrections</h2>
<p>If you spot a mistake, please tell us through the <a href="contact.html">contact page</a> and we will fix it.</p>"""),
    "contact": ("Contact", None),
    "privacy": ("Privacy Policy", f"""<h1>Privacy Policy</h1>
<p>Last updated: {dt.date.today().strftime('%B %d, %Y')}</p>
<p>This policy explains what information {E(SITE_NAME)} ("we") collects when you visit this website and how it is used.</p>
<h2>Information we collect</h2>
<p>We do not ask you to create an account and we do not collect personal information directly. Our hosting provider
may keep standard server logs (such as IP address, browser type and pages visited) for security and reliability.</p>
<h2>Affiliate links</h2>
<p>Some buttons that open a tool are affiliate links: if you sign up or buy through them, we may earn a small commission
at no extra cost to you. These pages are marked with a short note. Commissions never decide which tools we cover or what we say about them.</p>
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


def ar_today():
    d = dt.date.today()
    return f"{d.day} {AR_MONTHS[d.month - 1]} {d.year}"


STATIC_AR = {
    "wamda-privacy": ("سياسة خصوصية تطبيق ومضة", f"""<h1>سياسة خصوصية تطبيق «Wamda AI Shorts»</h1>
<p>«Wamda AI Shorts» أداة نشر خاصة يستخدمها فريق قناة ومضة AI فقط، لنشر فيديوهات القناة القصيرة عن أدوات الذكاء الاصطناعي
على حساب إنستغرام القناة (@wamdaai_ar) وصفحة فيسبوك «ومضة AI». الأداة غير متاحة للعامة وليس لها مستخدمون آخرون.</p>
<h2>ما يصل إليه التطبيق</h2>
<ul><li>قائمة صفحات فيسبوك التي يديرها صاحب التطبيق، للوصول إلى صفحة «ومضة AI».</li>
<li>معلومات أساسية عن حساب إنستغرام المربوط بالصفحة (رقمه واسمه).</li>
<li>صلاحية نشر الفيديوهات (الريلز) على هذا الحساب وهذه الصفحة.</li></ul>
<h2>ما لا يفعله التطبيق</h2>
<p>لا يقرأ ولا يجمع ولا يبيع ولا يشارك أي معلومات عن أي شخص آخر، ولا يقرأ الرسائل أو التعليقات أو المتابعين، ولا يشغّل إعلانات.</p>
<h2>تخزين البيانات</h2>
<p>البيانات الوحيدة المحفوظة هي مفتاح النشر، محفوظ مشفّراً في مستودع خاص ولا يظهر في أي سجل.</p>
<h2 id="deletion">حذف البيانات</h2>
<p>لإلغاء صلاحية التطبيق: افتح إعدادات فيسبوك ثم «تكاملات الأعمال» واحذف «Wamda AI Shorts»، فيتوقف المفتاح عن العمل.
ويمكنك طلب حذف أي بيانات محفوظة بالكتابة إلى <a href="mailto:practicalaitodaycontact@gmail.com">practicalaitodaycontact@gmail.com</a>، ونحذفها خلال ٣٠ يوماً.</p>"""),
    "about": ("من نحن", f"""<h1>عن موقع {AR_NAME}</h1>
<p>يتابع موقع {AR_NAME} أدوات وتطبيقات وميزات الذكاء الاصطناعي الجديدة لحظة إطلاقها، ويشرح لك بالضبط كيف تستخدمها.
كل مقالة تجيب عن الأسئلة نفسها: <strong>ماذا تفعل الأداة</strong>، و<strong>كيف تستخدمها خطوة بخطوة</strong>،
و<strong>في ماذا يمكن أن تفيدك</strong>، و<strong>كم تكلّف</strong>.</p>
<h2>مصادرنا</h2>
<p>تعتمد كل مقالة على المعلومات الرسمية للأداة، وتتضمن رابطاً للمصدر الأصلي لتتحقق من المعلومات بنفسك. تُعَدّ المقالات بمساعدة أدوات الذكاء الاصطناعي.</p>
<p>هذه هي النسخة العربية من موقع <a href="../index.html" hreflang="en" lang="en">Practical AI Today</a>.</p>
<h2>التصحيحات</h2>
<p>إذا لاحظت خطأً، أخبرنا عبر <a href="contact.html">صفحة التواصل</a> وسنصححه.</p>"""),
    "contact": ("اتصل بنا", None),
    "privacy": ("سياسة الخصوصية", f"""<h1>سياسة الخصوصية</h1>
<p>آخر تحديث: {ar_today()}</p>
<p>توضح هذه السياسة المعلومات التي يجمعها موقع {AR_NAME} («نحن») عند زيارتك له وكيف تُستخدم.</p>
<h2>المعلومات التي نجمعها</h2>
<p>لا نطلب منك إنشاء حساب ولا نجمع معلومات شخصية بشكل مباشر. قد يحتفظ مزوّد الاستضافة بسجلات خادم عادية
(مثل عنوان IP ونوع المتصفح والصفحات التي زرتها) لأغراض الأمان والتشغيل.</p>
<h2>روابط العمولة</h2>
<p>بعض أزرار فتح الأدوات روابط عمولة: إذا اشتركت أو اشتريت من خلالها قد نحصل على عمولة صغيرة دون أي تكلفة إضافية عليك.
نضع ملاحظة قصيرة في هذه الصفحات. العمولة لا تحدد أي الأدوات نكتب عنها ولا ما نقوله عنها.</p>
<h2>ملفات تعريف الارتباط والإعلانات</h2>
<p>قد نعرض إعلانات من Google AdSense. يستخدم مزودو الخدمات الخارجيون، ومنهم Google، ملفات تعريف الارتباط لعرض
إعلانات بناءً على زياراتك السابقة لهذا الموقع أو لمواقع أخرى. يتيح استخدام Google لملفات تعريف الارتباط الإعلانية
لها ولشركائها عرض إعلانات لك بناءً على زياراتك لهذا الموقع و/أو لمواقع أخرى على الإنترنت.</p>
<p>يمكنك إيقاف الإعلانات المخصّصة من <a href="https://www.google.com/settings/ads" rel="nofollow">إعدادات إعلانات Google</a>،
أو إيقاف استخدام بعض المزودين الخارجيين لملفات تعريف الارتباط من
<a href="https://www.aboutads.info/choices/" rel="nofollow">www.aboutads.info</a>.
ولمزيد من التفاصيل راجع <a href="https://policies.google.com/technologies/ads" rel="nofollow">كيف تستخدم Google المعلومات من المواقع التي تستخدم خدماتها</a>.</p>
<h2>الإحصاءات</h2>
<p>قد نستخدم أدوات إحصاء تحترم الخصوصية لمعرفة المقالات المفيدة، وتكون البيانات مجمّعة لا تحدد هوية أحد.</p>
<h2>الروابط الخارجية</h2>
<p>تحتوي مقالاتنا على روابط للمصادر الأصلية، ولسنا مسؤولين عن سياسات الخصوصية في المواقع الأخرى.</p>
<h2>الأطفال</h2>
<p>هذا الموقع غير موجّه للأطفال دون 13 عاماً، ولا نجمع معلوماتهم عن علم.</p>
<h2>التغييرات</h2>
<p>قد نحدّث هذه السياسة من وقت لآخر، ويوضح التاريخ أعلاه آخر نسخة.</p>
<h2>التواصل</h2>
<p>يمكن إرسال الأسئلة عن هذه السياسة عبر <a href="contact.html">صفحة التواصل</a>.</p>"""),
    "terms": ("شروط الاستخدام", f"""<h1>شروط الاستخدام</h1>
<p>آخر تحديث: {ar_today()}</p>
<p>باستخدامك موقع {AR_NAME} فإنك توافق على هذه الشروط.</p>
<h2>للمعلومات فقط</h2>
<p>المحتوى للمعلومات العامة، ويُكتب ويُترجم بمساعدة أدوات الذكاء الاصطناعي وقد يحتوي على أخطاء. تحقّق دائماً من المصدر
الأصلي المذكور في كل مقالة قبل الاعتماد على أي تفصيل، ولا تعتبر محتوانا استشارة مهنية أو قانونية أو مالية.</p>
<h2>منتجات الشركات الأخرى</h2>
<p>نصف منتجات وخدمات تملكها شركات أخرى، والأسماء والعلامات التجارية ملك لأصحابها. قد يتغير التوفر والأسعار والميزات في أي وقت.</p>
<h2>حقوق النشر</h2>
<p>&copy; 2026 خضر حماد. جميع الحقوق محفوظة. المقالات والتصميم والكود في هذا الموقع محمية بحقوق النشر. يمكنك مشاركة روابط
مقالاتنا، ولا يجوز نسخ أو إعادة نشر أو تعديل أو إعادة استخدام المقالات أو التصميم أو الكود، كلياً أو جزئياً، دون إذن كتابي مسبق.</p>
<h2>المسؤولية</h2>
<p>يُقدَّم الموقع «كما هو» دون أي ضمانات، ولسنا مسؤولين عن أي خسارة تنتج عن استخدامه.</p>
<h2>التغييرات</h2>
<p>قد نحدّث هذه الشروط في أي وقت، واستمرارك في استخدام الموقع يعني موافقتك على الشروط المحدّثة.</p>"""),
}


def render_static():
    for slug, (title, body) in (STATIC_AR if LANG == "ar" else STATIC).items():
        if slug == "contact" and LANG == "ar":
            how = (f'<p>راسلنا على <a href="mailto:{E(CONTACT_EMAIL)}">{E(CONTACT_EMAIL)}</a>.</p>'
                   if CONTACT_EMAIL else '<p>سننشر بريد التواصل هنا قريباً.</p>')
            body = (f'<h1>اتصل بنا</h1><p>أسئلة أو تصحيحات أو أفكار للتعاون؟ نقرأ كل رسالة.</p>{how}'
                    f'<p>للتصحيحات، أرسل رابط المقالة وما يجب تعديله.</p>')
        elif slug == "contact":
            how = (f'<p>Email us at <a href="mailto:{E(CONTACT_EMAIL)}">{E(CONTACT_EMAIL)}</a>.</p>'
                   if CONTACT_EMAIL else '<p>Our contact email will be published here shortly.</p>')
            body = (f'<h1>Contact</h1><p>Questions, corrections or partnership ideas? We read every message.</p>{how}'
                    f'<p>For corrections, please include the article link and what should be changed.</p>')
        write(f"{slug}.html", page(f"{title} | {site_name()}", f"{title} - {site_name()}",
                                   f'<article class="post static">{body}</article>', "", f"{slug}.html"))


def render_feeds(articles):
    base = SITE_URL or ""
    urls = ["", "about.html", "contact.html", "privacy.html", "terms.html", "wamda/"]
    urls += [f"category/{c.lower()}.html" for c in CATEGORIES]
    sm = ['<?xml version="1.0" encoding="UTF-8"?>',
          '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9" '
          'xmlns:image="http://www.google.com/schemas/sitemap-image/1.1">']

    def img(a, lang):
        if not os.path.exists(cover_file(a, lang)):
            return ""
        return f"<image:image><image:loc>{E(base)}/{'ar/' if lang == 'ar' else ''}images/{a['slug']}-cover.jpg</image:loc></image:image>"
    for u in urls:
        sm.append(f"<url><loc>{E(base)}/{u}</loc></url>")
    pl = os.path.join(ROOT, "paperlight")
    for f in sorted(os.listdir(pl)) if os.path.isdir(pl) else []:
        if f.endswith(".html"):
            sm.append(f"<url><loc>{E(base)}/paperlight/{'' if f == 'index.html' else f}</loc></url>")
    for a in articles:
        sm.append(f"<url><loc>{E(base)}/articles/{a['slug']}.html</loc><lastmod>{a['published'][:10]}</lastmod>{img(a, 'en')}</url>")
    if AR_SLUGS:
        for u in [x for x in urls if x != "wamda/"]:
            sm.append(f"<url><loc>{E(base)}/ar/{u}</loc></url>")
        for a in articles:
            if a["slug"] in AR_SLUGS:
                sm.append(f"<url><loc>{E(base)}/ar/articles/{a['slug']}.html</loc><lastmod>{a['published'][:10]}</lastmod>{img(a, 'ar')}</url>")
    sm.append("</urlset>")
    write("sitemap.xml", "\n".join(sm))
    write("manifest.webmanifest", json.dumps({
        "name": SITE_NAME, "short_name": "Practical AI", "start_url": "./", "display": "standalone",
        "background_color": "#0b0f1c", "theme_color": "#0b0f1c",
        "icons": [{"src": "logo-512.png", "sizes": "512x512", "type": "image/png"},
                  {"src": "favicon.svg", "sizes": "any", "type": "image/svg+xml"}]}, indent=1))
    if os.path.exists(os.path.join(COVER_DIR, "logo-512.png")):
        shutil.copy(os.path.join(COVER_DIR, "logo-512.png"), os.path.join(OUT, "logo-512.png"))
    write("robots.txt", f"User-agent: *\nAllow: /\nSitemap: {base}/sitemap.xml\n")
    items = "".join(
        f"<item><title>{E(a['title'])}</title><link>{E(base)}/articles/{a['slug']}.html</link>"
        f"<guid>{E(base)}/articles/{a['slug']}.html</guid><description>{E(a['meta'])}</description>"
        + (f'<enclosure url="{E(base)}/images/{a["slug"]}-cover.jpg" type="image/jpeg" length="{os.path.getsize(cover_file(a, "en"))}"/>'
           if os.path.exists(cover_file(a, "en")) else "") +
        f"<pubDate>{dt.datetime.fromisoformat(a['published']).strftime('%a, %d %b %Y %H:%M:%S +0000')}</pubDate></item>"
        for a in articles[:30])
    write("feed.xml", f'<?xml version="1.0" encoding="UTF-8"?><rss version="2.0"><channel>'
                      f"<title>{E(SITE_NAME)}</title><link>{E(base)}/</link><description>{E(SITE_TAGLINE)}</description>"
                      f"{items}</channel></rss>")
    if ADSENSE_CLIENT.startswith("ca-pub-"):
        write("ads.txt", f"google.com, {ADSENSE_CLIENT[3:]}, DIRECT, f08c47fec0942fa0\n")


def build():
    articles = load_articles()
    # Arabic versions of articles still waiting for one come first, before the news uses up the free quota
    translated = add_translations(articles)
    added = add_new_articles(articles)
    links = fill_official_links(articles)
    photos = add_photos(articles) if os.environ.get("MAKE_PHOTOS") == "1" else 0
    videos = add_videos(articles) if os.environ.get("MAKE_PHOTOS") == "1" else 0
    videos += add_own_shorts(articles)
    if links or photos or videos:
        save_articles(articles)
    translated += add_translations(articles)
    articles.sort(key=lambda a: a["published"], reverse=True)
    covers = make_covers(articles) if os.environ.get("MAKE_PHOTOS") == "1" or os.environ.get("MAKE_COVERS") == "1" else 0
    AR_SLUGS.update(a["slug"] for a in articles if a.get("ar"))
    if os.path.isdir(OUT):
        shutil.rmtree(OUT)
    os.makedirs(OUT)
    shutil.copy(os.path.join(ROOT, "style.css"), os.path.join(OUT, "style.css"))
    write(".nojekyll", "")
    # Google Search Console ownership file (Dec 31, growth plan; added for Khader's Google account)
    write("google9e1defb4479c73c8.html", "google-site-verification: google9e1defb4479c73c8.html")
    write("favicon.svg", LOGO_SVG.replace('<svg ', '<svg xmlns="http://www.w3.org/2000/svg" ', 1))
    for a in articles:
        render_article(a, articles)
    render_home(articles)
    render_categories(articles)
    render_static()
    render_feeds(articles)
    build_arabic(articles)
    build_wamda(articles)
    if os.path.isdir(os.path.join(ROOT, "paperlight")):  # Paperlight Studio: Ramadan printables pages (paperlight/make.py)
        shutil.copytree(os.path.join(ROOT, "paperlight"), os.path.join(OUT, "paperlight"),
                        ignore=shutil.ignore_patterns("*.py", "__pycache__"))
    log(f"done: {len(articles)} articles ({added} new, {photos} new photos, {covers} covers, {translated} translated)")


def build_arabic(articles):
    """Write the Arabic edition into /ar/ with the same templates, right-to-left."""
    global LANG, OUT
    ar = [a for a in articles if a.get("ar")]
    if not ar:
        return
    en_out = OUT
    LANG, OUT = "ar", os.path.join(en_out, "ar")
    try:
        os.makedirs(OUT, exist_ok=True)
        shutil.copy(os.path.join(ROOT, "style.css"), os.path.join(OUT, "style.css"))
        write("favicon.svg", LOGO_SVG.replace('<svg ', '<svg xmlns="http://www.w3.org/2000/svg" ', 1))
        for a in ar:
            render_article(a, ar)
        render_home(ar)
        render_categories(ar)
        render_static()
    finally:
        LANG, OUT = "en", en_out


# ---------------------------------------------------------------- ومضة AI home page (/wamda/)
# Khader's channel page, first made on Manus and moved here. Template: wamda/index.html.
# Rebuilt with every site build: latest Arabic articles + latest public Shorts from the channel feed.
WAMDA_SHORTS_CACHE = os.path.join(ROOT, "covers", "wamda_shorts.json")  # covers/ is committed by the workflow


def wamda_shorts(limit=6):
    """Latest public Shorts of the channel, from its free public feed (no key). The feed often answers 503
    to GitHub's servers, so a few tries, then the last list that worked (kept in covers/wamda_shorts.json)."""
    for attempt, feed in enumerate([f"channel_id={WAMDA_CHANNEL_ID}", f"playlist_id=UU{WAMDA_CHANNEL_ID[2:]}"] * 2):
        try:
            raw = fetch(f"https://www.youtube.com/feeds/videos.xml?{feed}", timeout=20, headers=YT_UA)
            raw = raw.decode("utf-8", "replace") if isinstance(raw, bytes) else raw
        except Exception as e:  # noqa: BLE001 - a bonus, never a reason to fail the build
            log(f"wamda page feed: {feed} {e}")
            time.sleep(3 + attempt * 3)
            continue
        out = []
        for entry in re.findall(r"<entry>(.*?)</entry>", raw, re.S):
            vid = re.search(r"<yt:videoId>([\w-]{6,20})</yt:videoId>", entry)
            title = re.search(r"<title>(.*?)</title>", entry, re.S)
            if vid and title:
                t = re.sub(r"\s*#\S*", "", html.unescape(title.group(1))).strip()  # titles without hashtags
                out.append([vid.group(1), t or "ومضة AI"])
        if out:
            os.makedirs(os.path.dirname(WAMDA_SHORTS_CACHE), exist_ok=True)
            with open(WAMDA_SHORTS_CACHE, "w", encoding="utf-8") as f:
                json.dump(out[:12], f, ensure_ascii=False, indent=1)
            return out[:limit]
    try:
        with open(WAMDA_SHORTS_CACHE, encoding="utf-8") as f:
            log("wamda page: feed not read, using the last saved Shorts")
            return json.load(f)[:limit]
    except Exception:  # noqa: BLE001
        return []


def wamda_affiliates(page_html):
    """Tool cards on the ومضة page: use Khader's affiliate link (from affiliates.json) when the tool's
    website has one, marked rel="sponsored nofollow", plus one short disclosure line under the cards."""
    used = []

    def swap(m):
        href = html.unescape(m.group(2))
        aff = affiliate_link({"tool_url": href})
        if not aff:
            return m.group(0)
        used.append(aff)
        rest = re.sub(r'\brel="[^"]*"', 'rel="sponsored nofollow noopener"', m.group(3))
        return f'{m.group(1)}href="{E(aff)}"{rest}'

    page_html = re.sub(r'(<a class="tool"[^>]*?)href="([^"]+)"([^>]*>)', swap, page_html)
    # say it on the card itself too, not only in the line under the grid
    page_html = re.sub(r'(<a class="tool"[^>]*rel="sponsored[^>]*>.*?)</a>', r'\1<span class="aff">رابط عمولة</span></a>', page_html)
    if used:
        note = ('<p class="aff-note" style="margin:14px 4px 0;font-size:.85rem;opacity:.75">'
                'بعض روابط الأدوات هنا روابط عمولة: لو اشتركت من خلالها ممكن ناخد عمولة صغيرة من غير أي تكلفة زيادة عليك، '
                'وده عمره ما بيغيّر رأينا في الأداة.</p>')
        start = page_html.find('id="tools"')
        end = page_html.find('</div></section>', start) if start >= 0 else -1
        if end >= 0:
            page_html = page_html[:end] + note + page_html[end:]
    return page_html


def build_wamda(articles):
    tpl_path = os.path.join(ROOT, "wamda", "index.html")
    if not os.path.exists(tpl_path):
        return
    tpl = open(tpl_path, encoding="utf-8").read()
    cards = []
    for a in [a for a in articles if a.get("ar")][:6]:
        ar = a["ar"]
        has_cover = os.path.exists(cover_file(a, "ar"))
        img = (f'<img src="../ar/images/{E(a["slug"])}-cover.jpg" alt="" loading="lazy" width="1200" height="630">'
               if has_cover else "")
        cards.append(f'<a class="art" href="../ar/articles/{E(a["slug"])}.html">{img}<div>'
                     f'<small>{E(CAT_AR.get(a.get("category", ""), ""))}</small>'
                     f'<h3>{E(ar.get("title", a["title"]))}</h3><p>{E(ar.get("tagline") or ar.get("meta", ""))}</p></div></a>')
    shorts = wamda_shorts()
    shorts_html = ""
    if shorts:
        items = "".join(
            f'<a class="short" href="https://www.youtube.com/shorts/{v}" target="_blank" rel="noopener">'
            f'<img src="https://i.ytimg.com/vi/{v}/oardefault.jpg" '
            f'onerror="this.onerror=null;this.src=\'https://i.ytimg.com/vi/{v}/hqdefault.jpg\'" alt="" loading="lazy">'
            f'<span>{E(t)}</span></a>' for v, t in shorts)
        shorts_html = ('<section id="shorts"><div class="head"><div><p class="kicker">من القناة ✦</p>'
                       '<h2>آخر الومضات</h2></div><p class="sub">أحدث فيديوهات القناة القصيرة، دوس على أي فيديو وشوفه على يوتيوب.</p></div>'
                       f'<div class="shorts">{items}</div>'
                       '<div class="more"><a class="btn ghost" href="https://www.youtube.com/@WamdaAI_AR/shorts" target="_blank" rel="noopener">كل الفيديوهات ←</a></div></section>')
    page_html = (tpl.replace("{{SITE_URL}}", E(SITE_URL or ""))
                    .replace("{{YEAR}}", str(dt.date.today().year))
                    .replace("{{ARTICLES}}", "".join(cards))
                    .replace("{{SHORTS_SECTION}}", shorts_html))
    page_html = wamda_affiliates(page_html)
    write("wamda/index.html", page_html)
    write("wamda/favicon.svg", LOGO_SVG.replace('<svg ', '<svg xmlns="http://www.w3.org/2000/svg" ', 1))
    log(f"wamda: home page written ({len(cards)} articles, {len(shorts)} shorts)")


if __name__ == "__main__":
    build()
