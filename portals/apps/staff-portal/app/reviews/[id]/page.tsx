import { paths, type ApplicationView, type ExplanationView, type ReviewItem } from "@crs/api";
import { ApiError, api, assertMutation, requireSession } from "@crs/auth/server";
import { Card, ContributionBars, CsrfField, formatVnd, shortRef } from "@crs/ui";
import Link from "next/link";
import styles from "../../workspace.module.css";
import { notFound, redirect } from "next/navigation";
import { CustomerIdentity } from "../../CustomerIdentity";

export const dynamic = "force-dynamic";

async function decide(form: FormData) {
  "use server";
  const session = await requireSession("staff", ["underwriter"]);
  await assertMutation("staff", session, form);
  const id = String(form.get("id"));
  try {
    await api("staff", session, paths.reviewDecision(id), {
      method: "POST",
      body: JSON.stringify({
        outcome: String(form.get("outcome")),
        reason_code: String(form.get("reason_code")),
        reason: String(form.get("reason")),
      }),
    });
  } catch (error) {
    if (error instanceof ApiError && error.status === 403) redirect("/forbidden"); // e.g. separation of duties
    throw error;
  }
  redirect("/reviews");
}

async function changeClaim(form: FormData) {
  "use server";
  const session = await requireSession("staff", ["underwriter"]);
  await assertMutation("staff", session, form);
  const id = String(form.get("id"));
  const operation = String(form.get("operation"));
  await api("staff", session, paths.reviewClaim(id), {
    method: operation === "release" ? "DELETE" : "POST",
  });
  redirect(`/reviews/${encodeURIComponent(id)}`);
}

