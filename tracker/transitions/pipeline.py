#!/usr/bin/env python3
"""Governor Transitions Tracker: daily ingest.

The successor to the Governors '26 candidates tracker. The races are over, so
this one follows what each governor-elect and their transition team actually
DO between election and inauguration (and the first weeks after): who they
hire or name, how the transition is organised, what they commit to doing, and
what they say about how they will run the state.

Unlike the candidates pipeline this is deliberately BROAD. There is no
four-competency gate: a Department of Labor commissioner pick matters to
Recoding America's engagement even when it touches no competency, because the
point is to know what is moving before walking into a room with that team.
The four competencies survive only as a tag and in `ra_signal`, which ranks.

Sources, per governor-elect (rows in 'Gov Candidates' with status=elected and
track_transition checked):
  1. Google News RSS on the governor-elect's name, and on "<State>
     governor-elect / transition", so a story that names only the transition
     office still lands.
  2. The transition's own newsroom: an RSS feed when there is one
     (transition_feed), otherwise the links on its news page (transition_news_url).

Two LLM stages, because the name queries are noisy (two of the governors-elect
are sitting U.S. senators, one a sitting AG, and their day jobs fill the feed):
  - TRIAGE (haiku, one call per governor, headlines only) picks which items are
    worth reading at all.
  - CLASSIFY (haiku, one call per surviving item, with article text) writes the
    row: category, headline, summary, people named, ra_signal.
Transition-site items skip triage: everything a transition office publishes is
in scope.

Writes one row per ARTICLE to 'Transition Developments' and one row per newly
named PERSON to 'Transition Appointments'. tracker/transitions/brief.py turns a
day of those into the email.

Usage:
    python -m tracker.transitions.pipeline                 # last 2 days, all tracked
    python -m tracker.transitions.pipeline --days 7        # catch-up / first run
    python -m tracker.transitions.pipeline --state MN,CO   # a basket
    python -m tracker.transitions.pipeline --dry-run --out x.json   # no Airtable writes
"""
import argparse
import concurrent.futures
import hashlib
import json
import re
import sys
import unicodedata
import urllib.parse
from datetime import date, datetime, timedelta, timezone

import requests
from anthropic import Anthropic
from pyairtable import Api

from tracker.shared.wim import _COMMON

from tracker.candidates.pipeline import (
    AIRTABLE_BASE_ID, AIRTABLE_TOKEN, ANTHROPIC_API_KEY, BODY_CHARS,
    BODY_MIN_CHARS, BODY_TIMEOUT, CANDIDATES_TABLE, POSTAL_TO_NAME, UA,
    _host_wait, ensure_table, entry_date, extract_body, fetch_body,
    name_variants, parse_feed, parse_json_response, strip_html,
)

DEVELOPMENTS_TABLE = "Transition Developments"
APPOINTMENTS_TABLE = "Transition Appointments"
TRIAGE_MODEL = "claude-haiku-4-5"
CLASSIFY_MODEL = "claude-haiku-4-5"
CLASSIFY_WORKERS = 8
BODY_WORKERS = 6
PER_QUERY_CAP = 100

CATEGORIES = [
    "appointment",          # a person named to a job: cabinet, governor's office, agency head
    "transition-team",      # how the transition itself is organised: chairs, committees, hiring portals
    "priority-agenda",      # stated priorities, day-one / first-100-days commitments, planned EOs
    "budget-fiscal",        # budget posture, deficits, fiscal plans
    "governing-statement",  # interviews, speeches, statements about how they will run the state
    "outgoing-handoff",     # dealings with the outgoing administration or legislature over the handoff
    "inauguration",         # inauguration dates, events, logistics
    "other",
]
PERSON_KINDS = ["appointed", "nominated", "transition-role", "retained", "departing", "reported-pick"]
COMPETENCY_CHOICES = ["civil-service", "procedure", "digital", "incentives"]

