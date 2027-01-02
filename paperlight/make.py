"""Paperlight Studio pages (English, Ramadan for kids): python3 paperlight/make.py writes the html files next to this script.
Separate look and topic from the AI site; build.py only copies the folder to /paperlight/."""
import html, json, os, re
HERE = os.path.dirname(os.path.abspath(__file__))
BASE = "https://khaderhammad1983-crypto.github.io/paperlight"
SHOP = "https://khaderhammad.gumroad.com/l/mtotzv"
FREE = "https://khaderhammad.gumroad.com/l/free-ramadan-calendar"
DATE = "2026-12-31"

DEEDS = [("At home", ["Help set the table for iftar", "Tidy up your room", "Help cook something for iftar", "Help wash the dishes", "Help carry the groceries", "Do not waste any food today"]),
 ("With family", ["Call your grandparents", "Give your mom or dad a hug", "Let someone else go first", "Tell someone why you love them", "Say sorry and make up", "Pray together with your family"]),
 ("For friends and neighbors", ["Share a toy with a friend", "Offer dates to a neighbor", "Make a card for your teacher", "Teach a friend something new", "Say Assalamu alaikum first", "Give someone a big smile"]),
 ("For people in need", ["Put a coin in the charity jar", "Pick a toy to give away", "Make dua for someone who is sick", "Give water to a plant or a bird", "Pick up litter outside", "Choose a gift for Eid"]),
 ("For the heart", ["Say Bismillah before you eat", "Say thank you three times", "Use kind words all day", "Learn a new dua", "Read a story about a prophet", "Listen quietly to the Quran"])]

def ul(items): return "<ul>" + "".join(f"<li>{i}</li>" for i in items) + "</ul>"
def box(img, title, text, label, href, alt):
    return (f'<aside class="box"><img src="img/{img}" alt="{html.escape(alt)}" loading="lazy" width="640" height="360"><div><h3>{title}</h3><p>{text}</p>'
            f'<a class="btn" href="{href}">{label}</a></div></aside>')
BUNDLE = box("bundle.jpg", "The full Ramadan bundle", "All 30 good deed cards, blank cards for your own ideas, two calendars, a goals page and a 61 page activity book with coloring, mazes and word searches. For ages 4 to 8, printable PDF, $4.99.", "See the bundle", SHOP, "Ramadan 2027 kids bundle: calendar, good deed cards and activity book")
CAL = box("free-calendar.jpg", "Free countdown calendar", "The 30 day calendar in color and in black and white, plus the first 6 good deed cards. Enter 0 as the price and it is yours.", "Get the free calendar", FREE, "Free printable Ramadan countdown calendar for kids")
TAGS = box("free-tags.jpg", "Free basket tags and checklist", "Eight gift tags with space for a name, and a one page checklist so nothing gets bought twice. Opens right away, no email needed.", "Download the free tags", "free-ramadan-basket-tags.pdf", "Free printable Ramadan basket tags and checklist")

