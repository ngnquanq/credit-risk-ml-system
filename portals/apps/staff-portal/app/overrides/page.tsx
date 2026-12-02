import { randomUUID } from "node:crypto";
import { paths, type DecisionView, type components } from "@crs/api";
import { ApiError, api, assertMutation, requireSession } from "@crs/auth/server";
import { Card, CsrfField, StatusBadge, shortRef } from "@crs/ui";
import { redirect } from "next/navigation";

type OverridePolicy = components["schemas"]["OverridePolicy"];

async function submitOverride(form: FormData) {
  "use server";
  const session = await requireSession("staff", ["senior_underwriter"]);
  await assertMutation("staff", session, form);
  const id = String(form.get("id"));
  const url = `/overrides?id=${encodeURIComponent(id)}`;
  try {
    await api("staff", session, `${paths.application(id)}/override`, {
      method: "POST",
      body: JSON.stringify({
        direction: form.get("direction"), reason_code: form.get("reason_code"),
        note: form.get("note") || null, event_id: form.get("event_id"),
      }),
    });
  } catch (error) {
    if (error instanceof ApiError) redirect(`${url}&result=refused`);
    throw error;
  }
  redirect(`${url}&result=recorded`);
}

export default async function OverrideCase({
  searchParams,
}: {
  searchParams: Promise<{ id?: string; result?: string }>;
}) {
  const session = await requireSession("staff", ["senior_underwriter"]);
  const { id, result } = await searchParams;
  const decision = id ? await api<DecisionView>("staff", session, paths.decision(id)).catch((error) => {
    if (error instanceof ApiError && [403, 404].includes(error.status)) return null;
    throw error;
  }) : null;
  const direction = decision?.status === "approved" ? "high_side" : decision?.status === "rejected" ? "low_side" : null;
  const policy = direction && result !== "recorded"
    ? await api<OverridePolicy>("staff", session, "/api/v1/overrides/policy")
    : null;

  return (
    <div className="stack">
      <Card title="Override decision">
        <form action="/overrides" method="get" className="stack">
          <div className="field">
            <label htmlFor="reference">Application ID</label>
            <input id="reference" name="id" defaultValue={id} required />
          </div>
          <button className="btn" type="submit">Find application</button>
        </form>
      </Card>
      {id && !decision && <p role="status">Application not available.</p>}
      {decision && (
        <Card title={`Application ${shortRef(decision.application_id)}`}>
          <StatusBadge status={decision.status} />
          {result === "recorded" && <p role="status">Override recorded.</p>}
          {result === "refused" && <p role="alert">Override refused. Check the original decision and policy limits.</p>}
          {policy?.four_eyes && <p role="status">Independent approval is required. This action is unavailable.</p>}
          {policy && !policy.four_eyes && (
            <form action={submitOverride} className="stack">
              <CsrfField token={session.csrfToken} />
              <input type="hidden" name="id" value={decision.application_id} />
              <input type="hidden" name="direction" value={direction ?? ""} />
              <input type="hidden" name="event_id" value={randomUUID()} />
              <p>{direction === "high_side" ? "Reverse automated approval to rejection." :
                `Reverse automated rejection to approval only if the recorded default probability is at most ${policy.lowside_floor}.`}</p>
              <div className="field">
                <label htmlFor="reason_code">Reason</label>
                <select id="reason_code" name="reason_code" required defaultValue="">
                  <option value="" disabled>Select a reason</option>
                  {policy.reason_codes.filter((reason) => direction && reason.directions.includes(direction)).map(
                    (reason) => <option key={reason.code} value={reason.code}>{reason.text}</option>,
                  )}
                </select>
              </div>
              <div className="field">
                <label htmlFor="note">Internal note (optional)</label>
                <textarea id="note" name="note" maxLength={1000} />
              </div>
              <label><input type="checkbox" required /> I confirm this reversal and its reason.</label>
              <button className="btn btn-primary" type="submit">Record override</button>
            </form>
          )}
        </Card>
      )}
    </div>
  );
}
