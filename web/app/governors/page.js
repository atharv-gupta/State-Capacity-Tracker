"use client";

import { useEffect, useMemo, useState } from "react";
import Link from "next/link";
import Header from "../header";
import { loadJSON } from "../lib/datacache";
import {
  STATE_NAMES, PartyChip, SignalDot, byImportance, clusterDevs, cutoffFor,
} from "../lib/governors";

/**
 * New Governors: one quiet tile per governor-elect, so all of them fit on a
 * screen. A tile carries only the two or three developments that matter most
 * (in-lane first, then newest) and a count of people named; names, sources
 * and the full feed live in the "New governor" section of each state page,
 * which the tile links to.
 */

const WINDOWS = [
  ["7", "7 days", 7],
  ["30", "30 days", 30],
  ["all", "All", null],
];
const HEADLINES = 3;

/** The tile already names the governor, so a title that opens "Governor-elect
 * Sand ..." or "Bottoms ..." spends its few visible characters repeating it. */
function trimTitle(t, gov) {
  const surname = (gov.name || "").split(" ").pop();
  let out = (t || "").replace(/^(gov(ernor)?\.?[- ]elect|incoming governor|governor)\s+/i, "");
  if (surname) out = out.replace(new RegExp(`^${surname}('s)?\\s+`, "i"), "");
  return out ? out[0].toUpperCase() + out.slice(1) : t;
}

function Tile({ g, devs, nPeople, windowLabel }) {
  const top = [...devs].sort(byImportance).slice(0, HEADLINES);
  return (
    <Link href={`/states/${g.state}#new-governor`} className="gtile">
      <div className="gtilehead">
        <span className="gtilestate">{STATE_NAMES[g.state] || g.state}</span>
        <PartyChip party={g.party} />
        <span className="gtilegov">{g.name}</span>
      </div>
      {top.length ? (
        <ul className="gtilelist">
          {top.map((d) => (
            <li key={d.id} title={d.headline || d.short_title}>
              <SignalDot n={d.ra_signal} />
              <span className="gtileline">{trimTitle(d.short_title, g)}</span>
            </li>
          ))}
        </ul>
      ) : (
        <p className="gtilequiet">Nothing in the last {windowLabel}.</p>
      )}
      <div className="gtilefoot">
        <span>
          {devs.length} update{devs.length === 1 ? "" : "s"} · {nPeople} {nPeople === 1 ? "person" : "people"} named
        </span>
        <span className="gtilego">Details →</span>
      </div>
    </Link>
  );
}

export default function Governors() {
  const [data, setData] = useState(null);
  const [people, setPeople] = useState([]);
  const [error, setError] = useState(null);
  const [laneOnly, setLaneOnly] = useState(false);
  const [windowF, setWindowF] = useState("7");

  useEffect(() => {
    loadJSON("/api/transitions")
      .then((d) => (d.error ? setError(d.error) : setData(d)))
      .catch((e) => setError(String(e)));
    loadJSON("/api/transition-people")
      .then((d) => setPeople(d.people || []))
      .catch(() => setPeople([]));
  }, []);

  const govs = data?.governors || [];
  const win = WINDOWS.find(([v]) => v === windowF);
  const cutoff = useMemo(() => cutoffFor(win?.[2]), [win]);

  const devsByState = useMemo(() => {
    const rows = (data?.developments || []).filter(
      (d) => (!cutoff || d.date >= cutoff) && (!laneOnly || d.ra_signal === 3)
    );
    const m = new Map();
    for (const d of clusterDevs(rows)) {
      if (!m.has(d.state)) m.set(d.state, []);
      m.get(d.state).push(d);
    }
    return m;
  }, [data, cutoff, laneOnly]);

  const peopleCount = useMemo(() => {
    const m = new Map();
    for (const p of people) m.set(p.state, (m.get(p.state) || 0) + 1);
    return m;
  }, [people]);

  return (
    <main className="wrap">
      <Header active="governors" />

      <div className="glead">
        <h2 className="pagetitle">New Governors</h2>
        <p className="gsub">
          {data
            ? `${govs.length} new governors · ${people.length} people named`
            : "Loading…"}
        </p>
      </div>

      <div className="gbar">
        <div className="pillarbtns">
          {WINDOWS.map(([v, label]) => (
            <button key={v} className={`pill ${windowF === v ? "on" : ""}`} onClick={() => setWindowF(v)}>
              {label}
            </button>
          ))}
        </div>
        <label className="checkrow">
          <input type="checkbox" checked={laneOnly} onChange={(e) => setLaneOnly(e.target.checked)} />
          State capacity only
        </label>
        <span className="glegend">
          <SignalDot n={3} /> state capacity <SignalDot n={2} /> cabinet &amp; priorities <SignalDot n={1} /> context
        </span>
      </div>

      {error ? <p className="error">Error: {error}</p> : null}
      {data && !govs.length ? (
        <p className="empty">No governors-elect are being tracked yet.</p>
      ) : null}

      <div className="ggrid">
        {[...govs]
          .sort((a, b) => (STATE_NAMES[a.state] || "").localeCompare(STATE_NAMES[b.state] || ""))
          .map((g) => (
            <Tile
              key={g.state}
              g={g}
              devs={devsByState.get(g.state) || []}
              nPeople={peopleCount.get(g.state) || 0}
              windowLabel={windowF === "all" ? "while tracked" : `${win[2]} days`}
            />
          ))}
      </div>
    </main>
  );
}
