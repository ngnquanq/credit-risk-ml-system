import { AUDIT_ID, loadEvidence } from "../load";

export const dynamic = "force-dynamic";

export async function GET(request: Request) {
  const id = (new URL(request.url).searchParams.get("id") ?? "").trim();
  if (!AUDIT_ID.test(id)) return Response.json({ detail: "Invalid application ID" }, { status: 400 });
  const evidence = await loadEvidence(id);
  if (!evidence.decision && !evidence.events.length) {
    return Response.json({ detail: "Application evidence not found" }, { status: 404 });
  }
  return Response.json(evidence, {
    headers: {
      "Cache-Control": "private, no-store",
      "Content-Disposition": 'attachment; filename="application-evidence.json"',
    },
  });
}
