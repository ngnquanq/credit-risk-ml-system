"use server";

import { ApiError, api, assertMutation, requireSession } from "@crs/auth/server";

type LookupResult = { found: boolean; applications: number; statuses: string[] };

export async function lookup(form: FormData): Promise<{ result?: LookupResult; error?: string }> {
  const session = await requireSession("staff", ["loan_officer"]);
  await assertMutation("staff", session, form);
  try {
    const result = await api<LookupResult>("staff", session, "/api/v1/customers:lookup", {
      method: "POST",
      body: JSON.stringify({
        citizen_id: String(form.get("citizen_id") ?? ""),
        purpose: String(form.get("purpose") ?? ""),
      }),
    });
    return { result: { found: result.found, applications: result.applications, statuses: result.statuses } };
  } catch (error) {
    if (error instanceof ApiError && error.status === 422) return { error: "Check the ID number and lookup purpose." };
    if (error instanceof ApiError && error.status === 403) return { error: "Lookup is unavailable for this account." };
    return { error: "Lookup is temporarily unavailable." };
  }
}