DEV_FIELDS = [
    {"name": "Name", "type": "singleLineText"},
    {"name": "governor", "type": "singleLineText"},
    {"name": "state", "type": "singleLineText"},
    {"name": "date", "type": "date", "options": {"dateFormat": {"name": "iso"}}},
    {"name": "category", "type": "singleSelect",
     "options": {"choices": [{"name": c} for c in CATEGORIES]}},
    {"name": "short_title", "type": "singleLineText"},
    {"name": "headline", "type": "multilineText"},
    {"name": "summary", "type": "multilineText"},
    {"name": "why_it_matters", "type": "multilineText"},
    {"name": "people", "type": "multilineText"},
    {"name": "competency", "type": "multipleSelects",
     "options": {"choices": [{"name": c} for c in COMPETENCY_CHOICES]}},
    {"name": "ra_signal", "type": "number", "options": {"precision": 0}},
    {"name": "origin", "type": "singleSelect",
     "options": {"choices": [{"name": "google-news"}, {"name": "transition-site"}]}},
    {"name": "source_urls", "type": "multilineText"},
    {"name": "source_outlets", "type": "singleLineText"},
    {"name": "url", "type": "singleLineText"},
    {"name": "ingested_at", "type": "dateTime",
     "options": {"dateFormat": {"name": "iso"}, "timeFormat": {"name": "24hour"},
                 "timeZone": "utc"}},
]
APPT_FIELDS = [
    {"name": "Name", "type": "singleLineText"},
    {"name": "person", "type": "singleLineText"},
    {"name": "role", "type": "singleLineText"},
    {"name": "agency", "type": "singleLineText"},
    {"name": "kind", "type": "singleSelect",
     "options": {"choices": [{"name": k} for k in PERSON_KINDS]}},
    {"name": "background", "type": "multilineText"},
    {"name": "state", "type": "singleLineText"},
    {"name": "governor", "type": "singleLineText"},
    {"name": "announced", "type": "date", "options": {"dateFormat": {"name": "iso"}}},
    {"name": "source_url", "type": "url"},
    {"name": "appt_key", "type": "singleLineText"},
    {"name": "ingested_at", "type": "dateTime",
     "options": {"dateFormat": {"name": "iso"}, "timeFormat": {"name": "24hour"},
                 "timeZone": "utc"}},
]

# Fields added to the existing 'Gov Candidates' roster. The roster stays the
# spine: the same row that tracked the candidate now tracks the governor-elect.
ROSTER_FIELDS = [
    {"name": "track_transition", "type": "checkbox",
     "options": {"icon": "check", "color": "greenBright"}},
    {"name": "inauguration_date", "type": "date", "options": {"dateFormat": {"name": "iso"}}},
    {"name": "transition_site", "type": "url"},
    {"name": "transition_news_url", "type": "url"},
    {"name": "transition_feed", "type": "url"},
    {"name": "transition_query", "type": "singleLineText"},
]

RA_CONTEXT = """Recoding America works with new governors' teams on how the
state runs itself: who leads operations (a COO / delivery function), the
civil-service and hiring system, the state's own technology (CIO, digital
service, product model), red tape and permitting, and outcome-focused
management. The team is actively talking to these transitions and wants to
walk into every meeting knowing what each one has just done or said."""

TRIAGE_PROMPT = RA_CONTEXT + """

You triage a batch of news HEADLINES about ONE governor-elect, between the
November 2026 election and their inauguration. Pick the items worth reading.

KEEP an item if it is plausibly about the incoming administration taking
shape or about how this person will govern the state:
  - any person named, hired, kept on, or reported as a pick: chief of staff,
    cabinet secretaries, agency heads, commissioners, governor's-office staff,
    transition chairs and committees;
  - how the transition is organised: teams, advisory councils, hiring portals,
    listening tours, policy committees;
  - stated priorities, day-one or first-100-days plans, promised executive
    orders, budget plans, interviews and speeches about governing;
  - dealings with the outgoing governor, legislature, or agencies over the
    handoff; inauguration plans.
DROP:
  - their CURRENT job, when it is not about the state they will run (a senator's
    floor votes and committee work, an attorney general's litigation), unless
    the item ties it to how they will govern;
  - election post-mortems, vote counts, recounts that are settled, punditry
    about national politics or 2028;
  - items that mention them only in passing, items about someone else with the
    same name, sports, obituaries, lifestyle;
  - the outgoing governor's own actions, unless the item is about the handoff.
When unsure, KEEP: a later step reads the article and can still drop it.

Input: JSON list of {i, title, outlet}. Output ONLY JSON: {"keep": [i, ...]}"""

# One definition of "in Recoding America's lane", shared by the per-article
# classifier, the re-score pass, and the email's per-development call. The first
# version let the model promote a plain chief-of-staff pick to 3 by reading an
# operations focus into the appointee's resume ("Khan's appointment signals
# operations focus"), and the email let any single over-scored article lift a
# whole state into "in our lane". Both are closed here: score the JOB, not the
# person, and never infer a focus.
LANE_RULE = """
LANE RULE (ra_signal). Score the ROLE or the ACTION, never the person's
background, and never infer a focus or priority that is not stated.
  3 = squarely in Recoding America's lane. ONLY:
      - a named role whose job IS one of these: chief operating officer,
        delivery or operations lead, CIO / chief technology / chief digital or
        data officer, head of the department of administration / management /
        personnel / HR, state budget or management-and-budget director;
      - a stated plan, order, or structure about: civil-service or state
        hiring reform, the state's own technology or digital service, red tape
        / permitting / regulatory reform, performance or outcomes management,
        government efficiency reviews of state agencies;
      - a transition structure that explicitly assigns one of those topics
        (e.g. a "government efficiency" or "technology" transition committee).
  2 = matters for engagement but outside the lane: chief of staff (any chief
      of staff, whatever their resume), general counsel, other cabinet and
      agency heads, transition chairs, overall priorities, budget posture.
  1 = context: inauguration logistics, ceremonial, minor items.
"""

