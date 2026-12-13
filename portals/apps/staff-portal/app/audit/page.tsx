import { requireSession } from "@crs/auth/server";
import { Card } from "@crs/ui";
import { AUDIT_ID, loadEvidence } from "./load";
import styles from "./audit.module.css";

export const dynamic = "force-dynamic";

const label = (value: string) => value.replaceAll("_", " ").toLowerCase();

export default async function DecisionTrace({ searchParams }: { searchParams: Promise<{ id?: string }> }) {
  const { id: requestedId } = await searchParams;
  const id = (requestedId ?? "").trim();
  const valid = AUDIT_ID.test(id);
  if (!valid) await requireSession("staff", ["auditor"]);
  const trace = valid ? await loadEvidence(id) : null;
  const automated = trace?.automated;
  const decision = trace?.decision;
  const review = trace?.review;
  const exportAvailable = trace && (decision || trace.events.length > 0);

  return (
    <div className="stack">
      <form className="row" method="get">
        <div className={`field ${styles.search}`}>
          <label htmlFor="id">Application ID</label>
          <input id="id" name="id" defaultValue={id} required />
        </div>
        <button className="btn btn-primary" type="submit" style={{ alignSelf: "flex-end" }}>Trace</button>
        {exportAvailable ? (
          <a className="btn" href={`/audit/evidence?id=${encodeURIComponent(id)}`} download>Export evidence pack</a>
        ) : null}
      </form>
      {requestedId && !valid ? <p role="alert">Enter a valid application ID.</p> : null}
      {trace ? (
        <div className={styles.summary}>
          <Card title="Automated decision, as recorded">
            {automated ? (
              <dl className={styles.facts}>
                <dt>Score / band</dt>
                <dd>{automated.score?.toFixed(2) ?? "—"} · {label(automated.band ?? automated.status)}</dd>
                <dt>Model</dt>
                <dd>{automated.model ?? "—"}{automated.model_version ? ` v${automated.model_version}` : ""}</dd>
                <dt>Feature set</dt><dd>{automated.feature_set_sha256 ? <code>{automated.feature_set_sha256}</code> : "—"}</dd>
                <dt>Policy bands</dt>
                <dd>{automated.bands ? `Approve below ${automated.bands.approve_below} · reject above ${automated.bands.reject_above}` : "—"}</dd>
                <dt>Reasons</dt><dd>{(automated.reason_codes?.length ? automated.reason_codes : automated.reasons)?.join(", ") || "—"}</dd>
              </dl>
            ) : <p className="muted">No automated decision recorded.</p>}
          </Card>
          <Card title="Final outcome">
            {decision ? (
              <dl className={styles.facts}>
                <dt>Status</dt><dd><strong>{label(decision.status)}</strong></dd>
                <dt>Recorded</dt><dd>{decision.decided_at ? new Date(decision.decided_at).toLocaleString("en-GB") : "Pending"}</dd>
                {review && !review.superseded ? <><dt>Reviewer</dt><dd>{review.reviewer}</dd>
                  <dt>Decision event ID</dt><dd><code>{review.event_id}</code></dd>
                  {review.reason_code ? <><dt>Reason code</dt><dd>{review.reason_code}</dd></> : null}
                  {review.reason ? <><dt>Reason</dt><dd>{review.reason}</dd></> : null}
                </> : null}
              </dl>
            ) : <p className="muted">No application status found.</p>}
          </Card>
          <Card title="Integrity">
            <p className={styles.integrity}>The audit-verify job checks the hash chain daily. This page does not show its result.</p>
            <p className="muted">Latest event in this trace: {trace.integrity.lastTraceEventId ?? "—"}</p>
          </Card>
        </div>
      ) : null}
      {trace ? (
        <Card title={`Timeline · ${trace.events.length} events`}>
          <div className="table-wrap">
            <table>
              <thead><tr><th>#</th><th>Time</th><th>Actor</th><th>Action</th><th>Outcome</th><th>Details</th></tr></thead>
              <tbody>
                {trace.events.map((e) => (
                  <tr key={e.id} style={e.outcome === "denied" ? { background: "var(--red-tint)" } : undefined}>
                    <td>{e.id}</td>
                    <td>{new Date(e.occurred_at).toLocaleString("en-GB")}</td>
                    <td>{e.actor_sub} · {e.actor_roles.join(", ")}</td>
                    <td>{e.action}</td>
                    <td>{e.outcome}</td>
                    <td><code>{JSON.stringify(e.details)}</code></td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          <p className="muted" style={{ margin: 0, fontSize: 12 }}>Your search is itself recorded. Details never contain personal data.</p>
        </Card>
      ) : null}
    </div>
  );
}
