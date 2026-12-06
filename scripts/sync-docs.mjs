#!/usr/bin/env node
/**
 * Pull pages from master's docs/ into the site. docs/ on master stays the single source of
 * truth; this branch only holds the site and this mapping.
 *
 * Where docs/ comes from (this branch has no docs/ of its own):
 * - default: exported from the git ref DOCS_REF (default origin/master) of this same repository,
 *   so `git switch docs-site && npm run dev` works inside the repo with no other checkout;
 * - DOCS_SOURCE: a directory that already holds docs/ (CI checks master out into source/docs).
 * SOURCE_SHA overrides the commit shown in the footer.
 *
 * Per page: the first "# Heading" becomes the frontmatter title, relative links to other synced
 * pages become site links, links to anything else in the repo go to GitHub, images are copied
 * to public/, and ```mermaid fences become <pre class="mermaid"> for the client-side renderer.
 */
import { cpSync, existsSync, readdirSync, mkdirSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { dirname, join, normalize, posix, relative, resolve } from "node:path";
import { execFileSync } from "node:child_process";
import { fileURLToPath } from "node:url";

const SITE = resolve(dirname(fileURLToPath(import.meta.url)), "..");
const CACHE = join(SITE, ".cache/source");

/** Directory with the docs/ tree, and the commit it came from. */
function resolveSource() {
  if (process.env.DOCS_SOURCE) {
    const dir = resolve(SITE, process.env.DOCS_SOURCE);
    return { dir, sha: process.env.SOURCE_SHA ?? gitSha(["-C", dir, "rev-parse", "HEAD"]) };
  }
  const ref = process.env.DOCS_REF ?? "origin/master";
  rmSync(CACHE, { recursive: true, force: true });
  mkdirSync(CACHE, { recursive: true });
  const tar = join(CACHE, "docs.tar");
  execFileSync("git", ["-C", SITE, "archive", "--format=tar", "-o", tar, ref, "docs"]);
  execFileSync("tar", ["-xf", tar, "-C", CACHE]);
  rmSync(tar);
  return { dir: join(CACHE, "docs"), sha: process.env.SOURCE_SHA ?? gitSha(["-C", SITE, "rev-parse", ref]) };
}

function gitSha(args) {
  try {
    return execFileSync("git", args, { encoding: "utf8", stdio: ["ignore", "pipe", "ignore"] }).trim();
  } catch {
    return "unknown";
  }
}

const { dir: SOURCE, sha: SOURCE_SHA } = resolveSource();
const BASE = "/credit-risk-ml-system";
const REPO = "https://github.com/ngnquanq/credit-risk-ml-system";
const OUT = join(SITE, "src/content/docs/synced");
const ASSETS = join(SITE, "public/docs-assets");

/** docs/ path -> site slug (files live under src/content/docs/synced; the slug sets the URL). */
export const PAGES = {
  "architecture/components/README.md": "architecture/component-guide",
  "architecture/components/intake.md": "architecture/component-guide/intake",
  "architecture/components/streaming.md": "architecture/component-guide/streaming",
  "architecture/components/scoring.md": "architecture/component-guide/scoring",
  "architecture/components/reporting.md": "architecture/component-guide/reporting",
  "architecture/components/model-lifecycle.md": "architecture/component-guide/model-lifecycle",
  "architecture/components/security-recovery.md": "architecture/component-guide/security-recovery",
  "architecture/components/platform-operations.md": "architecture/component-guide/platform-operations",
  "blog/README.md": "blog",
  "blog/02-score-to-decision.md": "blog/score-to-decision",
  "blog/03-streaming-features.md": "blog/streaming-features",
  "blog/04-model-training-and-serving.md": "blog/model-training-and-serving",
  "blog/05-drift-and-incident-response.md": "blog/drift-and-incident-response",
  "blog/06-security-and-recovery.md": "blog/security-and-recovery",
  "blog/07-reporting-and-business-impact.md": "blog/reporting-and-business-impact",
  "03-handoff/reviewer-guide.md": "reference/reviewer-guide",
  "learn/README.md": "learn",
  "learn/first-lab.md": "learn/first-lab",
  "README.md": "guide/documentation-index",
  "architecture/codebase-guide.md": "guide/codebase",
  "03-handoff/current-state.md": "delivery/current-state",
  "03-handoff/lab-bi-recovery.md": "ops/lab-bi-recovery",
  "03-handoff/aws-emulator-capabilities.md": "ops/aws-emulator-capabilities",
  "security/configuration-and-secrets.md": "security/configuration-and-secrets",
  "security/key-management.md": "security/key-management",
  "blog/01-two-ways-to-run-a-credit-risk-platform-on-aws.md": "architecture/aws-deployment-comparison",
  "architecture/drift-retraining-evidence.md": "ml/drift-retraining-drill",
  "01-business/business-outcomes.md": "delivery/business-outcomes",
  "01-business/business-constraints.md": "delivery/business-constraints",
  "01-business/data-definition.md": "ml/data-definition",
  "01-business/credit-risk-modeling-references.md": "ml/modeling-references",
  "02-product/epics.md": "delivery/epics",
  "03-handoff/README.md": "delivery/handoff-index",
  "03-handoff/E2-feature-catalog-and-parity.md": "delivery/e2-feature-catalog",
  "03-handoff/E3-exactly-once-readiness.md": "delivery/e3-readiness",
  "03-handoff/E5-decision-delivery.md": "delivery/e5-decision-delivery",
  "03-handoff/E6-fair-governed-model.md": "delivery/e6-governed-model",
  "03-handoff/E7-model-lineage.md": "delivery/e7-model-lineage",
  "03-handoff/delivery-reconciliation.md": "delivery/delivery-reconciliation",
  "03-handoff/test-env-runbook.md": "ops/test-environment-runbook",
  "03-handoff/aws-emulator-compatibility.md": "ops/aws-emulator-compatibility",
  "03-handoff/loadtest-2026-11-27-full-flow.md": "ops/loadtest-2026-11-27-full-flow",
  "03-handoff/loadtest-2026-11-28-after-fixes.md": "ops/loadtest-2026-11-28-after-fixes",
  "03-handoff/loadtest-2026-11-29-150.md": "ops/loadtest-2026-11-29-150",
  "03-handoff/feature-governance-plan.md": "delivery/feature-governance-plan",
  "03-handoff/E9-security-baseline.md": "security/e9-security-baseline",
  "03-handoff/E11-identity-access.md": "security/e11-identity-access",
  "03-handoff/E12-portals.md": "security/e12-portals",
  "03-handoff/E13-audit-trail.md": "security/e13-audit-trail",
  "03-handoff/E14-explainability.md": "security/e14-explainability",
  "security/threat-model.md": "security/threat-model",
  "03-handoff/E15-resilience-failover.md": "ops/e15-resilience-failover",
  "03-handoff/E16-uat-release.md": "ops/e16-uat-release",
  "release/checklist.md": "ops/release-checklist",
  "release/uat-signoff-template.md": "ops/uat-signoff-template",
  "runbooks/README.md": "ops/runbooks",
  "runbooks/db-failover.md": "ops/runbook-db-failover",
  "runbooks/dlq-redrive.md": "ops/runbook-dlq-redrive",
  "runbooks/kafka-broker-lost.md": "ops/runbook-kafka-broker-lost",
  "runbooks/keycloak-down.md": "ops/runbook-keycloak-down",
  "runbooks/scoring-down.md": "ops/runbook-scoring-down",
  "architecture/domain-model.md": "architecture/domain-model",
  "architecture/model-serving.md": "architecture/model-serving",
  "architecture/environments.md": "architecture/environments",
  "architecture/authn-authz.md": "architecture/authn-authz",
  "architecture/system-overview.md": "architecture/system-overview-summary",
  "architecture/c4/README.md": "architecture/reference/c4-guide",
  "architecture/c4/docs/01-overview.md": "architecture/reference/overview",
  "architecture/c4/docs/02-context-and-containers.md": "architecture/reference/context-and-containers",
  "architecture/c4/docs/03-components.md": "architecture/reference/components",
  "architecture/c4/docs/04-runtime-sequences.md": "architecture/reference/runtime-sequences",
  "architecture/c4/docs/05-data-flow.md": "architecture/reference/data-flow",
  "architecture/c4/docs/06-deployment.md": "architecture/reference/deployment",
  "architecture/c4/docs/07-findings.md": "architecture/reference/findings",
  "adr/README.md": "decisions/index",
  "adr/0001-use-clickhouse-as-data-warehouse.md": "decisions/0001-clickhouse-data-warehouse",
  "adr/0002-event-driven-architecture-with-kafka.md": "decisions/0002-event-driven-kafka",
  "adr/0003-feast-as-feature-store.md": "decisions/0003-feast-feature-store",
  "adr/0004-kserve-and-bentoml-for-model-serving.md": "decisions/0004-kserve-bentoml-serving",
  "adr/0005-migrate-to-kubernetes.md": "decisions/0005-kubernetes",
  "adr/0007-flink-for-stream-processing.md": "decisions/0007-flink-stream-processing",
  "adr/0008-load-test-pipeline-bottleneck-fixes.md": "decisions/0008-load-test-fixes",
  "adr/0009-model-training-and-promotion-pipeline.md": "decisions/0009-training-and-promotion",
  "adr/0010-knative-sequence-scoring-pipeline.md": "decisions/0010-knative-sequence-scoring",
  "adr/0011-monorepo-layout-for-portals-contracts-and-environments.md": "decisions/0011-monorepo-layout",
  "adr/0012-keycloak-realms-and-bff-portals.md": "decisions/0012-keycloak-and-bff-portals",
  "adr/0013-role-based-data-and-explanation-visibility.md": "decisions/0013-role-based-visibility",
  "adr/0014-applicant-personal-data-and-opaque-ids.md": "decisions/0014-personal-data-and-opaque-ids",
  "adr/0015-services-layout-high-cohesion-low-coupling.md": "decisions/0015-services-layout",
  "adr/0016-training-data-lineage-and-reproducible-models.md": "decisions/0016-training-data-lineage",
  "adr/0017-platform-foundation-layout.md": "decisions/0017-platform-foundation-layout",
  "adr/0018-serve-the-model-with-triton.md": "decisions/0018-triton-model-serving",
  "adr/0019-cdc-is-the-only-application-event-source.md": "decisions/0019-cdc-event-source",
  "adr/0020-two-deployment-targets-one-trunk.md": "decisions/0020-deployment-targets",
  "adr/0021-environments-dev-test-on-aws-emulator-prod-on-aws.md": "decisions/0021-environments",
  "adr/0022-key-and-certificate-management.md": "decisions/0022-key-certificate-management",
  "adr/0023-model-monitoring-without-evidently.md": "decisions/0023-model-monitoring",
  "adr/0024-bureau-segment-and-input-coverage-rules.md": "decisions/0024-bureau-segment-and-input-coverage-rules",
  "adr/0025-controlled-human-overrides.md": "decisions/0025-controlled-human-overrides",
  "adr/0026-dual-key-promotion.md": "decisions/0026-dual-key-promotion",
  "adr/0027-applicant-erasure-by-crypto-shredding.md": "decisions/0027-applicant-erasure-by-crypto-shredding",
  "adr/0029-scale-kafka-consumers-on-lag.md": "decisions/0029-scale-kafka-consumers-on-lag",
};

const escapeHtml = (s) => s.replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;");

function rewriteLink(target, fromDoc) {
  if (/^([a-z]+:|#|\/\/)/i.test(target)) return target;
  const [path, anchor] = target.split("#");
  const resolved = posix.normalize(posix.join(posix.dirname(fromDoc), path));
  const hash = anchor ? `#${anchor}` : "";
  if (PAGES[resolved]) {
    const slug = PAGES[resolved] === "decisions/index" ? "decisions" : PAGES[resolved];
    return `${BASE}/${slug}/${hash}`;
  }
  // Anything else in the repository: link to it on GitHub (docs/ is the repo's docs folder).
  const repoPath = posix.normalize(posix.join("docs", resolved));
  if (repoPath.startsWith("..")) return target;
  const kind = /\.[a-z0-9]+$/i.test(repoPath) ? "blob" : "tree";
  return `${REPO}/${kind}/master/${repoPath.replace(/\/$/, "")}${hash}`;
}

function convert(markdown, fromDoc) {
  let title = fromDoc;
  let body = markdown.replace(/^#\s+(.+)\n+/m, (_, h) => {
    title = h.trim();
    return "";
  });
  // These docs are published as a public site. Keep operational instructions while
  // replacing lab-private endpoints and operator home-directory paths.
  body = body
    .replace(/(?<![\d.])(?:10(?:\.\d{1,3}){3}|192\.168(?:\.\d{1,3}){2}|172\.(?:1[6-9]|2\d|3[01])(?:\.\d{1,3}){2})(?::\d{1,5})?(?![\d.])/g, "lab-private-endpoint")
    .replace(/~\/[A-Za-z0-9_./-]+/g, "~/[lab-local-path]");
  if (fromDoc === "architecture/environments.md") {
    body = body.replace(
      /Run `make test-env-up` \(being written;[\s\S]*?the keys\./,
      "Run `make test-env-up TARGET=eks-oss` (or `TARGET=aws-managed` when its target directories are present). The current commands, Flink user step, recovery behavior and emulator limits are in the [test-environment runbook](../03-handoff/test-env-runbook.md). Personal data written while the emulator KMS is the key wrapper is disposable: a restart loses the keys.",
    );
  }
  // Mermaid: HTML block type 1 (<pre>) may contain blank lines, so the diagram survives intact.
  body = body.replace(/```mermaid\n([\s\S]*?)```/g, (_, code) => `<pre class="mermaid">\n${escapeHtml(code)}</pre>`);
  // Images: copy and point at public/.
  body = body.replace(/!\[([^\]]*)\]\(([^)\s]+)\)/g, (match, alt, src) => {
    if (/^[a-z]+:/i.test(src)) return match;
    const rel = posix.normalize(posix.join(posix.dirname(fromDoc), src));
    const from = join(SOURCE, rel);
    if (!existsSync(from)) return match;
    mkdirSync(dirname(join(ASSETS, rel)), { recursive: true });
    cpSync(from, join(ASSETS, rel));
    return `![${alt}](${BASE}/docs-assets/${rel})`;
  });
  // Links (not images).
  body = body.replace(/(?<!!)\[([^\]]+)\]\(([^)\s]+)\)/g, (_, text, target) => `[${text}](${rewriteLink(target, fromDoc)})`);
  return { title, body };
}

