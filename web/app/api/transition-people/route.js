import { fetchTable } from "../../lib/airtable";

export const dynamic = "force-dynamic";

/** People named by each transition (one row per person per state). */
export async function GET() {
  const t = await fetchTable("Transition Appointments");
  if (t.error) return Response.json({ error: t.error }, { status: t.status });
  const people = (t.records || [])
    .map((r) => {
      const f = r.fields;
      return {
        id: r.id,
        person: f.person || "",
        role: f.role || "",
        agency: f.agency || "",
        kind: f.kind || "appointed",
        background: f.background || "",
        state: f.state || "",
        governor: f.governor || "",
        announced: f.announced || "",
        source_url: f.source_url || "",
      };
    })
    .filter((p) => p.person && isExecutivePick(p));
  // Same filter and ordering as the daily email (tracker/transitions/brief.py):
  // operations/admin/tech/budget roles first, boards last, so the first rows of
  // a card are the ones Recoding America acts on.
  return Response.json({ people: mergeSpellings(people).sort((a, b) => roleRank(a) - roleRank(b) || b.announced.localeCompare(a.announced)) });
}

const NOT_A_PICK = /lieutenant governor|\blt\.? ?gov|speaker|senate (president|leader)|minority leader|majority leader|state (senator|representative)|^governor(-elect)?$|inaugural|honorary/i;

function isExecutivePick(p) {
  if (/[[\]]|unknown|not (named|provided|specified)|unnamed/i.test(p.person)) return false;
  return !NOT_A_PICK.test(p.role);
}

function roleRank(p) {
  const r = `${p.role} ${p.agency}`.toLowerCase();
  if (/chief of staff|chief operating|\bcoo\b|administration|personnel|human resources|management and budget|budget|information officer|\bcio\b|technology|digital|innovation/.test(r)) return 0;
  if (/\bboard\b|commission member|council member|committee|task force/.test(r)) return 2;
  return 1;
}

/** One row per person even when outlets disagree on spelling (Khan/Kahn):
 * same state + same first name + surnames within one edit. The longer record
 * wins. */
function mergeSpellings(people) {
  const parts = (n) => n.toLowerCase().replace(/^dr\.?\s+/, "").normalize("NFKD").replace(/[\u0300-\u036f]/g, "").split(/\s+/);
  const close = (a, b) => {
    if (a === b) return true;
    if (Math.abs(a.length - b.length) > 1) return false;
    let i = 0;
    while (i < a.length && a[i] === b[i]) i++;
    const restA = a.slice(i), restB = b.slice(i);
    return restA.slice(1) === restB.slice(1) || restA.slice(1) === restB || restA === restB.slice(1)
      || (restA.length >= 2 && restA[0] === restB[1] && restA[1] === restB[0] && restA.slice(2) === restB.slice(2));
  };
  const out = [];
  for (const p of people) {
    const [f, ...rest] = parts(p.person);
    const l = rest[rest.length - 1] || "";
    const hit = out.find((q) => {
      if (q.state !== p.state) return false;
      const [qf, ...qr] = parts(q.person);
      return qf === f && close(qr[qr.length - 1] || "", l);
    });
    if (!hit) out.push(p);
    else if ((p.background + p.role).length > (hit.background + hit.role).length) Object.assign(hit, p);
  }
  return out;
}
