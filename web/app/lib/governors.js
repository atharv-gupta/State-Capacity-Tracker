/**
 * Shared by the New Governors overview (/governors) and the "New governor"
 * section of each state page. Data comes from /api/transitions (developments,
 * one row per ARTICLE, plus the tracked governors-elect) and
 * /api/transition-people (one row per person named).
 */

export const STATE_NAMES = {
  AL: "Alabama", AK: "Alaska", AZ: "Arizona", AR: "Arkansas", CA: "California",
  CO: "Colorado", CT: "Connecticut", DE: "Delaware", FL: "Florida", GA: "Georgia",
  HI: "Hawaii", ID: "Idaho", IL: "Illinois", IN: "Indiana", IA: "Iowa",
  KS: "Kansas", KY: "Kentucky", LA: "Louisiana", ME: "Maine", MD: "Maryland",
  MA: "Massachusetts", MI: "Michigan", MN: "Minnesota", MS: "Mississippi",
  MO: "Missouri", MT: "Montana", NE: "Nebraska", NV: "Nevada",
  NH: "New Hampshire", NJ: "New Jersey", NM: "New Mexico", NY: "New York",
  NC: "North Carolina", ND: "North Dakota", OH: "Ohio", OK: "Oklahoma",
  OR: "Oregon", PA: "Pennsylvania", RI: "Rhode Island", SC: "South Carolina",
  SD: "South Dakota", TN: "Tennessee", TX: "Texas", UT: "Utah", VT: "Vermont",
  VA: "Virginia", WA: "Washington", WV: "West Virginia", WI: "Wisconsin",
  WY: "Wyoming",
};

export const PARTY_COLORS = { R: "#b3453c", D: "#3c6cb3", I: "#8a7a4a", L: "#a68f3c" };

export const CAT_LABEL = {
  appointment: "Appointment",
  "transition-team": "Transition team",
  "priority-agenda": "Priorities",
  "budget-fiscal": "Budget",
  "governing-statement": "Statement",
  "outgoing-handoff": "Handoff",
  inauguration: "Inauguration",
  other: "Other",
};

export const KIND_LABEL = {
  nominated: "nominated",
  retained: "kept on",
  "transition-role": "transition",
  "reported-pick": "reported",
  departing: "leaving",
};

export const SIGNAL_TITLE = {
  3: "State capacity: operations, CIO/digital, HR, red tape, performance",
  2: "Cabinet picks and priorities",
  1: "Context",
};

export function cutoffFor(days) {
  if (days == null) return null;
  const d = new Date();
  d.setDate(d.getDate() - days);
  return d.toISOString().slice(0, 10);
}

export function daysUntil(iso) {
  if (!iso) return null;
  const today = new Date(new Date().toISOString().slice(0, 10));
  return Math.round((new Date(iso.slice(0, 10)) - today) / 86400000);
}

export function fmtDate(iso) {
  if (!iso) return "";
  return new Date(iso.slice(0, 10) + "T12:00:00").toLocaleDateString("en-US", {
    month: "short",
    day: "numeric",
  });
}

/** "Takes office Jan 12 · 35 days" / "Takes office today" / "In office since Dec 7". */
export function countdown(iso) {
  const n = daysUntil(iso);
  if (n == null) return null;
  if (n > 0) return { text: `Takes office ${fmtDate(iso)} · ${n} day${n === 1 ? "" : "s"}`, live: false };
  if (n === 0) return { text: "Takes office today", live: true };
  return { text: `In office since ${fmtDate(iso)}`, live: true };
}

export function PartyChip({ party }) {
  if (!party) return null;
  return (
    <span className="partychip" style={{ "--pc": PARTY_COLORS[party] || "#777" }}>
      {party}
    </span>
  );
}

export function SignalDot({ n }) {
  return <span className={`tsig s${n}`} title={SIGNAL_TITLE[n]} />;
}

// --- clustering ------------------------------------------------------------
// One announcement arrives as a dozen articles. The daily email collapses
// them with an LLM; this is the cheap deterministic version for the site:
// same story if the titles share most content words or the rows name two or
// more of the same people.

const STOP = new Set(
  "with from that this have will their they into after names named governor elect governor-elect state first".split(" ")
);