rmSync(OUT, { recursive: true, force: true });
rmSync(ASSETS, { recursive: true, force: true });
let count = 0;
for (const [doc, slug] of Object.entries(PAGES)) {
  const file = join(SOURCE, doc);
  if (!existsSync(file)) {
    console.warn(`skip (missing on source): ${doc}`);
    continue;
  }
  const { title, body } = convert(readFileSync(file, "utf8"), doc);
  const front = [
    "---",
    `title: ${JSON.stringify(title)}`,
    `slug: ${slug}`,
    `editUrl: ${REPO}/edit/master/docs/${doc}`,
    "---",
    "",
  ].join("\n");
  const out = join(OUT, normalize(slug) + ".md");
  mkdirSync(dirname(out), { recursive: true });
  writeFileSync(out, front + body);
  count++;
}
// These C4 views are presented through site-only Zoom components rather than
// image links in the source Markdown, so copy them explicitly.
const c4Images = "architecture/c4/docs/images";
for (const file of readdirSync(join(SOURCE, c4Images)).filter(name => name.endsWith(".svg"))) {
  const image = posix.join(c4Images, file);
  const from = join(SOURCE, image);
  if (!existsSync(from)) continue;
  const to = join(ASSETS, image);
  mkdirSync(dirname(to), { recursive: true });
  cpSync(from, to);
}
const c4Presentation = "architecture/c4/presentation";
if (existsSync(join(SOURCE, c4Presentation))) {
  cpSync(join(SOURCE, c4Presentation), join(ASSETS, c4Presentation), { recursive: true });
}
const editableC4 = "architecture/c4/editable";
if (existsSync(join(SOURCE, editableC4))) {
  cpSync(join(SOURCE, editableC4), join(ASSETS, editableC4), { recursive: true });
}
const sha = SOURCE_SHA;
writeFileSync(join(SITE, "src/synced-meta.json"), JSON.stringify({ sha, syncedAt: new Date().toISOString() }, null, 2));
console.log(`synced ${count} pages from ${relative(SITE, SOURCE)} @ ${sha.slice(0, 7)}`);
