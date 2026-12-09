"use client";

import { useEffect, useMemo, useState } from "react";
import { useParams } from "next/navigation";
import Link from "next/link";
import Header from "../../header";
import { GROUPS, chipColor } from "../specs-meta";
import { loadJSON } from "../../lib/datacache";
import {
  CAT_LABEL, KIND_LABEL, PartyChip, SignalDot, clusterDevs, fmtDate, groupPeople, roleText,
} from "../../lib/governors";

const OFFICE_SHOWN = 6;
const FEED_SHOWN = 5;
// The four profile cards (basics, digital, procedure, civil service) are hidden
// until the broad re-update of state profiles; flip to true to show them again.
const SHOW_PROFILE_CARDS = false;

function Person({ p }) {
  return (
    <li className="ngperson">
      <div className="ngpline">
        {p.source_url ? (
          <a className="ngpname" href={p.source_url} target="_blank" rel="noreferrer">{p.person}</a>
        ) : (
          <span className="ngpname">{p.person}</span>
        )}
        {KIND_LABEL[p.kind] ? <span className={`tkind k-${p.kind}`}>{KIND_LABEL[p.kind]}</span> : null}
        <span className="ngprole">{roleText(p)}</span>
      </div>
      {p.background ? <div className="ngpbg">{p.background}</div> : null}
    </li>
  );
}

/** One people group. Only the governor's office starts open; the others are a
 * single summary line ("Cabinet & agency heads · 8 ▸ Ann, Bo, Cy…") until
 * clicked, so the section stays small unless the reader asks for more. */
function PeopleGroup({ label, people, defaultOpen }) {
  const [open, setOpen] = useState(defaultOpen);
  const [all, setAll] = useState(false);
  const shown = all ? people : people.slice(0, OFFICE_SHOWN);
  const preview = people.slice(0, 3).map((p) => p.person).join(", ");
  return (
    <div className="nggroup">
      <button className="nggrouphead" onClick={() => setOpen(!open)} aria-expanded={open}>
        <span className="ngcaret">{open ? "\u25be" : "\u25b8"}</span>
        <span className="nglabel">
          {label} <span className="ngcount">· {people.length}</span>
        </span>
        {!open ? (
          <span className="ngpreview">
            {preview}
            {people.length > 3 ? "…" : ""}
          </span>
        ) : null}
      </button>
      {open ? (
        <>
          <ul className="ngpeople">
            {shown.map((p) => (
              <Person key={p.id} p={p} />
            ))}
          </ul>
          {people.length > OFFICE_SHOWN ? (
            <button className="linkbtn ngmore" onClick={() => setAll(!all)}>
              {all ? "Show fewer" : `Show all ${people.length}`}
            </button>
          ) : null}
        </>
      ) : null}
    </div>
  );
}

/** The incoming governor: who they have named and what they have done, with
 * sources. Linked from the tile on /governors (#new-governor). Compact by
 * default: the governor's office and five developments, the rest on click. */
function NewGovernor({ gov, devs, people }) {
  const [allDevs, setAllDevs] = useState(false);
  const feed = useMemo(() => clusterDevs(devs), [devs]);
  const groups = useMemo(() => groupPeople(people).filter(([, ps]) => ps.length), [people]);
  const shownFeed = allDevs ? feed : feed.slice(0, FEED_SHOWN);
  return (
    <section className="feedcard ngsection" id="new-governor">
      <div className="nghead">
        <h3 style={{ margin: 0 }}>New governor</h3>
        <PartyChip party={gov.party} />
        <span className="candname">{gov.name}</span>
        {gov.transition_site ? (
          <a className="nglink" href={gov.transition_site} target="_blank" rel="noreferrer">
            transition site ↗
          </a>
        ) : null}
        <Link href="/governors" className="feedlink">all new governors →</Link>
      </div>
      <div className="nggrid">
        <div>
          <h4 className="ngcolhead">Developments · {feed.length}</h4>
          {feed.length ? (
            <ul className="ngfeed">
              {shownFeed.map((d) => (
                <li className="ngdev" key={d.id}>
                  <div className="ngdevmeta">
                    <SignalDot n={d.ra_signal} />
                    <time>{fmtDate(d.date)}</time>
                    <span>· {CAT_LABEL[d.category] || d.category}</span>
                    {d.origin === "transition-site" ? <span>· transition office</span> : null}
                  </div>
                  <p className="ngdevtitle">{d.short_title}</p>
                  {d.why_it_matters || d.summary ? (
                    <p className="ngdevwhy">{d.why_it_matters || d.summary}</p>
                  ) : null}
                  {d.links.length ? (
                    <div className="ngdevsrc">
                      {d.links.slice(0, 4).map(([o, u]) => (
                        <a key={u} href={u} target="_blank" rel="noreferrer">{o}</a>
                      ))}
                      {d.links.length > 4 ? <span className="muted">+{d.links.length - 4} more</span> : null}
                    </div>
                  ) : null}
                </li>
              ))}
            </ul>
          ) : (
            <p className="muted feedempty">No developments yet.</p>
          )}
          {feed.length > FEED_SHOWN ? (
            <button className="linkbtn ngmore" onClick={() => setAllDevs(!allDevs)}>
              {allDevs ? "Show fewer" : `Show all ${feed.length}`}
            </button>
          ) : null}
        </div>
        <div>
          <h4 className="ngcolhead">Team so far · {people.length}</h4>
          {groups.length ? (
            groups.map(([label, ps], i) => (
              <PeopleGroup key={label} label={label} people={ps}
                           defaultOpen={label.startsWith("Governor") || (i === 0 && groups.length === 1)} />
            ))
          ) : (
            <p className="muted feedempty">No one named yet.</p>
          )}
        </div>
      </div>
    </section>
  );
}

