# Intake, identity and review

## Portals and identity

We build two portals with **Next.js App Router and TypeScript**. Each acts as a **backend for frontend (BFF)**, a server layer that manages the browser session and calls the Loan API. The applicant portal is the public intake channel. The staff portal serves the lender's review and operations workflows through a separate ingress. This gives each channel its own sign-in policy and session boundary. [Portal structure](../../../portals/README.md) · [Portal and identity decision](../../adr/0012-keycloak-realms-and-bff-portals.md)

### Sign-in, intake and review flow

```mermaid
sequenceDiagram
    autonumber
    actor U as Applicant or staff
    participant P as Next.js portal
    participant K as Keycloak
    participant S as Redis sessions
    U->>P: Start sign-in
    P-->>U: Redirect to the selected realm
    U->>K: Sign in
    K-->>U: Redirect with login code
    U->>P: Open callback with code
    P->>K: Exchange code for tokens
    K-->>P: Return tokens
    P->>S: Store server-side session
    P-->>U: Set opaque session cookie
```

```mermaid
sequenceDiagram
    autonumber
    actor U as Applicant or staff
    participant P as Next.js portal
    participant A as Loan API
    participant D as PostgreSQL
    U->>P: Submit or review a case
    P->>P: Resolve server-side session
    alt Session is valid
        P->>A: Send case action and bearer token
        A->>A: Verify token and authorize case action
        alt Action is allowed
            A->>D: Read case or commit change
            D-->>A: Return case or commit result
            A-->>P: Return outcome
            P-->>U: Show outcome
        else Action is denied
            A-->>P: Return access error
            P-->>U: Show access error
        end
    else Session has expired
        P-->>U: Require sign-in
    end
```

| Legend | Meaning |
| --- | --- |
| Person / participant | Human actor / service or datastore. |
| Solid arrow | Request, internal operation or write. |
| Dashed arrow | Response or browser redirect. |
| Numbered message | Order within each diagram. The second diagram begins with a new request after sign-in. |
| `alt` / `else` | Only the branch matching the condition runs. |

### Time limits and request limits

| Boundary | Configured behavior |
| --- | --- |
| Keycloak tokens and sign-in session | Both realms set a 5-minute access token lifetime, 30-minute idle SSO timeout and 8-hour absolute SSO lifetime. |
| Next.js portal session | Redis session defaults are 30 minutes idle and 8 hours absolute. Reading a valid session extends its idle expiry while the absolute cap still applies. |
| Keycloak failed sign-ins | Brute-force protection is enabled. The configured failure threshold is 5 for staff and 10 for customers. Both cap failure waits at 15 minutes. |
| Applicant portal ingress | 5 requests per second per client address, with a burst multiplier of 4. |
| Keycloak ingress | 10 requests per second per client address. |
| Direct Loan API ingress | 25 requests per second, burst multiplier 4 and 50 open connections per client address. Portal-to-API calls use the internal service and bypass this ingress. |

These are manifest settings and code defaults. They describe session expiry and ingress limits rather than a concurrent-login cap or a single timeout for the entire decision flow. Verify active ingress and realm settings when measuring a deployment.

[Portal session settings](../../../portals/packages/auth/src/config.ts) · [Portal ingress](../../../portals/deploy/portals.yaml) · [Keycloak ingress](../../../platform/foundation/identity/02-keycloak.yaml) · [API ingress](../../../services/loan-api/deploy/api/06-ingress.yaml)

### How Keycloak is configured

A **realm** is a Keycloak boundary for users, roles, clients and sign-in settings. An **OpenID Connect (OIDC) client** is the registered application that requests sign-in and tokens from that realm.

| Realm | Client | Sign-in policy | Roles |
| --- | --- | --- | --- |
| `customers` | `applicant-portal` | Self-registration with email verification | `applicant` |
| `staff` | `staff-portal` | Managed staff accounts and multifactor authentication (MFA) in the secured configuration | `loan_officer`, `underwriter`, `risk_manager`, `auditor`, `admin` |

Both portal clients are confidential clients and use Authorization Code with Proof Key for Code Exchange (PKCE S256). Each realm issues tokens with its own issuer. The portal access tokens target the `credit-api` audience. The realm split lets the lender apply staff enrollment and MFA rules independently of public registration. Check the deployment overlay when validating MFA behavior in local development. [Customer realm](../../../platform/foundation/identity/realms/customers.json) · [Staff realm](../../../platform/foundation/identity/realms/staff.json)

### Follow sign-in into the API

1. The Next.js login route creates the OIDC request and redirects the browser to Keycloak. The callback completes the code exchange on the portal server.
2. The shared auth package keeps tokens in a Redis-backed server session. The browser carries an opaque session cookie. This reduces browser exposure of access and refresh tokens.
3. The portal sends a bearer token when it calls the API. API authentication verifies the signature, issuer, audience, expiry and applicable staff assurance level. It builds a principal from the subject, realm, roles and staff branch claim.
4. The API loads the case facts and runs `authorize(principal, action, resource)`. Portal route guards guide navigation. The API makes the authorization decision for each protected action.

