import { requireSession } from "@crs/auth/server";
import { Card } from "@crs/ui";
import Link from "next/link";

export default async function AlreadyApplied() {
  await requireSession("staff", ["loan_officer"]);
  return (
    <Card title="This customer already has an application">
      <p style={{ margin: 0 }}>
        The system keeps one application per customer, including one that already has a final decision. Closing a case
        does not allow a new submission. Ask the customer for their application reference (it starts with HS-) or check
        the status they see in the applicant portal.
      </p>
      <Link className="btn" href="/applications/new" style={{ alignSelf: "flex-start" }}>Back to the form</Link>
    </Card>
  );
}
