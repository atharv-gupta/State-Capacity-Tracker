#!/usr/bin/env python3
"""New Governors: the daily email (layout "C", chosen 2026-12-08).

Reads what tracker/transitions/pipeline.py ingested, and for each state with
news makes ONE Sonnet call that collapses the day's articles (one announcement
routinely arrives as fifteen) and decides, once for the state's day, whether
anything is squarely in Recoding America's lane (pipeline.LANE_RULE). Then:

  State capacity  states with a state-capacity development: up to 2 short bullets
                  with sources, plus one "Team:" line naming the key hires and
                  linking to the full roster on the state's tracker page.
  Everything else one sentence per state, linking to the state page.
  Quiet today     one line.

Short by design: an earlier layout with a people table and five bullets per
state ran several screens on a heavy day. The per-article ra_signal on stored
rows is not used to decide the lane here: a single over-scored article used to
lift a whole state.

It goes to a fixed short list (TRANSITIONS_TO, comma-separated), not the
weekly digest's subscriber table: this is an internal working brief.

Usage:
    python -m tracker.transitions.brief --hours 26 --html-out x.html   # preview, never sends
    python -m tracker.transitions.brief --since <ISO> --send            # what the scheduled job does
"""
import argparse
import concurrent.futures
import difflib
import json
import os
import re
import sys
from datetime import date, datetime, timedelta, timezone
from html import escape

from anthropic import Anthropic
from pyairtable import Api

from tracker.candidates.pipeline import (AIRTABLE_BASE_ID, AIRTABLE_TOKEN,
                                         ANTHROPIC_API_KEY, POSTAL_TO_NAME,
                                         parse_json_response)
from tracker.digest import send_email
from tracker.shared.wim import _COMMON
from tracker.transitions.pipeline import (APPOINTMENTS_TABLE, DEVELOPMENTS_TABLE, LANE_RULE,
                                          consolidate_people, is_named_executive_pick,
                                          load_governors)

MODEL = "claude-sonnet-4-6"
TRACKER_URL = os.environ.get("TRACKER_URL", "https://state-tracker-e2i7.vercel.app/").rstrip("/")

STATE_PROMPT = """You write one state's entry in a SHORT daily email on new
governors for Recoding America's states team (they work on how the state runs
itself: operations/COO and delivery, hiring and civil service, the state's own
technology, red tape and permitting, performance management).

You get today's items for ONE state; many repeat one announcement. You may
also get "already_reported": what earlier daily emails already covered for
this state in the past week. News outlets keep re-running old announcements
inside new articles (a cabinet round-up that re-lists last week's picks).
Anything already_reported covers is NOT news today: never lead with it, never
bullet it, never count it as a hire. Report only what is new: a new name, a
new decision, a new number, a new statement. Return:
- "new_ids": FIRST decide, item by item, which items carry something not
  already_reported (a person named before is not new because a new article
  names them again; a round-up of earlier picks is not new). List those ids.
  Bullets, line and hires may draw ONLY on new_ids. If new_ids is empty,
  lane is false, bullets [], line "", hires "".
- "lane": true ONLY if a development today meets the 3-level of the LANE RULE
  below. Judge the developments yourself; the items' own ra_signal values are
  hints and are sometimes wrong. A chief of staff pick is never lane by itself.
- "bullets": the 1-2 in-lane developments (only when lane is true; else []),
  each at most 20 words, concrete (names, titles, numbers), with the ids of
  the items it draws on.
- "line_ids": the new_ids the line draws on.
- "line": ONE sentence, at most 25 words, reporting the newest concrete
  development: what was announced, decided, named, said or released. Lead
  with the action ("Named...", "Ordered...", "Told legislators..."). Never a
  description of the governor, their biography, or a scheduled event
  restated as background. If the items hold nothing new (only background,
  recaps, logistics, or developments already_reported), return "" and the
  state is listed as quiet.
- "hires": if NEW people were named today (not in already_reported), ONE phrase of at most 20 words naming
  how many and the 2-3 roles that matter most, e.g. "Named 8, including chief
  of staff Safia Khan and general counsel Sam Clark". For one person, just
  name them: "Whitney Michael named chief of staff". Else "".
Report only what the items say. A plan is a plan ("plans to", "will"); never
put something that has not happened in the past tense. No "signals".
""" + LANE_RULE + _COMMON + """
Output ONLY JSON: {"new_ids": [0], "lane": false, "bullets": [{"text": "", "ids": [0]}], "line_ids": [0], "line": "", "hires": ""}"""