CLASSIFY_PROMPT = RA_CONTEXT + """

You read ONE item about a governor-elect's transition and write it up for a
daily briefing read by two people on Recoding America's states team. The
briefing replaces them reading the news themselves, so be concrete: names,
titles, agencies, dates, numbers that appear in the material.

The `body_is` field tells you what evidence you have. With "HEADLINE ONLY",
work from the headline and do not reject it for being thin.

keep=false if, having read it, the item is NOT about the incoming
administration or how this person will govern the state (their Senate or AG
day job, national politics, someone else, the outgoing governor acting on
their own).

ALSO keep=false if it is NOT NEWS. The team wants what happened, not
background. Not news: profiles and "who is" pieces, explainers and "what to
know", recaps of things announced earlier with nothing new, previews of what a
governor "could" do, opinion and editorials, and rewrites that add nothing to
an earlier report. News is a new action, announcement, appointment, decision,
statement, or report, dated in the material. Otherwise keep=true.

event_date must be the date the NEW thing happened or was announced, read
from the material. If the item reports something announced weeks ago, use
that earlier date.

category, one of:
  appointment | transition-team | priority-agenda | budget-fiscal |
  governing-statement | outgoing-handoff | inauguration | other

people: EVERY person the item says the governor-elect (or their transition)
named, hired, nominated, kept on, or is reported to be picking, for an
EXECUTIVE-BRANCH or transition role, plus officials leaving a post because of
the transition. NEVER list: the governor-elect; the lieutenant governor-elect
or any other ELECTED official (legislators, speakers, AGs, superintendents
who won their own election); former governors; people merely quoted,
consulted, or attending; anyone whose name the material does not give. Spell
names exactly as the material does. kind is one of:
appointed | nominated | transition-role | retained | departing | reported-pick
(use transition-role for transition chairs/committee members/advisers; use
reported-pick when the item reports it as expected but not announced).
background: under 15 words from the material, e.g. "former Atlanta COO".

ra_signal: see LANE RULE below.

competencies: any of civil-service | procedure | digital | incentives the
item clearly touches (often none; that is fine).

short_title and headline: report what happened. Never "signals", "eyes",
"weighs in on"; write what was said or done. A plan is a plan: "will sign",
"plans to", never past tense for something that has not happened.

why_it_matters: one line, at most 25 words, for this team: what this tells
them about the incoming administration, following the rules below.
""" + LANE_RULE + _COMMON + """

Output ONLY this JSON (no fences):
{"keep": true,
 "event_date": "YYYY-MM-DD the thing happened/was announced, if stated, else the published date",
 "category": "appointment",
 "short_title": "6-12 words, sentence case, no governor name",
 "headline": "one plain sentence: what happened",
 "summary": "2-3 sentences of substance",
 "why_it_matters": "...",
 "people": [{"name": "", "role": "", "agency": "", "kind": "appointed", "background": ""}],
 "competencies": [],
 "ra_signal": 2}
or {"keep": false, "reason": "one short line"}"""


# --------------------------------------------------------------------------- #
# Roster
# --------------------------------------------------------------------------- #

def load_governors(api, states=None, roster_file=None):
    """Governors-elect to track. Airtable is the source of truth; --roster-file
    exists for testing a basket before the roster is updated."""
    if roster_file:
        govs = json.load(open(roster_file))
    else:
        table = api.base(AIRTABLE_BASE_ID).table(CANDIDATES_TABLE)
        govs = []
        for rec in table.all():
            f = rec["fields"]
            if (f.get("status") or "") != "elected" or not f.get("track_transition"):
                continue
            govs.append({
                "governor": (f.get("candidate") or "").strip(),
                "state": (f.get("state") or "").strip().upper(),
                "party": f.get("party") or "",
                "inauguration_date": f.get("inauguration_date") or "",
                "transition_news_url": f.get("transition_news_url") or "",
                "transition_feed": f.get("transition_feed") or "",
                "transition_query": (f.get("transition_query") or "").strip(),
            })
    if states:
        govs = [g for g in govs if g["state"] in states]
    return [g for g in govs if g.get("governor") and g.get("state")]


# --------------------------------------------------------------------------- #
# Fetch
# --------------------------------------------------------------------------- #

def gnews(q, days):
    q = f"{q} when:{days}d"
    return ("https://news.google.com/rss/search?q=" + urllib.parse.quote(q)
            + "&hl=en-US&gl=US&ceid=US:en")


