"use client";

import { useState } from "react";
import { Card, CsrfField } from "@crs/ui";
import { lookup } from "./lookup";

export function CustomerLookup({ csrfToken }: { csrfToken: string }) {
  const [response, setResponse] = useState<Awaited<ReturnType<typeof lookup>>>();
  const [pending, setPending] = useState(false);

  return (
    <Card title="Look up another customer">
      <form className="stack" onSubmit={async event => {
        event.preventDefault();
        const form = new FormData(event.currentTarget);
        setPending(true);
        setResponse(undefined);
        try {
          setResponse(await lookup(form));
        } catch {
          setResponse({ error: "Lookup is temporarily unavailable." });
        } finally {
          setPending(false);
        }
      }}>
        <CsrfField token={csrfToken} />
        <div className="field">
          <label htmlFor="lookup-id">Citizen ID</label>
          <input id="lookup-id" name="citizen_id" inputMode="numeric" pattern="[0-9]{12}" maxLength={12} required />
        </div>
        <div className="field">
          <label htmlFor="lookup-purpose">Purpose</label>
          <select id="lookup-purpose" name="purpose" required defaultValue="">
            <option value="" disabled>Select a purpose</option>
            <option value="co_applicant">Co-applicant on this application</option>
            <option value="guarantor">Guarantor</option>
            <option value="customer_present">Customer present</option>
          </select>
        </div>
        <div className="row"><button className="btn" disabled={pending}>{pending ? "Looking up…" : "Look up"}</button></div>
        {response?.error ? <p role="alert">{response.error}</p> : null}
        {response?.result ? (
          <p role="status">{response.result.found
            ? `${response.result.applications} applications · ${response.result.statuses.map(s => s.replaceAll("_", " ")).join(", ")}`
            : "No matching customer."}</p>
        ) : null}
        <small className="muted">Exact-ID lookup. Application counts and statuses only. The purpose and result are audited.</small>
      </form>
    </Card>
  );
}