# --------------------------------------------------------------------------- #
# Load
# --------------------------------------------------------------------------- #

def load_from_airtable(hours, since=None):
    """Rows ingested after `since` (ISO UTC), else in the last `hours`.

    The scheduled job passes the timestamp taken just before its own ingest
    ran, so the email is exactly what that run wrote: the ingest never writes
    a URL twice, so consecutive emails can neither repeat nor skip an item,
    however late GitHub starts the job."""
    api = Api(AIRTABLE_TOKEN)
    base = api.base(AIRTABLE_BASE_ID)
    if not since:
        since = (datetime.now(timezone.utc) - timedelta(hours=hours)).strftime("%Y-%m-%dT%H:%M:%S.000Z")
    formula = f"IS_AFTER({{ingested_at}}, '{since}')"
    rows = [r["fields"] for r in base.table(DEVELOPMENTS_TABLE).all(formula=formula)]
    appts = [r["fields"] for r in base.table(APPOINTMENTS_TABLE).all(formula=formula)]
    return load_governors(api), rows, appts, load_earlier(base, since)


EARLIER_DAYS = 7      # how far back "already reported" looks
EARLIER_CAP = 30      # per state, newest first: enough to cover a cabinet week


def load_earlier(base, since):
    """What earlier runs ingested for each state in the week before `since`.

    The ingest never stores a URL twice, but outlets re-run old news in new
    articles: on 2026-12-09 a Dec 8 cabinet round-up led Alaska's entry with an
    acting commissioner named on Dec 6. The summary call gets these as
    already_reported and is told not to repeat them. Ingested before `since`
    is the right test, not the event date: it is what earlier emails had."""
    start = (datetime.fromisoformat(since.replace("Z", "+00:00")) - timedelta(days=EARLIER_DAYS)
             ).strftime("%Y-%m-%dT%H:%M:%S.000Z")
    formula = (f"AND(IS_AFTER({{ingested_at}}, '{start}'), "
               f"NOT(IS_AFTER({{ingested_at}}, '{since}')))")
    by_state = {}
    for r in base.table(DEVELOPMENTS_TABLE).all(
            formula=formula, fields=["state", "date", "headline", "summary", "people"]):
        f = r["fields"]
        by_state.setdefault(f.get("state"), []).append(f)
    return {st: sorted(rs, key=lambda f: f.get("date") or "", reverse=True)[:EARLIER_CAP]
            for st, rs in by_state.items()}


# --------------------------------------------------------------------------- #
# Build
# --------------------------------------------------------------------------- #