def queries_for(gov):
    state = POSTAL_TO_NAME.get(gov["state"], gov["state"])
    if gov.get("transition_query"):
        names = gov["transition_query"]
    else:
        names = " OR ".join(f'"{v}"' for v in name_variants(gov["governor"]))
    return [
        f"({names}) ({state} OR governor OR \"governor-elect\" OR transition)",
        f'"{state}" ("governor-elect" OR "gov.-elect" OR "transition team" OR "incoming administration")',
    ]


def _norm_title(t):
    return re.sub(r"[^a-z0-9 ]", "", (t or "").lower())[:90]


def fetch_news(gov, days, min_date):
    seen_titles, items = set(), []
    for q in queries_for(gov):
        dated = []
        for e in parse_feed(gnews(q, days)):
            d = entry_date(e)
            if d and d >= min_date:
                dated.append((d, e))
        dated.sort(key=lambda de: de[0], reverse=True)
        for pub, e in dated[:PER_QUERY_CAP]:
            title, outlet = e.get("title", ""), ""
            if " - " in title:
                title, outlet = title.rsplit(" - ", 1)
            key = _norm_title(title)
            if not e.get("link") or key in seen_titles:
                continue
            seen_titles.add(key)
            items.append(_item(gov, title.strip(), outlet.strip(), pub, e["link"],
                               strip_html(e.get("summary", ""))[:1500], "google-news"))
    return items


def _item(gov, title, outlet, pub, url, stub, origin):
    return {
        "governor": gov["governor"], "state": gov["state"], "party": gov.get("party", ""),
        "title": title, "outlet": outlet, "published": pub.isoformat(), "url": url,
        "body": stub or title, "body_source": "headline-only", "article_url": "",
        "origin": origin,
    }


_POSTISH = re.compile(r"/(news|press|post|posts|release|releases|announcements?|updates?|blog)/|/20\d\d/", re.I)


def fetch_site(gov, min_date):
    """Items from the transition's own newsroom. RSS when available; otherwise
    every same-site link on the news page that looks like a post. Undated HTML
    links are dated today and rely on the URL dedupe to appear once."""
    items = []
    feed = gov.get("transition_feed")
    if feed:
        for e in parse_feed(feed):
            d = entry_date(e) or date.today()
            if d >= min_date and e.get("link"):
                items.append(_item(gov, e.get("title", "").strip(), "Transition office", d,
                                   e["link"], strip_html(e.get("summary", ""))[:1500],
                                   "transition-site"))
        return items
    page = gov.get("transition_news_url")
    if not page:
        return items
    try:
        r = requests.get(page, headers={"User-Agent": UA}, timeout=BODY_TIMEOUT)
        r.raise_for_status()
    except Exception as e:
        print(f"  {gov['state']} transition site fetch failed: {e}")
        return items
    host = urllib.parse.urlparse(page).netloc
    seen = set()
    for href, text in re.findall(r'(?is)<a\b[^>]*href="([^"#]+)"[^>]*>(.*?)</a>', r.text):
        url = urllib.parse.urljoin(page, href)
        u = urllib.parse.urlparse(url)
        title = re.sub(r"\s+", " ", strip_html(text)).strip()
        if (u.netloc != host or url.rstrip("/") == page.rstrip("/") or url in seen
                or len(title) < 20 or not _POSTISH.search(u.path)):
            continue
        seen.add(url)
        it = _item(gov, title, "Transition office", date.today(), url, "", "transition-site")
        it["_html_list"] = True
        items.append(it)
    return items


_MONTHS = {m: i for i, m in enumerate(
    ["january", "february", "march", "april", "may", "june", "july", "august",
     "september", "october", "november", "december"], 1)}


def page_date(html):
    """The post's own publish date, from the usual places a CMS puts it.

    Transition newsrooms scraped as HTML carry no date in the link list, and the
    first version stamped such posts with TODAY. That sent Georgia's Nov 6
    transition-COO announcement out as Dec 8 news. Returns None if no date is
    found, and the caller then treats the post as undated, not as new."""
    for pat in (r'article:published_time"\s+content="(\d{4}-\d{2}-\d{2})',
                r'"datePublished"\s*:\s*"(\d{4}-\d{2}-\d{2})',
                r'<time[^>]*datetime="(\d{4}-\d{2}-\d{2})'):
        m = re.search(pat, html, re.I)
        if m:
            try:
                return date.fromisoformat(m.group(1))
            except ValueError:
                pass
    m = re.search(r"\b(January|February|March|April|May|June|July|August|September|October|"
                  r"November|December) (\d{1,2}), (20\d\d)\b", html)
    if m:
        try:
            return date(int(m.group(3)), _MONTHS[m.group(1).lower()], int(m.group(2)))
        except ValueError:
            pass
    return None