function Value({ field, spec }) {
  const v = spec[field.key];
  if (v === undefined || v === null || v === "") return <span className="dash">—</span>;
  if (field.plain) return <span className="plainval">{v}</span>;
  if (Array.isArray(v)) {
    return (
      <span className="chiprow">
        {v.map((x) => (
          <span key={x} className="spec-chip" style={{ "--c": chipColor(x) }}>
            {x}
          </span>
        ))}
      </span>
    );
  }
  return (
    <span className="spec-chip" style={{ "--c": chipColor(v) }}>
      {v}
    </span>
  );
}

function hostname(u) {
  try {
    return new URL(u).hostname.replace(/^www\./, "");
  } catch {
    return "source";
  }
}

export default function StateProfile() {
  const { postal } = useParams();
  const code = String(postal || "").toUpperCase();
  const [states, setStates] = useState(null);
  const [events, setEvents] = useState(null);
  const [candidates, setCandidates] = useState([]);
  const [transitions, setTransitions] = useState(null);
  const [tPeople, setTPeople] = useState([]);
  const [error, setError] = useState(null);

  useEffect(() => {
    loadJSON("/api/state-specs")
      .then((d) => (d.error ? setError(d.error) : setStates(d.states)))
      .catch((e) => setError(String(e)));
    loadJSON("/api/events")
      .then((d) => setEvents(d.events || []))
      .catch(() => setEvents([]));
    loadJSON("/api/candidates")
      .then((d) => setCandidates(d.candidates || []))
      .catch(() => setCandidates([]));
    loadJSON("/api/transitions")
      .then((d) => setTransitions(d.error ? { governors: [], developments: [] } : d))
      .catch(() => setTransitions({ governors: [], developments: [] }));
    loadJSON("/api/transition-people")
      .then((d) => setTPeople(d.people || []))
      .catch(() => setTPeople([]));
  }, []);

  const newGov = useMemo(
    () => (transitions?.governors || []).find((g) => g.state === code),
    [transitions, code]
  );
  const newGovDevs = useMemo(
    () => (transitions?.developments || []).filter((d) => d.state === code),
    [transitions, code]
  );
  const newGovPeople = useMemo(() => tPeople.filter((p) => p.state === code), [tPeople, code]);

  // The section renders after its data arrives, so the browser's own jump to
  // #new-governor (from a /governors tile) has nothing to land on. Do it here.
  useEffect(() => {
    if (newGov && typeof window !== "undefined" && window.location.hash === "#new-governor") {
      document.getElementById("new-governor")?.scrollIntoView({ block: "start" });
    }
  }, [newGov, states]);

  const spec = useMemo(
    () => (states || []).find((s) => s.postal === code),
    [states, code]
  );

  const raceCands = useMemo(() => {
    const order = {
      incumbent: 0, "primary-winner": 1, "runoff-pending": 2,
      "presumptive-nominee": 3, "major-contender": 4,
    };
    return (candidates || [])
      .filter((c) => c.state === code && c.status !== "withdrawn" && c.status !== "defeated")
      .sort(
        (a, b) =>
          (order[a.status] ?? 9) - (order[b.status] ?? 9) ||
          a.party.localeCompare(b.party) ||
          a.name.localeCompare(b.name)
      );
  }, [candidates, code]);

  const stateEvents = useMemo(
    () =>
      (events || [])
        .filter((e) => e.state === code)
        .sort((a, b) => (b.date || "").localeCompare(a.date || ""))
        .slice(0, 5),
    [events, code]
  );

  return (
    <main className="wrap">
      {/* No tab for State Profiles any more; the crumb below and the profile
          heading carry this page's identity. */}
      <Header />

      <div className="crumbs">
        <Link href="/states">← All states</Link>
      </div>

      {error ? <p className="error">Error: {error}</p> : null}
      {states && !spec ? <p className="empty">No profile for “{code}”.</p> : null}

      {spec ? (
        <>
          <div className="profilehead">
            <h2>{spec.state}</h2>
            <span className="statechip">{spec.postal}</span>
          </div>

          {newGov ? (
            <NewGovernor gov={newGov} devs={newGovDevs} people={newGovPeople} />
          ) : null}

          {/* Live news feed for this state, joined on postal */}
          <section className="feedcard">
            <div className="feedhead">
              <h3>Recent activity</h3>
              <Link href="/states" className="feedlink">
                full feed →
              </Link>
            </div>
            {events === null ? (
              <p className="muted">Loading feed…</p>
            ) : stateEvents.length ? (
              <ul className="feedlist">
                {stateEvents.map((e) => (
                  <li key={e.id}>
                    <time>{e.date}</time>
                    <span className="feedname">{e.name.replace(/^[A-Z]{2} — /, "")}</span>
                    {(e.competency || []).map((c) => (
                      <span key={c} className="minichip">
                        {c}
                      </span>
                    ))}
                  </li>
                ))}
              </ul>
            ) : (
              <p className="muted">No recent tracked events for this state.</p>
            )}
          </section>

          {/* 2026 governor's race, joined on postal. Superseded by the New
              governor section where there is one; the old candidate view
              (/candidates) is no longer linked. */}
          {raceCands.length && !newGov ? (
            <section className="feedcard">
              <div className="feedhead">
                <h3>2026 governor&rsquo;s race</h3>
              </div>
              <div className="racehead" style={{ border: "none", margin: 0, paddingBottom: 4 }}>
                {raceCands[0].race_rating ? (
                  <span className="ratingchip lean">{raceCands[0].race_rating}</span>
                ) : null}
                {raceCands[0].race_type === "open" ? (
                  <span className="openchip">open seat</span>
                ) : null}
                {raceCands[0].primary_date ? (
                  <span className="primaryinfo">
                    primary {raceCands[0].primary_date}
                    {raceCands[0].primary_held ? " ✓" : ""}
                  </span>
                ) : null}
              </div>
              <div className="candlist">
                {raceCands.map((c) => (
                  <div className="candrow" key={c.id}>
                    <div className="candtop">
                      <span className="partychip" style={{ "--pc": c.party === "R" ? "#b3453c" : c.party === "D" ? "#3c6cb3" : "#8a7a4a" }}>
                        {c.party}
                      </span>
                      <span className="candname">{c.name}</span>
                      {c.role ? <span className="candrole">{c.role}</span> : null}
                      <span className={`candstatus s-${c.status}`}>
                        {c.status.replace(/-/g, " ")}
                      </span>
                      {(c.competency_signals || []).map((s) => (
                        <span key={s} className="minichip">{s}</span>
                      ))}
                    </div>
                  </div>
                ))}
              </div>
            </section>
          ) : null}

          {/* Four spec sections */}
          {SHOW_PROFILE_CARDS ? (
          <div className="specgrid">
            {GROUPS.map((g) => {
              const src = spec[g.source];
              const asof = spec[g.asof];
              const visible = g.fields.filter(
                (f) => spec[f.key] !== undefined && spec[f.key] !== "" && spec[f.key] !== null
              );
              const notes = g.notes.filter((n) => spec[n.key]);
              return (
                <section key={g.key} className="speccard">
                  <div className="speccardhead" style={{ "--c": g.color }}>
                    <h3>{g.title}</h3>
                    <span className="prov">
                      {src ? (
                        <a href={src} target="_blank" rel="noreferrer">
                          {hostname(src)}
                        </a>
                      ) : null}
                      {asof ? <span className="asof">as of {asof}</span> : null}
                    </span>
                  </div>
                  <dl className="specdl">
                    {visible.map((f) => (
                      <div className="specrow" key={f.key}>
                        <dt>{f.label}</dt>
                        <dd>
                          <Value field={f} spec={spec} />
                        </dd>
                      </div>
                    ))}
                  </dl>
                  {notes.length ? (
                    <div className="specnotes">
                      {notes.map((n) => (
                        <p key={n.key}>
                          <span className="notelabel">{n.label}:</span> {spec[n.key]}
                        </p>
                      ))}
                    </div>
                  ) : null}
                  {!visible.length && !notes.length ? (
                    <p className="muted">No data loaded yet.</p>
                  ) : null}
                </section>
              );
            })}
          </div>
          ) : null}
        </>
      ) : !states && !error ? (
        <p className="muted">Loading…</p>
      ) : null}
    </main>
  );
}