def summarize_state(client, state, rows, earlier=()):
    items = [{"id": i, "ra_signal": r.get("ra_signal"), "category": r.get("category"),
              "headline": r.get("headline"), "summary": r.get("summary"),
              "people": r.get("people", "")} for i, r in enumerate(rows)]
    # already_reported goes first so it is read before today's items.
    payload = {"state": POSTAL_TO_NAME.get(state, state)}
    if earlier:
        payload["already_reported"] = [
            {"date": e.get("date"), "headline": e.get("headline"),
             "people": e.get("people", "")} for e in earlier]
    payload["items"] = items
    resp = client.messages.create(
        model=MODEL, max_tokens=1500,
        system=[{"type": "text", "text": STATE_PROMPT, "cache_control": {"type": "ephemeral"}}],
        messages=[{"role": "user", "content": json.dumps(payload)}])
    d = parse_json_response(resp.content[0].text)
    # Enforced here, not just asked for: a bullet or line citing only items the
    # model itself judged already reported is dropped. With no earlier items
    # (first run, or a state's first week) everything counts as new.
    new = {i for i in d.get("new_ids") or [] if isinstance(i, int)} if earlier else set(range(len(rows)))
    if earlier and not new:
        return {"lane": False, "bullets": [], "line": "", "hires": ""}
    if earlier and d.get("line_ids") and not new & {i for i in d["line_ids"] if isinstance(i, int)}:
        d["line"] = ""
    bullets = []
    for b in (d.get("bullets") or [])[:2] if d.get("lane") else []:
        ids = [i for i in b.get("ids") or [] if isinstance(i, int) and 0 <= i < len(rows) and i in new]
        if not ids or not (b.get("text") or "").strip():
            continue
        # Transition-office source first: it is the primary record.
        r = sorted([rows[i] for i in ids] or rows, key=lambda r: r.get("origin") != "transition-site")[0]
        bullets.append({"text": b["text"].strip(),
                        "url": (r.get("source_urls") or "").split("\n")[0].strip(),
                        "outlet": (r.get("source_outlets") or "source").strip()})
    return {"lane": bool(d.get("lane")) and bool(bullets), "bullets": bullets,
            "line": (d.get("line") or "").strip(),
            "hires": (d.get("hires") or "").strip()}


def _same_person(a, b):
    """Same state, same first name, surnames one typo apart (Khan/Kahn)."""
    if a.get("state") != b.get("state"):
        return False
    na = (a.get("person") or "").lower().replace("dr. ", "").split()
    nb = (b.get("person") or "").lower().replace("dr. ", "").split()
    if len(na) < 2 or len(nb) < 2 or na[0] != nb[0]:
        return False
    return difflib.SequenceMatcher(None, na[-1], nb[-1]).ratio() >= 0.75


def worth_listing(a):
    """The email's table is for decisions about who runs things. Transition
    committee rank-and-file (New Mexico named ~20 education-committee members in
    one post) and roles the source never stated would bury those; they stay in
    Airtable and on the web tab."""
    role = (a.get("role") or "").strip().lower()
    if not role or role in ("unspecified", "unknown", "staff member") or "not specified" in role:
        return False
    if a.get("kind") == "transition-role" and not re.search(r"chair|co-chair|director|lead|executive", role):
        return False
    return True


def dedupe_people(appts):
    appts = [a for a in appts if is_named_executive_pick(a.get("person") or "", a.get("role") or "")
             and worth_listing(a)]
    groups = {}
    for a in appts:
        k = a.get("appt_key") or (a.get("state"), a.get("person"))
        k = next((k2 for k2, v in groups.items() if _same_person(a, v[0])), k)
        groups.setdefault(k, []).append(a)
    by_key = {}
    for k, recs in groups.items():
        # Role by majority across sources: one article that garbles a round of
        # appointments ("Sam Clark, Commissioner") must not outvote five that
        # say general counsel. Background: the longest, which is the most
        # informative and is not a claim about the job.
        by_key[k] = consolidate_people(recs)
    order = {"appointed": 0, "nominated": 1, "retained": 2, "transition-role": 3,
             "reported-pick": 4, "departing": 5}
    return sorted(by_key.values(), key=lambda a: (a.get("state", ""), _role_rank(a),
                                                  order.get(a.get("kind"), 9)))


def _role_rank(a):
    """Chief of staff and operations/admin/tech/budget roles first, then other
    cabinet, then boards and commissions, so a cap never hides a commissioner
    behind school-board members."""
    r = f"{a.get('role') or ''} {a.get('agency') or ''}".lower()
    if re.search(r"chief of staff|chief operating|\bcoo\b|administration|personnel|human resources|"
                 r"management and budget|budget|information officer|\bcio\b|technology|digital|innovation", r):
        return 0
    if re.search(r"\bboard\b|commission member|council member|committee|task force", r):
        return 2
    return 1