def fetch_direct(item):
    """Body and real date for a transition-site item (a real URL, not a Google
    News token)."""
    try:
        _host_wait(urllib.parse.urlparse(item["url"]).netloc)
        r = requests.get(item["url"], headers={"User-Agent": UA}, timeout=BODY_TIMEOUT)
        if r.status_code == 200:
            d = page_date(r.text)
            item["dated"] = d is not None
            if d:
                item["published"] = d.isoformat()
            body = extract_body(r.text)
            if len(body) >= BODY_MIN_CHARS // 2:
                item["body"], item["body_source"] = body[:BODY_CHARS], "article"
                item["article_url"] = item["url"]
    except Exception:
        pass
    return item


# Sites that republish other outlets' stories as AI rewrites, often days late
# and stripped of the original's detail. They padded the email with "news"
# that was a rehash. Matched on the resolved publisher URL or the outlet name.
LOW_QUALITY = ("wisevoter.com", "demokratis.co.id", "peradaban.id", "ssbcrack.com",
               "bsinews.id", "newsbreak.com", "msn.com/en-us/news/other")


def _low_quality(item):
    target = f"{item.get('article_url') or ''} {item.get('outlet') or ''}".lower()
    return any(d in target or d.split(".")[0] == (item.get("outlet") or "").lower() for d in LOW_QUALITY)


def enrich(items):
    def one(it):
        return fetch_direct(it) if it["origin"] == "transition-site" else fetch_body(it)
    with concurrent.futures.ThreadPoolExecutor(max_workers=BODY_WORKERS) as ex:
        list(ex.map(one, items))
    got = sum(1 for i in items if i["body_source"] == "article")
    print(f"Article bodies fetched: {got}/{len(items)}")


# --------------------------------------------------------------------------- #
# LLM
# --------------------------------------------------------------------------- #

def triage(client, gov, items):
    """One cheap call per governor over headlines. Returns the kept subset."""
    if not items:
        return []
    batch = [{"i": n, "title": it["title"], "outlet": it["outlet"]} for n, it in enumerate(items)]
    user = json.dumps({"governor_elect": gov["governor"],
                       "state": POSTAL_TO_NAME.get(gov["state"], gov["state"]),
                       "items": batch})
    try:
        resp = client.messages.create(
            model=TRIAGE_MODEL, max_tokens=1500,
            system=[{"type": "text", "text": TRIAGE_PROMPT, "cache_control": {"type": "ephemeral"}}],
            messages=[{"role": "user", "content": user}])
        keep = set(parse_json_response(resp.content[0].text).get("keep") or [])
    except Exception as e:
        # Fail open: a broken triage call should cost money, not coverage.
        print(f"  {gov['state']} triage error ({e}); keeping all {len(items)}")
        return items
    return [it for n, it in enumerate(items) if n in keep]


def classify(client, item):
    user = json.dumps({
        "governor_elect": item["governor"],
        "state": POSTAL_TO_NAME.get(item["state"], item["state"]),
        "title": item["title"], "outlet": item["outlet"], "published": item["published"],
        "source": ("the transition office's own website" if item["origin"] == "transition-site"
                   else "news coverage"),
        "body": item["body"],
        "body_is": ("full article text" if item["body_source"] == "article"
                    else "HEADLINE ONLY - no article text available"),
    })
    resp = client.messages.create(
        model=CLASSIFY_MODEL, max_tokens=3000,
        system=[{"type": "text", "text": CLASSIFY_PROMPT, "cache_control": {"type": "ephemeral"}}],
        messages=[{"role": "user", "content": user}])
    return parse_json_response(resp.content[0].text)


# --------------------------------------------------------------------------- #
# Rows
# --------------------------------------------------------------------------- #

def _valid_date(s, fallback):
    try:
        d = date.fromisoformat((s or "")[:10])
        # A model-supplied date far from the publish date is a misread.
        delta = (d - date.fromisoformat(fallback)).days
        # Earlier is allowed (an article about something announced weeks ago
        # keeps that date); later than publication is a misread.
        if -60 <= delta <= 1:
            return d.isoformat()
    except ValueError:
        pass
    return fallback