PAGES = {
"ramadan-basket-ideas-for-kids": dict(title="Ramadan Basket Ideas for Kids, by Age and Budget", nav="Basket ideas", img="free-tags.jpg",
 desc="What to put in a Ramadan basket for toddlers, ages 4 to 8 and ages 9 to 12, what to skip, and how to fill one on a small budget. With free printable tags.",
 lead="A Ramadan basket is a small box of things your child will use during the month. It works best when most of it gets used at iftar, at prayer time or on a quiet afternoon, and only one or two things are there just for fun.",
 body='''<h2 id="start">Start with four things</h2><p>Before you shop, pick one item from each group. Four good items are a full basket.</p>'''+ul(["<b>Something for worship:</b> a small prayer mat, a dua card, a child's Quran story book.","<b>Something to do:</b> crayons and coloring pages, stickers, a puzzle.","<b>Something to give:</b> a charity jar, or a pack of dates to share with a neighbor.","<b>Something to enjoy:</b> a special cup for iftar, a favorite snack, cozy socks for suhoor."])+TAGS+
 '''<h2 id="toddlers">Ages 2 to 4</h2>'''+ul(["A board book about Ramadan or the moon","Chunky crayons and two or three simple coloring pages","A soft prayer mat in their size","A plastic cup and plate used only at iftar","Moon and star stickers"])+'''<p>Keep small toys, coins and hard sweets out of baskets for this age. If you add dates, take out the stones and cut them small.</p>
 <h2 id="ages-4-to-8">Ages 4 to 8</h2><p>This is the age that loves a daily routine, so give them something that lasts all 30 days.</p>'''+ul(["A countdown calendar and a pack of star stickers","Good deed cards in a jar, one to pick each day","A coloring and activity book with crayons that stay in the basket","A charity jar they can decorate","A lantern with a battery light for the iftar table","A small notebook for new words and duas"])+BUNDLE+
 '''<h2 id="ages-9-to-12">Ages 9 to 12</h2>'''+ul(["A Ramadan journal or a plain notebook with a good pen","A water bottle to fill between iftar and suhoor","A simple recipe card so they can make one iftar dish on their own","A book about the prophets at their reading level","A Quran reading tracker they fill in themselves"])+
 '''<h2 id="budget">A basket on a small budget</h2><p>You do not need a new basket. A shoe box, a fruit bowl or a gift bag works.</p>'''+ul(["Print coloring pages and a calendar at home","Wrap a book you already own, or borrow one from the library","Turn a clean jam jar into a charity jar with a paper label","Bake something small together instead of buying sweets","Add a handwritten note. Children keep those."])+
 '''<h2 id="skip">What to skip</h2>'''+ul(["Lots of sweets, which are gone by the second day","Toys with no link to the month, which are better kept for Eid","Decorations your child is not allowed to touch","Anything that needs you to sit and set it up every evening"])+
 '''<h2 id="when">When to give it</h2><p>Many families give the basket a day or two before the month starts, so the calendar is on the wall for day one. Ramadan 2027 is expected to begin around Monday, February 8, depending on the moon sighting where you live.</p>''',
 faq=[("What do you put in a Ramadan basket for kids?","One thing for worship, one thing to do, one thing to give and one thing to enjoy. For ages 4 to 8 that can be a small prayer mat, an activity book, a charity jar and a special cup for iftar."),("When should I give a Ramadan basket?","A day or two before Ramadan begins, so children can hang their calendar and be ready for the first day.")]),
"30-good-deeds-for-kids": dict(title="30 Good Deeds for Kids in Ramadan (One for Every Day)", nav="30 good deeds", img="cards.jpg",
 desc="30 simple Ramadan good deeds for kids ages 4 to 8, sorted by home, family, friends, people in need and the heart. With a good deed jar and a free calendar.",
 lead="Young children are not asked to fast, but they can take part in Ramadan every single day. One small good deed is enough. Here are 30 that a child aged 4 to 8 can do without much help.",
 body="".join(f'<h2 id="{re.sub("[^a-z]+","-",n.lower())}">{n}</h2>'+ul(d) for n,d in DEEDS[:3])+CAL+"".join(f'<h2 id="{re.sub("[^a-z]+","-",n.lower())}">{n}</h2>'+ul(d) for n,d in DEEDS[3:])+
 '''<h2 id="jar">How to make a good deed jar</h2><ol><li>Write each deed on a small card or print ready made cards and cut them out.</li><li>Fold them or stack them in a clean jar. Let your child decorate the lid.</li><li>Pick one card after breakfast or after school, while there is still time to do it.</li><li>At iftar, ask how it went. Then color one star on the calendar.</li></ol>'''+BUNDLE+
 '''<h2 id="tips">Making it stick for 30 days</h2>'''+ul(["Missed a day? Do not double up. Pick the next card and carry on.","Let your child swap a card they really do not want to do.","Praise what they did, for example \"you carried the heavy bag\", more than being good.","Do the deed with them on busy days. Two minutes together still counts.","Leave a few blank cards for ideas your child comes up with."])+
 '''<h2 id="classroom">In the classroom</h2><p>Use one jar for the whole class and pick a card in the morning. Choose deeds that work for every child in the room, such as helping to tidy up, letting someone else go first or making a card for a teacher.</p>''',
 faq=[("What are good deeds for kids in Ramadan?","Small acts they can do on their own: helping set the iftar table, calling grandparents, sharing a toy, putting a coin in the charity jar or offering dates to a neighbor."),("Do young children have to fast in Ramadan?","No. Fasting is not required before puberty. Many families let younger children join in with good deeds, prayers and helping at iftar.")]),
"ramadan-activities-for-kids": dict(title="Ramadan Activities for Kids at Home: a Simple Daily Plan", nav="Activities", img="goals.jpg",
 desc="Easy Ramadan activities for kids ages 4 to 8: a simple daily plan, quiet things to do before iftar, 10 minute ideas, the last ten nights and a classroom list.",
 lead="The hardest hour with children in Ramadan is usually the one before iftar. This plan keeps the day light and gives that hour a job.",
 body='''<h2 id="day">A simple Ramadan day for kids</h2>'''+ul(["<b>Morning:</b> pick a good deed card.","<b>After school:</b> do the good deed, then rest or play outside.","<b>One hour before iftar:</b> one quiet activity from the list below.","<b>Ten minutes before iftar:</b> set the table, put out water and dates, make a dua.","<b>After iftar:</b> color one star on the countdown calendar.","<b>Bedtime:</b> a short story about a prophet."])+CAL+
 '''<h2 id="before-iftar">Quiet activities before iftar</h2>'''+ul(["Color a lantern or a mosque page","Solve a Ramadan word search","Trace and write one new word, such as moon, dates or suhoor","Fold paper napkins for the table","Match pairs with picture cards","Listen to a short surah and draw while listening"])+
 '''<h2 id="ten-minutes">Ten minute ideas with no prep</h2>'''+ul(["Look for the moon from the window and draw its shape","Count out dates, one for each person at the table","Name five things you are thankful for","Draw the food you want at iftar","Say one kind thing to everyone in the room"])+BUNDLE+
 '''<h2 id="not-fasting">Ways to join in when they are not fasting</h2><p>Fasting is not required before puberty, and children often ask why they are left out. Give them a role instead: carry the dates, call everyone to the table, or keep the calendar up to date. If an older child wants to try part of a day, start small and let them stop whenever they need to.</p>
 <h2 id="goals">Set goals together</h2><p>Sit down before the first day and pick three things: one to learn, one way to help and one habit of kindness. Write them down and hang them where your child can see them. <a href="free-ramadan-goals-page.pdf">Print the free goals page</a>.</p>
 <h2 id="last-ten">The last ten nights with kids</h2>'''+ul(["Learn one short dua and repeat it each night","Wrap a gift for someone in need","Make Eid cards for grandparents and neighbors","Let them stay up a little later one night to pray with you"])+
 '''<h2 id="week-before">The week before Ramadan</h2>'''+ul(["Print the calendar and hang it at your child's height","Cut out the good deed cards","Decorate a charity jar","Choose a cup or plate for iftar","Read one book about Ramadan"])+
 '''<h2 id="classroom">In the classroom</h2>'''+ul(["A shared good deed jar","A star on the class calendar each morning","A coloring or word search table for early finishers","A chance for Muslim students to share how their family spends the month, if they would like to"]),
 faq=[("How can I keep kids busy before iftar?","Pick one quiet activity for the hour before iftar, such as coloring, a word search or folding napkins, then give them the job of setting the table for the last ten minutes."),("How do you make Ramadan fun for a 5 year old?","Keep a daily routine they can see: one good deed card in the day and one star to color on a calendar after iftar.")]),
"ramadan-countdown-calendar-for-kids": dict(title="Free Ramadan Countdown Calendar for Kids (30 Days to Eid)", nav="Free calendar", img="free-calendar.jpg",
 desc="A free printable Ramadan countdown calendar for kids, in color and in black and white. How to use it, where to hang it and what to do on day 30.",
 lead="Thirty days is hard to picture when you are five. A calendar with one star for each day makes it something a child can see and touch.",
 body=CAL+'''<h2 id="use">How to use it</h2><ol><li>Print one copy for each child. Use the color page for stickers and ticks, and the black and white page for coloring in.</li><li>Write the name at the top and hang it low enough for your child to reach.</li><li>Color one star each evening after iftar, once the day's good deed is done.</li><li>On the last star, take a photo with the finished page.</li></ol>
 <h2 id="color-or-bw">Color or black and white?</h2><p>The color page looks good on the wall from the first day. The black and white page uses much less ink and gives your child something to do every evening. For a class, print the black and white one.</p>
 <h2 id="print">Printing tips</h2>'''+ul(["It fits US Letter and A4. Choose \"fit to page\".","Thicker paper holds up better for 30 days on a fridge.","Slip it in a plastic sleeve and use a dry wipe pen to use it again next year."])+BUNDLE+
 '''<h2 id="days">What if Ramadan has 29 days?</h2><p>The month is 29 or 30 days long, depending on the moon. If Eid comes a day early, let your child color the last star as an Eid star.</p>
 <h2 id="dates">Ramadan 2027 dates</h2><p>Ramadan 2027 is expected to begin around Monday, February 8, and Eid al-Fitr around March 9 or 10. The exact days depend on the moon sighting where you live, so check with your local mosque.</p>''',
 faq=[("Is the Ramadan calendar really free?","Yes. Enter 0 as the price at checkout and download the PDF."),("When does Ramadan 2027 start?","It is expected to begin around Monday, February 8, 2027, depending on the moon sighting.")]),
}