function tokens(d) {
  return new Set(
    `${d.short_title} ${d.headline}`
      .toLowerCase()
      .replace(/[^a-z0-9 ]/g, " ")
      .split(/\s+/)
      .filter((w) => w.length > 3 && !STOP.has(w))
  );
}

function personNames(d) {
  return new Set((d.people || []).map((p) => p.split(" — ")[0].trim().toLowerCase()).filter(Boolean));
}

function overlap(a, b) {
  let n = 0;
  for (const x of a) if (b.has(x)) n++;
  return n;
}

export function clusterDevs(devs) {
  const out = [];
  const byState = new Map();
  for (const d of devs) {
    if (!byState.has(d.state)) byState.set(d.state, []);
    byState.get(d.state).push({ ...d, _t: tokens(d), _p: personNames(d) });
  }
  for (const rows of byState.values()) {
    const clusters = [];
    for (const d of rows) {
      const hit = clusters.find((c) => {
        const jac = overlap(d._t, c._t) / Math.max(1, Math.min(d._t.size, c._t.size));
        return jac >= 0.5 || overlap(d._p, c._p) >= 2;
      });
      if (!hit) {
        clusters.push({ ...d, members: [d] });
        continue;
      }
      hit.members.push(d);
      for (const x of d._t) hit._t.add(x);
      for (const x of d._p) hit._p.add(x);
      // The cluster shows its most in-lane, then most recent, member.
      if (d.ra_signal > hit.ra_signal || (d.ra_signal === hit.ra_signal && d.date > hit.date)) {
        Object.assign(hit, {
          short_title: d.short_title, headline: d.headline, summary: d.summary,
          why_it_matters: d.why_it_matters, category: d.category, ra_signal: d.ra_signal,
        });
      }
      if (d.date > hit.date) hit.date = d.date;
    }
    for (const c of clusters) {
      const links = [];
      const seen = new Set();
      // Transition-office links first: they are the primary source.
      const ordered = [...c.members].sort(
        (a, b) => (b.origin === "transition-site") - (a.origin === "transition-site")
      );
      for (const m of ordered) {
        const outlet = m.outlets[0] || "source";
        if (m.urls[0] && !seen.has(outlet)) {
          seen.add(outlet);
          links.push([outlet, m.urls[0]]);
        }
      }
      out.push({ ...c, links });
    }
  }
  return out.sort((a, b) => b.date.localeCompare(a.date) || b.ra_signal - a.ra_signal);
}

/** Most important first: in-lane, then recency. */
export function byImportance(a, b) {
  return b.ra_signal - a.ra_signal || b.date.localeCompare(a.date);
}

// --- people grouping -------------------------------------------------------

const GOV_OFFICE = /chief of staff|governor'?s office|office of the governor|general counsel|legal counsel|press secretary|communications director|policy director|legislative affairs|senior advis|adviser to the governor|advisor to the governor|deputy chief|chief of health transformation|chief operating|\bcoo\b|scheduler|cabinet secretary/i;
const TRANSITION = /transition|inaugural|task force|advisory committee|listening tour/i;

/** Governor's office / Cabinet & agency heads / Transition team. */
export function groupPeople(people) {
  const groups = { office: [], cabinet: [], transition: [] };
  for (const p of people) {
    const text = `${p.role} ${p.agency}`;
    if (p.kind === "transition-role" || TRANSITION.test(text)) groups.transition.push(p);
    else if (GOV_OFFICE.test(text)) groups.office.push(p);
    else groups.cabinet.push(p);
  }
  const newest = (a, b) => (b.announced || "").localeCompare(a.announced || "");
  for (const k of Object.keys(groups)) groups[k].sort(newest);
  return [
    ["Governor’s office", groups.office],
    ["Cabinet & agency heads", groups.cabinet],
    ["Transition team", groups.transition],
  ];
}

export function roleText(p) {
  const role = p.role || "";
  if (p.agency && !role.toLowerCase().includes(p.agency.toLowerCase()) && !/governor/i.test(p.agency)) {
    return role ? `${role}, ${p.agency}` : p.agency;
  }
  return role;
}