def build_dev_row(item, v, ingested_at):
    people = v.get("people") or []
    people_lines = "\n".join(
        f"{p.get('name','').strip()} — {p.get('role','').strip()}"
        + (f" ({p['agency'].strip()})" if (p.get("agency") or "").strip() else "")
        + f" [{p.get('kind','')}]"
        for p in people if (p.get("name") or "").strip())
    cat = v.get("category") if v.get("category") in CATEGORIES else "other"
    try:
        sig = int(v.get("ra_signal") or 1)
    except (TypeError, ValueError):
        sig = 1
    headline = (v.get("headline") or item["title"]).strip()
    row = {
        "Name": f"{item['state']} — {headline}"[:255],
        "governor": item["governor"], "state": item["state"],
        "date": _valid_date(v.get("event_date"), item["published"]),
        "category": cat,
        "short_title": ((v.get("short_title") or "").strip() or headline)[:120],
        "headline": headline,
        "summary": (v.get("summary") or "").strip(),
        "why_it_matters": (v.get("why_it_matters") or "").strip(),
        "people": people_lines,
        "ra_signal": min(max(sig, 1), 3),
        "origin": item["origin"],
        "source_urls": item.get("article_url") or item["url"],
        "source_outlets": item["outlet"],
        "url": item["url"],
        "ingested_at": ingested_at,
    }
    comps = [c for c in (v.get("competencies") or []) if c in COMPETENCY_CHOICES]
    if comps:
        row["competency"] = comps
    return row


def person_key(state, person):
    """One key per person per state, robust to the spelling drift seen across
    outlets (Rodríguez/Rodriguez, "Dr. Lisa Parady"/"Lisa Parady"): accents,
    honorifics and middle names are ignored, so it is first initial + surname.
    Role is deliberately NOT in the key; outlets word the same job ten ways."""
    s = unicodedata.normalize("NFKD", person or "").encode("ascii", "ignore").decode().lower()
    words = [w for w in re.findall(r"[a-z'-]+", s) if w not in ("dr", "mr", "ms", "mrs", "jr", "sr", "ii", "iii")]
    if len(words) < 2:
        return ""
    return hashlib.sha1(f"{state}|{words[0][0]}|{words[-1]}".encode()).hexdigest()[:16]


# Despite the prompt, the model lists elected officials and ceremonial roles
# (Lt. Govs, Speakers, inaugural co-chairs) and placeholders like "[Not named
# in source]" often enough that a code check is the reliable line.
_NOT_A_PICK = re.compile(
    r"lieutenant governor|\blt\.? ?gov|speaker|senate (president|leader)|minority leader|majority leader|"
    r"state (senator|representative)|^governor(-elect)?$|inaugural|honorary", re.I)


def is_named_executive_pick(name, role):
    if re.search(r"[\[\]]|unknown|not (named|provided|specified)|unnamed", name, re.I):
        return False
    return not _NOT_A_PICK.search(role or "")


_VAGUE_ROLE = re.compile(r"^(unspecified|unknown|staff( member)?|appointee|role (not|un)\w*)$|not specified|not provided", re.I)


def role_norm(role):
    """Coarse job label used only to vote: outlets word one job ten ways."""
    r = re.sub(r"[^a-z ]", "", (role or "").lower())
    for word in ("chief of staff", "general counsel", "lieutenant", "commissioner", "director",
                 "secretary", "adviser", "advisor", "chair", "attorney general", "superintendent"):
        if word in r:
            return word
    return r[:30]


def consolidate_people(recs):
    """All mentions of ONE person -> one record. Role by majority across
    sources, ignoring vague roles, because a single article that garbles an
    appointments round ("Sam Clark, Commissioner") otherwise wins by arriving
    first. Background: the longest (most informative, not a claim about the job)."""
    real = [r for r in recs if r.get("role") and not _VAGUE_ROLE.search(r["role"].strip())] or recs
    votes = {}
    for r in real:
        votes[role_norm(r.get("role"))] = votes.get(role_norm(r.get("role")), 0) + 1
    best = max(votes, key=votes.get) if votes else ""
    pick = max((r for r in real if role_norm(r.get("role")) == best),
               key=lambda r: len(r.get("role") or "") + len(r.get("agency") or ""), default=recs[0])
    bg = max((r.get("background") or "" for r in recs), key=len)
    return dict(pick, background=bg)


def build_appt_rows(item, v, row, ingested_at):
    out = []
    for p in v.get("people") or []:
        name = (p.get("name") or "").strip()
        key = person_key(item["state"], name)
        # The model still occasionally lists the governor-elect or a nameless
        # "Unknown"; a one-word name cannot be keyed or acted on either.
        if not key or key == person_key(item["state"], item["governor"]):
            continue
        if not is_named_executive_pick(name, p.get("role") or ""):
            continue
        kind = p.get("kind") if p.get("kind") in PERSON_KINDS else "appointed"
        role = (p.get("role") or "").strip()
        out.append({
            "Name": f"{item['state']} — {name}: {role}"[:255],
            "person": name, "role": role, "agency": (p.get("agency") or "").strip(),
            "kind": kind, "background": (p.get("background") or "").strip(),
            "state": item["state"], "governor": item["governor"],
            "announced": row["date"], "source_url": row["source_urls"],
            "appt_key": key,
            "ingested_at": ingested_at,
        })
    return out