CSS = """*{box-sizing:border-box}html{scroll-behavior:smooth;-webkit-text-size-adjust:100%}body{margin:0;background:#fffaf0;color:#241c4a;font:18px/1.65 'Atkinson Hyperlegible',Verdana,sans-serif}
h1,h2,h3,.logo,.btn,nav{font-family:Poppins,'Trebuchet MS',sans-serif}img{max-width:100%;display:block;height:auto}a{color:#1f5f8b}
header{background:#1d1450}.in{max-width:1040px;margin:0 auto;padding:0 20px}header .in{display:flex;flex-wrap:wrap;align-items:center;justify-content:space-between;gap:6px 28px;padding-top:14px;padding-bottom:14px}
.logo{color:#f9c638;font-weight:700;font-size:20px;text-decoration:none}nav{display:flex;flex-wrap:wrap;gap:4px 20px}nav a{color:#fff;text-decoration:none;font-size:15px;padding:6px 0}nav a:hover,nav a[aria-current]{text-decoration:underline;text-decoration-color:#f9c638;text-decoration-thickness:3px;text-underline-offset:6px}
.hero{background:#f9c638}.hero .in{display:grid;grid-template-columns:1.05fr 1fr;gap:40px;align-items:center;padding-top:46px;padding-bottom:46px}h1{font-size:clamp(32px,4.6vw,50px);line-height:1.1;margin:0 0 16px;letter-spacing:-.02em;text-wrap:balance}.hero p{margin:0 0 22px;font-size:19px}.hero img{border-radius:14px}
article{max-width:720px;margin:0 auto;padding:10px 20px 40px}h2{font-size:27px;line-height:1.25;margin:44px 0 10px}h3{font-size:21px;margin:0 0 6px;line-height:1.3}li{margin:7px 0}ul,ol{padding-left:24px}li::marker{color:#d1503f;font-weight:700}
.btn{display:inline-block;background:#1d1450;color:#f9c638;text-decoration:none;font-weight:600;font-size:17px;padding:12px 22px;border-radius:10px}.btn:hover{background:#33246f}
.box{display:grid;grid-template-columns:260px 1fr;gap:24px;align-items:center;background:#e4f3f8;border-radius:16px;padding:22px;margin:38px 0}.box img{border-radius:10px}.box p{margin:0 0 14px;font-size:16.5px;line-height:1.55}
.cards{display:grid;grid-template-columns:1fr 1fr;gap:30px;padding-top:46px;padding-bottom:20px}.cards a{text-decoration:none;color:inherit}.cards img{border-radius:14px;margin-bottom:14px}.cards a:hover h2{text-decoration:underline;text-decoration-color:#d1503f}.cards h2{margin:0 0 6px;font-size:23px}.cards p{margin:0;font-size:17px}
footer{background:#1d1450;color:#e9e4ff;margin-top:40px;font-size:15.5px}footer .in{padding-top:28px;padding-bottom:28px}footer a{color:#f9c638}
@media(max-width:760px){body{font-size:17px}.hero .in,.cards{grid-template-columns:1fr;gap:24px}.hero .in{padding-top:30px;padding-bottom:30px}.box{grid-template-columns:1fr}}"""

