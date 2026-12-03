import { readFileSync } from "node:fs";

export type Realm = "staff" | "customers";

export interface PortalConfig {
  realm: Realm;
  issuer: string;
  clientId: string;
  clientSecret: string;
  /** Public origin of this portal, e.g. https://staff.credit.local */
  baseUrl: string;
  redisUrl: string;
  /** In-cluster Loan API, e.g. http://api-service.api-gateway.svc */
  apiBaseUrl: string;
  /** Idle and absolute session lifetimes (seconds). */
  idleTimeout: number;
  absoluteTimeout: number;
  /** Local development only: accept an http:// issuer (Keycloak on localhost). */
  allowInsecureHttp: boolean;
}

function required(name: string): string {
  const value = process.env[name];
  if (!value) throw new Error(`${name} is not set`);
  return value;
}

/**
 * A secret given as a file (NAME_FILE, a read-only Secret volume) is read from there, so it is not in the process
 * environment (`kubectl describe pod`, /proc/<pid>/environ, crash dumps). The plain variable stays as a development
 * fallback and warns once; with neither set, or an unreadable or empty file, the start fails.
 */
let warned = new Set<string>();

export function readSecret(name: string): string {
  const path = process.env[`${name}_FILE`];
  if (path) {
    let text: string;
    try {
      text = readFileSync(path, "utf8");
    } catch {
      throw new Error(`${name}_FILE ${path} cannot be read`);
    }
    const value = text.replace(/\r?\n$/, "");
    if (!value) throw new Error(`${name}_FILE ${path} is empty`);
    return value;
  }
  const value = process.env[name];
  if (!value) throw new Error(`${name} is not set (give ${name}_FILE, a read-only file)`);
  if (!warned.has(name)) {
    warned.add(name);
    console.warn(`${name} is read from the environment; use ${name}_FILE (a read-only Secret file) outside development`);
  }
  return value;
}

/** Test hook: forget which warnings were printed. */
export function resetSecretWarnings(): void {
  warned = new Set();
}

export function loadConfig(realm: Realm): PortalConfig {
  return {
    realm,
    issuer: required("OIDC_ISSUER"),
    clientId: required("OIDC_CLIENT_ID"),
    clientSecret: readSecret("OIDC_CLIENT_SECRET"),
    baseUrl: required("PORTAL_BASE_URL").replace(/\/$/, ""),
    redisUrl: required("SESSION_REDIS_URL"),
    apiBaseUrl: required("API_BASE_URL").replace(/\/$/, ""),
    idleTimeout: Number(process.env.SESSION_IDLE_SECONDS ?? 1800),
    absoluteTimeout: Number(process.env.SESSION_ABSOLUTE_SECONDS ?? 28800),
    allowInsecureHttp: process.env.OIDC_ALLOW_INSECURE_HTTP === "true" && process.env.NODE_ENV !== "production",
  };
}