RESCORE_PROMPT = RA_CONTEXT + """

You re-score already-written items about governor transitions under a
corrected rule. For each item return ra_signal, and rewrite short_title and
why_it_matters so they obey the rules below (keep them if they already do).
short_title: 6-12 words, sentence case, no governor name, reports what
happened; never "signals"; a plan stays a plan ("plans to", "will").
""" + LANE_RULE + _COMMON + """
Output ONLY JSON: {"items": [{"id": "<id>", "ra_signal": 2, "short_title": "...", "why_it_matters": "..."}]}"""

RESCORE_MODEL = "claude-sonnet-4-6"


def rescore(api, states=None, batch=20):
    """One-off after a scoring-rule change: re-score stored rows from their own
    summaries (no re-fetch), rewrite short_title + why_it_matters, PATCH back."""
    table = api.base(AIRTABLE_BASE_ID).table(DEVELOPMENTS_TABLE)
    recs = [r for r in table.all() if not states or r["fields"].get("state") in states]
    client = Anthropic(api_key=ANTHROPIC_API_KEY)
    chunks = [recs[i:i + batch] for i in range(0, len(recs), batch)]

    def one(chunk):
        items = [{"id": r["id"], "state": r["fields"].get("state"),
                  "category": r["fields"].get("category"), "headline": r["fields"].get("headline"),
                  "summary": r["fields"].get("summary"), "people": r["fields"].get("people", ""),
                  "short_title": r["fields"].get("short_title"),
                  "why_it_matters": r["fields"].get("why_it_matters")} for r in chunk]
        resp = client.messages.create(model=RESCORE_MODEL, max_tokens=8000, system=RESCORE_PROMPT,
                                      messages=[{"role": "user", "content": json.dumps({"items": items})}])
        return parse_json_response(resp.content[0].text).get("items") or []

    updates, before = [], {r["id"]: r["fields"].get("ra_signal") for r in recs}
    with concurrent.futures.ThreadPoolExecutor(max_workers=6) as ex:
        for out in ex.map(one, chunks):
            for it in out:
                if it.get("id") not in before:
                    continue
                try:
                    sig = min(max(int(it.get("ra_signal") or 1), 1), 3)
                except (TypeError, ValueError):
                    continue
                f = {"ra_signal": sig}
                if (it.get("short_title") or "").strip():
                    f["short_title"] = it["short_title"].strip()[:120]
                if (it.get("why_it_matters") or "").strip():
                    f["why_it_matters"] = it["why_it_matters"].strip()
                updates.append({"id": it["id"], "fields": f})
    table.batch_update(updates)
    moved = {}
    for u in updates:
        k = (before[u["id"]], u["fields"]["ra_signal"])
        moved[k] = moved.get(k, 0) + 1
    print(f"Re-scored {len(updates)}/{len(recs)} rows. (old -> new): "
          + ", ".join(f"{a}->{b}: {n}" for (a, b), n in sorted(moved.items(), key=str)))


# --------------------------------------------------------------------------- #
# Main
# --------------------------------------------------------------------------- #