def shell(path, title, desc, img, main, ld):
    nav = "".join(f'<a href="{s}.html"{" aria-current=page" if path==s+".html" else ""}>{p["nav"]}</a>' for s,p in PAGES.items())
    url = f"{BASE}/{path if path!='index.html' else ''}"
    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>{html.escape(title)} | Paperlight Studio</title><meta name="description" content="{html.escape(desc)}"><link rel="canonical" href="{url}">
<meta property="og:type" content="article"><meta property="og:title" content="{html.escape(title)}"><meta property="og:description" content="{html.escape(desc)}"><meta property="og:image" content="{BASE}/img/{img}"><meta property="og:url" content="{url}"><meta property="og:site_name" content="Paperlight Studio"><meta name="twitter:card" content="summary_large_image">
<link rel="icon" href="icon.svg" type="image/svg+xml"><link rel="preconnect" href="https://fonts.googleapis.com"><link rel="stylesheet" href="https://fonts.googleapis.com/css2?family=Atkinson+Hyperlegible:wght@400;700&family=Poppins:wght@600;700&display=swap">
<style>{CSS}</style><script type="application/ld+json">{json.dumps(ld)}</script></head><body>
<header><div class="in"><a class="logo" href="./">Paperlight Studio</a><nav>{nav}<a href="ramadan-calendar-arabic.html" lang="ar">بالعربي</a></nav></div></header>
{main}
<footer><div class="in">Paperlight Studio makes printable books and cards for kids. The free printables are for personal and single classroom use. <a href="https://www.pinterest.com/khaderhammad1983/ramadan-activities-for-kids/">Follow us on Pinterest</a>.</div></footer></body></html>"""

def main():
    for s,p in PAGES.items():
        faq = "<h2 id=\"questions\">Quick answers</h2>" + "".join(f"<h3>{q}</h3><p>{a}</p>" for q,a in p["faq"])
        more = "<h2>Read next</h2>" + ul([f'<a href="{o}.html">{html.escape(q["title"])}</a>' for o,q in PAGES.items() if o!=s])
        m = f'<div class="hero"><div class="in"><div><h1>{html.escape(p["title"])}</h1><p>{p["lead"]}</p></div><img src="img/{p["img"]}" alt="" width="1280" height="720"></div></div><article>{p["body"]}{faq}{more}</article>'
        ld = {"@context":"https://schema.org","@graph":[{"@type":"Article","headline":p["title"],"description":p["desc"],"image":f"{BASE}/img/{p['img']}","datePublished":DATE,"author":{"@type":"Organization","name":"Paperlight Studio"},"mainEntityOfPage":f"{BASE}/{s}.html"},
              {"@type":"FAQPage","mainEntity":[{"@type":"Question","name":q,"acceptedAnswer":{"@type":"Answer","text":a}} for q,a in p["faq"]]}]}
        open(os.path.join(HERE,s+".html"),"w",encoding="utf-8").write(shell(s+".html",p["title"],p["desc"],p["img"],m,ld))
    cards = "".join(f'<a href="{s}.html"><img src="img/{p["img"]}" alt="" width="1280" height="720" loading="lazy"><h2>{html.escape(p["title"])}</h2><p>{html.escape(p["desc"])}</p></a>' for s,p in PAGES.items())
    m = f'<div class="hero"><div class="in"><div><h1>Ramadan printables and ideas for kids</h1><p>Simple things children aged 4 to 8 can do every day of the month. Start with the free calendar, then pick an idea.</p><a class="btn" href="{FREE}">Get the free calendar</a></div><img src="img/bundle.jpg" alt="Ramadan calendar, good deed cards and activity book" width="1280" height="720"></div></div><div class="in cards">{cards}</div><article>{BUNDLE}</article>'
    open(os.path.join(HERE,"index.html"),"w",encoding="utf-8").write(shell("index.html","Ramadan Printables and Ideas for Kids","Free Ramadan printables, good deeds, basket ideas and activities for kids ages 4 to 8.","bundle.jpg",m,{"@context":"https://schema.org","@type":"WebSite","name":"Paperlight Studio","url":BASE+"/"}))
    open(os.path.join(HERE,"icon.svg"),"w").write('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 100 100"><rect width="100" height="100" rx="22" fill="#1d1450"/><path d="M60 18A34 34 0 1 0 82 66 28 28 0 1 1 60 18Z" fill="#f9c638"/></svg>')
if __name__ == "__main__": main()