/** Three steps (ADR-0013): evidence first, then the model's explanation, then the decision. */
export default async function ReviewCase({ params }: { params: Promise<{ id: string }> }) {
  const { id } = await params;
  const session = await requireSession("staff", ["underwriter"]);
  let application: ApplicationView;
  try {
    application = await api<ApplicationView>("staff", session, paths.application(id));
  } catch (error) {
    if (error instanceof ApiError && error.status === 404) notFound();
    if (error instanceof ApiError && error.status === 403) redirect("/forbidden");
    throw error;
  }
  const [explanation, queue] = await Promise.all([
    api<ExplanationView>("staff", session, paths.explanation(id)).catch(error => {
      if (error instanceof ApiError && error.status === 404) return null;
      throw error;
    }),
    api<ReviewItem[]>("staff", session, paths.reviews),
  ]);
  const current = queue.find(item => item.application_id === application.id);
  const leaseUiEnabled = process.env.REVIEW_LEASES_ENABLED === "true";
  const leaseRequired = leaseUiEnabled && current?.review_lease_required === true;
  const ownLease = current?.lease_held_by_you === true;
  const leaseHeldByOther = current?.lease_active === true && !ownLease;
  const canDecide = current?.can_review === true && (!leaseRequired || ownLease);

  return (
    <div className={styles.workspace}>
      <aside aria-label="Review queue">
        <Card title="Review queue">
          <p className="muted">{queue.length} waiting · oldest first</p>
          <ul className={styles.sideList}>
            {queue.map(item => {
              const active = item.application_id === application.id;
              const details = <>
                <strong>{shortRef(item.application_id)}</strong>
                <small>{item.reasons.join(", ") || "Manual review"} · {item.branch_id ?? "Online"}</small>
                <small>{formatVnd(item.amt_credit)} · {new Date(item.since).toLocaleString("en-GB")}</small>
                {item.can_review ? null : <small>You submitted this one</small>}
              </>;
              return <li key={item.application_id}>
                {item.can_review || active ? <Link className={styles.queueEntry}
                  aria-current={active ? "page" : undefined}
                  href={`/reviews/${encodeURIComponent(item.application_id)}`}>{details}</Link>
                  : <div className={styles.queueEntry} aria-current={active ? "page" : undefined}>{details}</div>}
              </li>;
            })}
          </ul>
        </Card>
      </aside>
      <div className={`stack ${styles.content}`}>
      <div className={styles.caseHeader}>
        <div>
          <small className="muted">Application {shortRef(application.id)} · {current?.branch_id ?? "Online"}</small>
          <h1 className={styles.title}>{application.applicant?.full_name ?? shortRef(application.id)} · {formatVnd(application.amt_credit)}</h1>
        </div>
        <span className="badge">{canDecide ? (leaseRequired ? "Claimed by you" : "Eligible for review") : "Read-only review"}</span>
      </div>
      <div className={styles.twoColumns}>
        <Card title="1 · Evidence">
          <CustomerIdentity applicationId={application.id} applicant={application.applicant} canReveal />
          <ul style={{ margin: 0, paddingLeft: 18 }}>
            <li>Annual income <span className="amount">{formatVnd(application.amt_income_total)}</span> ({application.name_income_type})</li>
            <li>Credit requested <span className="amount">{formatVnd(application.amt_credit)}</span></li>
            <li>Documents: {application.documents.length ? application.documents.length : "none"}</li>
            <li>Current job since {application.employment_start_date ?? "not employed"}</li>
          </ul>
        </Card>
        <Card title="2 · Model explanation">
          {explanation ? (
            <>
              <p className="muted" style={{ margin: 0, fontSize: 12 }}>
                Model {explanation.model_version ?? "—"} · feature set {explanation.feature_set_sha256?.slice(0, 8) ?? "—"}
                {explanation.explanation?.additive_ok === true ? " · additivity verified" : ""}
              </p>
              <div className={styles.metrics}>
                <div className={styles.metric}>Probability of default
                  <strong aria-label={`P(default) ${explanation.score?.toFixed(2) ?? "—"}`}>{explanation.score?.toFixed(2) ?? "—"}</strong>
                </div>
                <div className={styles.metric}>Band
                  <strong>{explanation.band ?? "—"}{explanation.bands ? ` (${explanation.bands.approve_below}–${explanation.bands.reject_above})` : ""}</strong>
                </div>
              </div>
              {explanation.contributions ? <ContributionBars contributions={explanation.contributions} /> : null}
              <p className="muted" style={{ margin: 0, fontSize: 12 }}>
                SHAP contributions show how each input affected the model margin in log-odds.
                {explanation.explanation ? ` Baseline: ${explanation.explanation.base_value.toFixed(2)}.` : ""}
              </p>
            </>
          ) : (
            <p className="muted" style={{ margin: 0 }}>No automated score: features were incomplete or scoring was unavailable.</p>
          )}
        </Card>
      </div>
      <Card title="3 · Your decision">
        {leaseRequired ? <form action={changeClaim} className="row">
          <CsrfField token={session.csrfToken} />
          <input type="hidden" name="id" value={application.id} />
          <input type="hidden" name="operation" value={ownLease ? "release" : "claim"} />
          {ownLease ? <button className="btn" type="submit">Release claim</button> :
            <button className="btn" type="submit" disabled={leaseHeldByOther || !current?.can_review}>
              {leaseHeldByOther ? "Claimed by another underwriter" : "Claim for 15 minutes"}
            </button>}
          {ownLease && current?.lease_expires_at ? <small className="muted">Claim expires {new Date(current.lease_expires_at).toLocaleTimeString("en-GB")}</small> : null}
        </form> : null}
        {canDecide ? <form action={decide} className="stack">
          <CsrfField token={session.csrfToken} />
          <input type="hidden" name="id" value={application.id} />
          <fieldset className="row" style={{ border: 0, padding: 0, margin: 0 }}>
            <legend className="visually-hidden">Outcome</legend>
            <label className="row"><input type="radio" name="outcome" value="approved" required /> Approve</label>
            <label className="row"><input type="radio" name="outcome" value="rejected" /> Reject</label>
          </fieldset>
          <div className="grid">
            <div className="field">
              <label htmlFor="reason_code">Reason code</label>
              <select id="reason_code" name="reason_code">
                <option value="INCOME_VERIFIED">Income verified by documents</option>
                <option value="AFFORDABILITY_NOT_SHOWN">Affordability not demonstrated</option>
                <option value="BRANCH_CONCERN">Concern raised by the branch</option>
              </select>
            </div>
            <div className="field">
              <label htmlFor="reason">Reason (required)</label>
              <textarea id="reason" name="reason" rows={2} required minLength={10} maxLength={1000} />
            </div>
          </div>
          <button className="btn btn-primary" type="submit">Record decision</button>
          <p className="muted" style={{ margin: 0, fontSize: 12 }}>Recorded with your identity and the reason in the audit trail. The 15-minute claim renews when you claim again.</p>
        </form> : <p className="muted">This case cannot be decided from your account.</p>}
        <Link className="btn" href="/reviews">Back to queue</Link>
      </Card>
      </div>
    </div>
  );
}