def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--days", type=int, default=2)
    ap.add_argument("--state", default="", help="comma-separated postal codes")
    ap.add_argument("--roster-file", default=None, help="JSON roster instead of Airtable (testing)")
    ap.add_argument("--dry-run", action="store_true", help="no Airtable writes")
    ap.add_argument("--out", default=None, help="also write kept rows as JSON here")
    ap.add_argument("--rescore", action="store_true",
                    help="re-score stored rows under the current LANE_RULE and exit")
    ap.add_argument("--ensure-roster-fields", action="store_true",
                    help="add the transition fields to 'Gov Candidates' and exit")
    args = ap.parse_args()

    api = Api(AIRTABLE_TOKEN)
    if args.ensure_roster_fields:
        ensure_table(api, AIRTABLE_BASE_ID, CANDIDATES_TABLE, ROSTER_FIELDS)
        print("Roster fields ensured.")
        return

    states = {s.strip().upper() for s in args.state.split(",") if s.strip()} or None
    if args.rescore:
        rescore(api, states)
        return
    govs = load_governors(api, states, args.roster_file)
    if not govs:
        sys.exit("No tracked governors-elect (status=elected + track_transition) in 'Gov Candidates'.")
    min_date = date.today() - timedelta(days=args.days)
    ingested_at = datetime.now(timezone.utc).isoformat()
    print(f"Tracking {len(govs)} governors-elect: {', '.join(g['state'] for g in govs)} "
          f"(since {min_date})")

    news, site = {}, []
    with concurrent.futures.ThreadPoolExecutor(max_workers=6) as ex:
        for g, items in zip(govs, ex.map(lambda g: fetch_news(g, args.days, min_date), govs)):
            news[g["state"]] = items
    for g in govs:
        site.extend(fetch_site(g, min_date))
    print(f"Fetched {sum(len(v) for v in news.values())} news items, {len(site)} transition-site items")

    dev_table = appt_table = None
    dev_map = appt_map = {}
    if not args.dry_run:
        dev_table, dev_map = ensure_table(api, AIRTABLE_BASE_ID, DEVELOPMENTS_TABLE, DEV_FIELDS)
        appt_table, appt_map = ensure_table(api, AIRTABLE_BASE_ID, APPOINTMENTS_TABLE, APPT_FIELDS)
        # Every URL ever SEEN, kept or not, so nothing is classified twice. The
        # 'url' column only holds kept items, so the seen-but-dropped set
        # lives in a small ledger table-less form: a seen-URL row is cheap, but
        # we avoid it — dropped items simply get re-triaged on the next run
        # while they are still in the 2-day window (one cheap headline call).
        seen = {(r["fields"].get(dev_map["url"]) or "") for r in dev_table.all(fields=[dev_map["url"]])}
        for st in news:
            news[st] = [i for i in news[st] if i["url"] not in seen]
        site = [i for i in site if i["url"] not in seen]

    client = Anthropic(api_key=ANTHROPIC_API_KEY)
    to_read = list(site)
    gov_by_state = {g["state"]: g for g in govs}
    with concurrent.futures.ThreadPoolExecutor(max_workers=6) as ex:
        results = ex.map(lambda st: (st, triage(client, gov_by_state[st], news[st])), list(news))
        for st, kept in results:
            print(f"  triage {st}: {len(kept)}/{len(news[st])} worth reading")
            to_read.extend(kept)
    if not to_read:
        print("Nothing new.")
        return
    enrich(to_read)
    before = len(to_read)
    to_read = [i for i in to_read if not _low_quality(i)
               and not (i["origin"] == "transition-site" and i["published"] < min_date.isoformat())
               and not (i["origin"] == "transition-site" and i.get("dated") is False and i.get("_html_list"))]
    if before - len(to_read):
        print(f"Dropped {before - len(to_read)} old, undated, or content-farm items before classify")

    kept, dropped, errors = [], 0, 0
    with concurrent.futures.ThreadPoolExecutor(max_workers=CLASSIFY_WORKERS) as ex:
        futs = {ex.submit(classify, client, it): it for it in to_read}
        for fut in concurrent.futures.as_completed(futs):
            it = futs[fut]
            try:
                v = fut.result()
            except Exception as e:
                errors += 1
                print(f"  ERROR classify {it['state']}: {e}")
                continue
            if not v.get("keep"):
                dropped += 1
                continue
            kept.append((it, v))

    rows, appts = [], []
    for it, v in kept:
        row = build_dev_row(it, v, ingested_at)
        rows.append(row)
        appts.extend(build_appt_rows(it, v, row, ingested_at))

    written = appt_written = 0
    if not args.dry_run:
        for row in rows:
            try:
                dev_table.create({dev_map[k]: val for k, val in row.items() if k in dev_map}, typecast=True)
                written += 1
            except Exception as e:
                errors += 1
                print(f"  ERROR airtable dev: {e}")
        have = {(r["fields"].get(appt_map["appt_key"]) or "")
                for r in appt_table.all(fields=[appt_map["appt_key"]])}
        groups = {}
        for a in appts:
            groups.setdefault(a["appt_key"], []).append(a)
        for key, recs in groups.items():
            if key in have:
                continue
            a = consolidate_people(recs)
            try:
                appt_table.create({appt_map[k]: val for k, val in a.items() if k in appt_map}, typecast=True)
                appt_written += 1
            except Exception as e:
                errors += 1
                print(f"  ERROR airtable appt: {e}")

    if args.out:
        json.dump({"generated": ingested_at, "governors": govs, "rows": rows, "appointments": appts},
                  open(args.out, "w"), indent=1)
        print(f"Wrote {args.out}")

    print("\n" + "=" * 60)
    print(f"Read: {len(to_read)}  Kept: {len(kept)}  Dropped: {dropped}  Errors: {errors}")
    print(f"People named: {len(appts)}")
    if not args.dry_run:
        print(f"Written: {written} developments, {appt_written} new people")
    for r in sorted(rows, key=lambda r: (r["state"], -r["ra_signal"])):
        print(f"  {r['state']} [{r['ra_signal']}] {r['category']:<20} {r['short_title'][:70]}")
    # Same failure mode that hid the November credit outage: errors with nothing
    # written must not look like a quiet day.
    if errors and not kept:
        sys.exit(f"{errors} errors and nothing kept — failing loudly.")


if __name__ == "__main__":
    main()
