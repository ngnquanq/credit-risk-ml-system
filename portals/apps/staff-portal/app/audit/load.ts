import { paths, type AuditEventView, type DecisionView, type ExplanationView } from "@crs/api";
import { ApiError, api, requireSession } from "@crs/auth/server";

export const AUDIT_ID = /^[A-Za-z0-9_.:-]{1,64}$/;

async function missingAsNull<T>(request: Promise<T>): Promise<T | null> {
  try {
    return await request;
  } catch (error) {
    if (error instanceof ApiError && error.status === 404) return null;
    throw error;
  }
}

export async function loadEvidence(id: string) {
  const session = await requireSession("staff", ["auditor"]);
  const trace = await api<{ events: AuditEventView[] }>("staff", session, paths.audit(`application:${id}`));
  const [automated, decision] = await Promise.all([
    missingAsNull(api<ExplanationView>("staff", session, paths.explanation(id))),
    missingAsNull(api<DecisionView>("staff", session, paths.decision(id))),
  ]);
  const decidedAt = decision?.decided_at;
  const review = decidedAt && automated?.decided_at !== decidedAt
    ? [...trace.events].reverse().find(event =>
        event.action === "review_decision" &&
        event.outcome === "allowed" &&
        event.details.to_status === decision.status &&
        Date.parse(event.occurred_at) <= Date.parse(decidedAt)
      )
    : undefined;
  return {
    applicationId: id,
    automated,
    decision,
    review: review ?? null,
    integrity: { verification: "unavailable", lastTraceEventId: trace.events.at(-1)?.id ?? null },
    events: trace.events,
  };
}