[Portal auth routes](../../../portals/apps/applicant-portal/app/auth) · [Shared portal auth](../../../portals/packages/auth) · [Token and authorization walkthrough](../authn-authz.md)

### BFF security and production readiness

The portals implement the BFF in Next.js with the shared `openid-client` package. The browser receives the authorization code during the redirect and an opaque session cookie after login. The access and refresh tokens stay with the BFF and its Redis session store.

| Control | Implementation and evidence boundary |
| --- | --- |
| Login integrity | `startLogin` creates PKCE S256, state and nonce. The callback consumes pending state and passes the expected values to `openid-client`. The pending state has a 10-minute expiry. |
| Realm binding | Each portal fixes its realm in its route handler and uses its own issuer, callback host and Redis logical database. Pending login records do not carry a separate issuer field. Verify rejection of mismatched issuer or callback in deployment. |
| Cookie and session fixation | Successful login creates a fresh random session ID. The session cookie is `HttpOnly`, `Secure` and `SameSite=Lax`. |
| Logout and revocation | User-initiated portal logout deletes the Redis session, clears the cookie and redirects to Keycloak logout. No Keycloak back-channel logout handler is wired to invalidate portal sessions after an admin-side action. Deleting a Redis key blocks subsequent use through the portal. Independent bearer-token validation follows the token lifetime and API policy. |
| Token refresh | The server attempts refresh within 30 seconds of access-token expiry. Refresh failure removes the session. The current code has no per-session distributed lock, so concurrent requests can race. |
| Session storage | The base deployment uses an internal `redis://` endpoint and NetworkPolicy. Logical databases separate session keys. The current session store serializes tokens as JSON. Redis TLS, authentication with scoped ACLs, and application-layer encryption are not configured in this path. |

[OIDC flow](../../../portals/packages/auth/src/oidc.ts) · [Sessions](../../../portals/packages/auth/src/session.ts) · [Logout](../../../portals/packages/auth/src/routes.ts) · [Redis deployment](../../../portals/deploy/portals.yaml) · [OAuth security guidance](https://www.rfc-editor.org/rfc/rfc9700.html#section-4.4)

### How permissions work

The policy combines the caller's role with facts such as case ownership, branch, workflow state and who submitted the case.

| Role | Example API rule |
| --- | --- |
| Applicant | Can submit through self-service and read their own case and decision. |
| Loan officer | Can submit on the staff channel for the same branch. Reading sensitive identity fields requires the relevant case relationship and a recorded reason. |
| Underwriter | Can work referred cases. Separation of duties prevents claim or decision on their own submission. |
| Risk manager | Can propose a policy change. Approval requires a different eligible approver. |
| Auditor | Can read the audit trail and inspect recorded decision evidence under the audit rules. |
| Admin | Has an explicit role in the policy. Check the action table for the operations it grants. |

If a token fails verification, the API rejects authentication. A valid token still needs a rule for the requested resource. A stale or incorrect branch claim can therefore change what a loan officer may access without affecting sign-in. Audit events provide evidence of authorization outcomes. [API policy and predicates](../../../services/loan-api/src/authz/policy.py) · [Authorization integration tests](../../../tests/integration/api/test_access_control.py)

## Loan API and operational database

The API validates input and persists the application in PostgreSQL. The commit is the handoff to CDC. A submission response can precede downstream feature processing. When the database write fails, the request cannot establish a durable application.

[Source or evidence](../../../services/loan-api/src/entrypoints/api/main.py)

## Document storage

The API issues a scoped upload policy and records document references on the case. The browser uploads to object storage. Storage availability affects document operations and the evidence reviewers can inspect.

[Source or evidence](../../../services/loan-api/src/entrypoints/api/documents.py)

## Review and overrides

Staff actions flow through authorization and workflow rules before a status change is recorded. The automated recommendation and final disposition serve different reporting purposes. An unavailable review path delays referred cases.

[Source or evidence](../../../services/loan-api/src/entrypoints/api/overrides.py)

## State ownership

Operational PostgreSQL owns the application and status history. Object storage owns uploaded bytes. The review API reads the persisted case rather than treating a scoring response as a final staff disposition. Use the [database migrations](../../../services/loan-api/schema) to trace which fields belong to the application and which belong to the status log.

## Trace an application in code

1. Start at `create_loan_application` in the [API entry point](../../../services/loan-api/src/entrypoints/api/main.py). Follow validation and authorization, the idempotent retry branches, then the write. The public application ID is the portal-facing identifier.
2. Follow the database definitions in [migrations](../../../services/loan-api/schema). Distinguish the application row, protected identity and status history. The application commit is the point the CDC path can observe. A failed transaction produces no new committed application for Debezium.
3. Follow upload handling in [documents.py](../../../services/loan-api/src/entrypoints/api/documents.py). The API mediates permission and issues a scoped upload policy. Object bytes use a separate storage boundary, so document errors need their own investigation.
4. Follow the status and review routes in the same API entry point. Status reads use persisted history. Review claim and review decision are separate actions, which gives the system a place to enforce case ownership and retain an auditable transition.

[Component guide](README.md)