def build(govs, rows, appts, earlier=None):
    earlier = earlier or {}
    client = Anthropic(api_key=ANTHROPIC_API_KEY)
    by_state = {}
    for r in rows:
        by_state.setdefault(r["state"], []).append(r)
    people = dedupe_people(appts)
    states = {}
    with concurrent.futures.ThreadPoolExecutor(max_workers=6) as ex:
        futs = {ex.submit(summarize_state, client, st, rs, earlier.get(st, ())): st for st, rs in by_state.items()}
        for f in concurrent.futures.as_completed(futs):
            st = futs[f]
            try:
                states[st] = f.result()
            except Exception as e:
                print(f"  {st} summary failed ({e}); using the top headline")
                top = max(by_state[st], key=lambda r: int(r.get("ra_signal") or 1))
                states[st] = {"lane": False, "bullets": [], "line": top.get("headline", ""), "hires": ""}
            states[st]["n_people"] = sum(1 for p in people if p.get("state") == st)
    # A state whose summary found nothing new is quiet, not a filler line.
    for st in [s for s in states if not states[s]["lane"] and not states[s]["line"]]:
        del states[st]
    vol = lambda st: -len(by_state[st])
    return {"govs": {g["state"]: g for g in govs}, "states": states,
            "lane": sorted((s for s in states if states[s]["lane"]), key=vol),
            "rest": sorted((s for s in states if not states[s]["lane"]), key=vol),
            "quiet": sorted(g["state"] for g in govs if g["state"] not in states),
            "n_articles": len(rows)}


# --------------------------------------------------------------------------- #
# Render
# --------------------------------------------------------------------------- #

INK, MUTED, RULE, ACCENT, PANEL = "#1b1f24", "#5f6b7a", "#e3e6ea", "#1f5fa8", "#f5f7fa"
FONT = "-apple-system,BlinkMacSystemFont,'Segoe UI',Helvetica,Arial,sans-serif"


def state_url(st):
    return f"{TRACKER_URL}/states/{st}#new-governor"


def _name(st):
    return POSTAL_TO_NAME.get(st, st)


def render_html(d, today):
    S = d["states"]
    parts = [f'<div style="max-width:600px;margin:0 auto;padding:24px 16px;font-family:{FONT};'
             f'color:{INK};font-size:15px;line-height:1.5;background:#ffffff;">'
             f'<div style="font-size:12px;letter-spacing:.08em;text-transform:uppercase;color:{MUTED};">'
             f'New governors · daily</div>'
             f'<div style="font-size:21px;font-weight:650;margin:2px 0 4px;">{today.strftime("%A, %B %-d")}</div>'
             f'<div style="color:{MUTED};font-size:13px;margin-bottom:18px;">'
             f'{len(d["lane"])} with state capacity news · {len(d["rest"])} other state{"s" if len(d["rest"]) != 1 else ""} '
             f'with news</div>']

    parts.append('<div style="font-weight:650;font-size:16px;margin-bottom:4px;">State capacity</div>')
    if not d["lane"]:
        parts.append(f'<div style="color:{MUTED};padding:6px 0 4px;">No state capacity news today.</div>')
    for st in d["lane"]:
        x, g = S[st], d["govs"].get(st, {})
        parts.append(f'<div style="border-top:1px solid {RULE};padding:10px 0 4px;">'
                     f'<div style="font-weight:650;">{escape(_name(st))} '
                     f'<span style="font-weight:400;color:{MUTED};">· {escape(g.get("governor", ""))}</span></div>')
        for b in x["bullets"]:
            src = (f' <a href="{escape(b["url"])}" style="color:{MUTED};font-size:12px;">{escape(b["outlet"])}</a>'
                   if b["url"] else "")
            parts.append(f'<div style="margin:5px 0 0;">• {escape(b["text"])}{src}</div>')
        if x["hires"]:
            parts.append(f'<div style="margin:5px 0 0;font-size:14px;"><span style="color:{MUTED};">Team:</span> '
                         f'{escape(x["hires"])} · <a href="{state_url(st)}" style="color:{ACCENT};">'
                         f'all {x["n_people"]} names &rarr;</a></div>' if x["n_people"] else
                         f'<div style="margin:5px 0 0;font-size:14px;"><span style="color:{MUTED};">Team:</span> '
                         f'{escape(x["hires"])}</div>')
        parts.append('</div>')

    if d["rest"]:
        parts.append('<div style="font-weight:650;font-size:16px;margin:18px 0 4px;">Everything else</div>')
        for st in d["rest"]:
            parts.append(f'<div style="padding:6px 0;border-top:1px solid {RULE};font-size:14px;">'
                         f'<b>{escape(_name(st))}</b> — {escape(S[st]["line"])} '
                         f'<a href="{state_url(st)}" style="color:{ACCENT};">more &rarr;</a></div>')

    parts.append(f'<div style="margin-top:22px;font-size:12px;color:{MUTED};">'
                 + (f'Quiet today: {", ".join(_name(s) for s in d["quiet"])}<br>' if d["quiet"] else "")
                 + f'{d["n_articles"]} new developments, found on Google News and transition-office sites, picked '
                 f'and summarised by Claude. Reply to flag a miss or an error. '
                 f'<a href="{TRACKER_URL}/governors" style="color:{MUTED};">All new governors</a></div></div>')
    return "".join(parts)


