import { fetchTable, lines } from "../../lib/airtable";

export const dynamic = "force-dynamic";

/**
 * Governor-transition developments (one row per article, written daily by
 * tracker/transitions/pipeline.py) plus the governors-elect being tracked.
 *
 * Both tables may not exist yet (before the first pipeline run creates them),
 * so a missing table returns empty lists, not an error.
 */
export async function GET() {
  const [devs, roster] = await Promise.all([
    fetchTable("Transition Developments"),
    fetchTable("Gov Candidates"),
  ]);
  if (devs.error) return Response.json({ error: devs.error }, { status: devs.status });
  if (roster.error) return Response.json({ error: roster.error }, { status: roster.status });

  const governors = (roster.records || [])
    .filter((r) => r.fields.status === "elected" && r.fields.track_transition)
    .map((r) => {
      const f = r.fields;
      return {
        id: r.id,
        name: f.candidate || "",
        state: f.state || "",
        party: f.party || "",
        inauguration_date: f.inauguration_date || "",
        transition_site: f.transition_site || "",
      };
    })
    .sort((a, b) => a.state.localeCompare(b.state));

  const developments = (devs.records || [])
    .map((r) => {
      const f = r.fields;
      return {
        id: r.id,
        governor: f.governor || "",
        state: f.state || "",
        date: f.date || "",
        category: f.category || "other",
        short_title: f.short_title || f.headline || "",
        headline: f.headline || "",
        summary: f.summary || "",
        why_it_matters: f.why_it_matters || "",
        people: lines(f.people),
        competency: f.competency || [],
        ra_signal: Number(f.ra_signal) || 1,
        origin: f.origin || "",
        urls: lines(f.source_urls),
        outlets: (f.source_outlets || "").split(",").map((s) => s.trim()).filter(Boolean),
        ingested_at: f.ingested_at || "",
      };
    })
    .sort((a, b) => b.date.localeCompare(a.date) || b.ra_signal - a.ra_signal);

  return Response.json({ governors, developments });
}