def render_text(d, today):
    S = d["states"]
    out = [f"New governors · {today.strftime('%A, %B %-d')}", "", "STATE CAPACITY"]
    if not d["lane"]:
        out.append("No state capacity news today.")
    for st in d["lane"]:
        out.append(f"{_name(st)} · {d['govs'].get(st, {}).get('governor', '')}")
        out += [f"  - {b['text']} ({b['url']})" for b in S[st]["bullets"]]
        if S[st]["hires"]:
            out.append(f"  Team: {S[st]['hires']} — {state_url(st)}")
    if d["rest"]:
        out += ["", "EVERYTHING ELSE"]
        out += [f"- {_name(st)}: {S[st]['line']} {state_url(st)}" for st in d["rest"]]
    if d["quiet"]:
        out += ["", "Quiet today: " + ", ".join(_name(s) for s in d["quiet"])]
    return "\n".join(out)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--hours", type=int, default=26,
                    help="ingested in the last N hours (26 leaves slack for a late scheduled run)")
    ap.add_argument("--since", default=None, help="ISO UTC; overrides --hours")
    ap.add_argument("--min-date", default=None,
                    help="drop items whose event date is before YYYY-MM-DD "
                         "(default: yesterday — the email is news, and an article "
                         "ingested today about an older announcement keeps that older date)")
    ap.add_argument("--html-out", default=None, help="write preview; does not send unless --send")
    ap.add_argument("--send", action="store_true")
    ap.add_argument("--to", default=os.environ.get("TRANSITIONS_TO", ""),
                    help="comma-separated recipients (default $TRANSITIONS_TO)")
    ap.add_argument("--subject-prefix", default="")
    args = ap.parse_args()

    today = date.today()
    govs, rows, appts, earlier = load_from_airtable(args.hours, args.since)
    min_date = args.min_date or (today - timedelta(days=1)).isoformat()
    rows = [r for r in rows if (r.get("date") or "") >= min_date]
    appts = [a for a in appts if (a.get("announced") or "") >= min_date]
    print(f"{len(rows)} developments, {len(appts)} people across {len({r['state'] for r in rows})} states")
    d = build(govs, rows, appts, earlier)
    html, text = render_html(d, today), render_text(d, today)
    subject = (f"{args.subject_prefix}New governors, {today.strftime('%b %-d')}: "
               + (f"state capacity news in {', '.join(_name(s) for s in d['lane'])}" if d["lane"]
                  else f"{len(d['rest'])} states with news"))
    if args.html_out:
        open(args.html_out, "w").write(html)
        print(f"Wrote {args.html_out}")
    print(f"Subject: {subject}")
    if not args.send:
        print("(not sent; pass --send)")
        return
    to = [t.strip() for t in args.to.split(",") if t.strip()]
    if not to:
        sys.exit("No recipients: pass --to or set TRANSITIONS_TO.")
    send_email(subject, html, text, [{"email": t, "name": ""} for t in to])
    print(f"Sent to {', '.join(to)}")


if __name__ == "__main__":
    main()
