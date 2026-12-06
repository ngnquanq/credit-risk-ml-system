// @ts-check
import starlight from "@astrojs/starlight";
import { defineConfig } from "astro/config";

const slugs = (items) => items.map(([slug, label]) => ({ slug, ...(label ? { label } : {}) }));

/** Renders <pre class="mermaid"> blocks in the browser, re-themed for light and dark mode. */
function mermaid() {
  return {
    name: "crs-mermaid",
    hooks: {
      "astro:config:setup": ({ injectScript }) => {
        injectScript(
          "page",
          `
          import mermaid from "mermaid";
          const sources = new Map();
          async function render() {
            const blocks = [...document.querySelectorAll("pre.mermaid")];
            if (!blocks.length) return;
            const dark = document.documentElement.dataset.theme === "dark";
            mermaid.initialize({
              startOnLoad: false,
              theme: "base",
              fontFamily: "Be Vietnam Pro, system-ui, sans-serif",
              flowchart: { useMaxWidth: true, nodeSpacing: 36, rankSpacing: 48, padding: 12 },
              sequence: { useMaxWidth: true, actorMargin: 36, messageMargin: 28 },
              themeVariables: dark
                ? { fontSize: "16px", primaryColor: "#27272a", primaryTextColor: "#f4f4f5", primaryBorderColor: "#ef4d63",
                    lineColor: "#a1a1aa", secondaryColor: "#3f1218", tertiaryColor: "#18181b", noteBkgColor: "#3f1218" }
                : { fontSize: "16px", primaryColor: "#ffffff", primaryTextColor: "#111111", primaryBorderColor: "#c8102e",
                    lineColor: "#52525b", secondaryColor: "#fdecee", tertiaryColor: "#f4f4f5", noteBkgColor: "#fdecee" },
            });
            for (const el of blocks) {
              if (!sources.has(el)) sources.set(el, el.textContent);
              el.removeAttribute("data-processed");
              el.textContent = sources.get(el);
            }
            await mermaid.run({ nodes: blocks });
          }
          render();
          new MutationObserver(render).observe(document.documentElement, { attributeFilter: ["data-theme"] });
          `,
        );
      },
    },
  };
}

/** Click any diagram or image in a page to open it full screen: fit / 100% / 200%, drag to pan, Esc to close. */
function zoomViewer() {
  return {
    name: "crs-zoom",
    hooks: {
      "astro:config:setup": ({ injectScript }) => {
        injectScript(
          "page",
          `
          let overlay, active;
          function build() {
            overlay = document.createElement("div");
            overlay.className = "zoom-overlay";
            overlay.hidden = true;
            overlay.innerHTML = '<div class="zoom-bar"><button data-mode="fit">Fit</button><button data-mode="1">100%</button>' +
              '<button data-mode="2">200%</button><span class="zoom-note">drag to move · Esc to close</span><button data-mode="close">Close</button></div>' +
              '<div class="zoom-stage"></div>';
            document.body.appendChild(overlay);
            overlay.addEventListener("click", (e) => {
              const mode = e.target instanceof HTMLElement ? e.target.dataset.mode : null;
              if (mode === "close" || e.target === overlay) close();
              else if (mode) apply(mode);
            });
            const stage = overlay.querySelector(".zoom-stage");
            let drag = null;
            stage.addEventListener("mousedown", (e) => { drag = [e.clientX, e.clientY, stage.scrollLeft, stage.scrollTop]; stage.classList.add("grabbing"); });
            window.addEventListener("mouseup", () => { drag = null; stage.classList.remove("grabbing"); });
            window.addEventListener("mousemove", (e) => { if (drag) { stage.scrollLeft = drag[2] - (e.clientX - drag[0]); stage.scrollTop = drag[3] - (e.clientY - drag[1]); } });
          }
          function apply(mode) {
            if (!active) return;
            const stage = overlay.querySelector(".zoom-stage");
            const { node, width, height } = active;
            const padding = getComputedStyle(stage);
            const availableWidth = stage.clientWidth - parseFloat(padding.paddingLeft) - parseFloat(padding.paddingRight);
            const availableHeight = stage.clientHeight - parseFloat(padding.paddingTop) - parseFloat(padding.paddingBottom);
            const scale = mode === "fit" ? Math.min(availableWidth / width, availableHeight / height, 1) : Number(mode);
            node.style.maxWidth = "none";
            node.style.width = width * scale + "px";
            node.style.height = height * scale + "px";
          }
          function close() {
            if (!active) return;
            const { node, marker, style } = active;
            marker.replaceWith(node);
            if (style === null) node.removeAttribute("style");
            else node.setAttribute("style", style);
            active = null;
            overlay.hidden = true;
            document.body.classList.remove("zoom-open");
          }
          function open(node) {
            if (active) return;
            const box = node instanceof SVGElement ? node.viewBox.baseVal : null;
            const rect = node.getBoundingClientRect();
            const width = box?.width || node.naturalWidth || rect.width;
            const height = box?.height || node.naturalHeight || rect.height;
            if (!width || !height) return;
            if (!overlay) build();
            const marker = document.createComment("diagram position");
            node.before(marker);
            active = { node, marker, width, height, style: node.getAttribute("style") };
            const stage = overlay.querySelector(".zoom-stage");
            stage.append(node);
            overlay.hidden = false;
            document.body.classList.add("zoom-open");
            apply("fit");
            stage.scrollTo(0, 0);
          }
          document.addEventListener("click", (e) => {
            const t = e.target instanceof Element ? e.target : null;
            if (!t || t.closest(".zoom-overlay") || t.closest("a")) return;
            // The whole diagram block is the click target, so the visible "Expand" label works too.
            const block = t.closest("pre.mermaid");
            const figure = t.closest(".zoomable-figure");
            const img = t.closest(".sl-markdown-content img");
            const svg = block && block.querySelector("svg");
            if (svg) open(svg);
            else if (figure && figure.querySelector("img")) open(figure.querySelector("img"));
            else if (img) open(img);
          });
          window.addEventListener("resize", () => apply("fit"));
          document.addEventListener("keydown", (e) => { if (e.key === "Escape") close(); });
          `,
        );
      },
    },
  };
}

export default defineConfig({
  site: "https://ngnquanq.github.io",
  base: "/credit-risk-ml-system",
  integrations: [
    starlight({
      title: "Credit Risk Decisioning Platform",
      description:
        "An open, end-to-end reference for explainable, fair and auditable credit decisions: from change-data capture to a human reviewer.",
      logo: { src: "./src/assets/logo.svg", replacesTitle: false },
      favicon: "/favicon.svg",
      social: [{ icon: "github", label: "GitHub", href: "https://github.com/ngnquanq/credit-risk-ml-system" }],
      customCss: [
        "@fontsource/be-vietnam-pro/400.css",
        "@fontsource/be-vietnam-pro/500.css",
        "@fontsource/be-vietnam-pro/600.css",
        "@fontsource/be-vietnam-pro/700.css",
        "@fontsource/jetbrains-mono/400.css",
        "./src/styles/theme.css",
      ],
      components: { Footer: "./src/components/Footer.astro" },
      lastUpdated: false,
      sidebar: [
        {
          label: "Engineering blog",
          items: slugs([
            ["blog", "Engineering blog"],
            ["blog/score-to-decision", "From score to decision"],
            ["blog/streaming-features", "Streaming features"],
            ["blog/model-training-and-serving", "Training and serving"],
            ["blog/reporting-and-business-impact", "Reporting and business impact"],
            ["blog/drift-and-incident-response", "Testing, drift and incidents"],
            ["blog/security-and-recovery", "Security and recovery"],
            ["architecture/aws-deployment-comparison", "Two ways to deploy on AWS"],
          ]),
        },
        {
          label: "Start here",
          items: [
            { label: "Overview", link: "/" },
            ...slugs([
              ["guide/codebase", "Codebase guide"],
              ["delivery/current-state", "Current state and release evidence"],
              ["guide/documentation-index", "Documentation index"],
            ]),
          ],
        },
        {
          // Curated guide pages complement the synced master documentation and preserve established URLs.
          label: "Project guide",
          items: [
            ...slugs([
              ["guide/business-objective"],
              ["guide/results"],
              ["architecture/at-a-glance", "Architecture"],
              ["guide/quick-start-ml-only"],
              ["guide/prerequisites"],
              ["guide/local-development-no-kubernetes"],
            ]),
            {
              label: "Full stack deployment",
              collapsed: true,
              items: slugs([
                ["guide/full-stack-deployment", "Overview"],
                ["guide/full-stack-deployment/phase-1-cluster"],
                ["guide/full-stack-deployment/phase-2-build-images"],
                ["guide/full-stack-deployment/phase-3-core-data-platform"],
                ["guide/full-stack-deployment/phase-4-stream-processing"],
                ["guide/full-stack-deployment/phase-5-warehouse-load"],
                ["guide/full-stack-deployment/phase-6-ml-platform"],
                ["guide/full-stack-deployment/phase-7-training-infrastructure"],
                ["guide/full-stack-deployment/phase-8-observability"],
                ["guide/full-stack-deployment/phase-9-port-forwards"],
              ]),
            },
            ...slugs([
              ["guide/verify-end-to-end"],
              ["guide/project-structure"],
              ["guide/testing"],
              ["guide/performance-optimization-log"],
              ["guide/troubleshooting"],
              ["guide/operations"],
              ["guide/dataset"],
              ["guide/notebooks"],
              ["guide/future-development"],
              ["guide/reference"],
              ["guide/assumptions"],
              ["guide/license"],
            ]),
          ],
        },
        {
          label: "Component guide",
          items: slugs([
            ["architecture/component-guide", "Overview"],
            ["architecture/component-guide/intake", "Intake, identity and review"],
            ["architecture/component-guide/streaming", "Streaming and feature readiness"],
            ["architecture/component-guide/scoring", "Scoring and decision recording"],
            ["architecture/component-guide/reporting", "Reporting and business impact"],
            ["architecture/component-guide/model-lifecycle", "Training, promotion and drift"],
            ["architecture/component-guide/security-recovery", "Security and recovery"],
            ["architecture/component-guide/platform-operations", "Deployment and operations"],
          ]),
        },
        {
          label: "Architecture (C4)",
          items: [
            ...slugs([
              ["architecture/at-a-glance", "At a glance"],
              ["architecture/c4/context", "Level 1 · Context"],
              ["architecture/c4/containers", "Level 2 · Containers"],
              ["architecture/c4/components", "Level 3 · Components"],
              ["architecture/c4/flows", "Runtime flows"],
              ["architecture/c4/deployment", "Deployment"],
              ["architecture/domain-model", "Domain model"],
              ["architecture/model-serving", "Model serving · Triton"],
              ["architecture/environments", "Deployment environments"],
              ["architecture/aws-deployment-comparison", "AWS deployment comparison"],
              ["ml/drift-retraining-drill", "Drift and retraining evidence"],
              ["architecture/authn-authz", "Authentication and authorization"],
              ["architecture/model-bundling-pipeline", "Model bundling pipeline"],
            ]),
            {
              label: "Full reference",
              collapsed: true,
              items: slugs([
                ["architecture/reference/c4-guide", "How the C4 model is built"],
                ["architecture/reference/overview", "1 · Overview"],
                ["architecture/reference/context-and-containers", "2 · Context and containers"],
                ["architecture/reference/components", "3 · Components"],
                ["architecture/reference/runtime-sequences", "4 · Runtime sequences"],
                ["architecture/reference/data-flow", "5 · Data flow"],
                ["architecture/reference/deployment", "6 · Deployment"],
                ["architecture/reference/findings", "7 · Findings"],
                ["architecture/system-overview-summary", "Short summary (superseded)"],
              ]),
            },
          ],
        },
        {
          label: "Decisions (ADRs)",
          collapsed: true,
          items: slugs([
            ["decisions/index", "About ADRs"],
            ["decisions/0001-clickhouse-data-warehouse", "0001 · ClickHouse warehouse"],
            ["decisions/0002-event-driven-kafka", "0002 · Event-driven with Kafka"],
            ["decisions/0003-feast-feature-store", "0003 · Feast feature store"],
            ["decisions/0004-kserve-bentoml-serving", "0004 · Historical KServe and BentoML"],
            ["decisions/0005-kubernetes", "0005 · Kubernetes"],
            ["decisions/0007-flink-stream-processing", "0007 · Flink"],
            ["decisions/0008-load-test-fixes", "0008 · Load-test fixes"],
            ["decisions/0009-training-and-promotion", "0009 · Training and promotion"],
            ["decisions/0010-knative-sequence-scoring", "0010 · Knative scoring sequence"],
            ["decisions/0011-monorepo-layout", "0011 · Monorepo layout"],
            ["decisions/0012-keycloak-and-bff-portals", "0012 · Keycloak and portals"],
            ["decisions/0013-role-based-visibility", "0013 · Role-based visibility"],
            ["decisions/0014-personal-data-and-opaque-ids", "0014 · Personal data and opaque ids"],
            ["decisions/0015-services-layout", "0015 · Service boundaries"],
            ["decisions/0016-training-data-lineage", "0016 · Training lineage"],
            ["decisions/0017-platform-foundation-layout", "0017 · Platform foundation"],
            ["decisions/0018-triton-model-serving", "0018 · Triton model serving"],
            ["decisions/0019-cdc-event-source", "0019 · CDC event source"],
            ["decisions/0020-deployment-targets", "0020 · Deployment targets"],
            ["decisions/0021-environments", "0021 · Environments"],
            ["decisions/0022-key-certificate-management", "0022 · Keys and certificates"],
            ["decisions/0023-model-monitoring", "0023 · Model monitoring"],
            ["decisions/0024-bureau-segment-and-input-coverage-rules"],
            ["decisions/0025-controlled-human-overrides"],
            ["decisions/0026-dual-key-promotion"],
            ["decisions/0027-applicant-erasure-by-crypto-shredding"],
            ["decisions/0029-scale-kafka-consumers-on-lag"],
          ]),
        },
        {
          label: "Security and audit",
          collapsed: true,
          items: slugs([
            ["security/authn-authz", "Sign-in and permissions"],
            ["security/threat-model", "Threat model"],
            ["security/e9-security-baseline", "API security baseline"],
            ["security/e11-identity-access", "Identity and access"],
            ["security/e12-portals", "Portals"],
            ["security/e13-audit-trail", "Audit trail"],
            ["security/e14-explainability", "Explainability"],
          ]),
        },
        {
          label: "Machine learning",
          collapsed: true,
          items: [
            { label: "Technical report", slug: "report", badge: { text: "draft", variant: "caution" } },
            ...slugs([
              ["ml/data-definition", "Data definition"],
              ["ml/modeling-references", "Modeling references"],
              ["delivery/e2-feature-catalog", "Feature catalog and parity"],
              ["delivery/e3-readiness", "Exactly-once readiness"],
              ["delivery/e7-model-lineage", "Model lineage"],
              ["delivery/e5-decision-delivery", "Decision delivery"],
              ["delivery/e6-governed-model", "Fair, governed model"],
              ["delivery/feature-governance-plan", "Feature governance plan"],
            ]),
          ],
        },
        {
          label: "Delivery",
          collapsed: true,
          items: slugs([
            ["delivery/business-outcomes", "Business outcomes"],
            ["delivery/business-constraints", "Business constraints"],
            ["delivery/epics", "Epics"],
            ["delivery/delivery-reconciliation", "Delivery evidence reconciliation"],
            ["delivery/handoff-index", "Handoff packages"],
          ]),
        },
        {
          label: "Operations",
          collapsed: true,
          items: slugs([
            ["ops/e15-resilience-failover", "Resilience and failover"],
            ["ops/e16-uat-release", "UAT and release"],
            ["ops/release-checklist", "Release checklist"],
            ["ops/uat-signoff-template", "UAT sign-off template"],
            ["ops/runbooks", "Runbooks"],
            ["ops/runbook-db-failover", "Runbook · Database failover"],
            ["ops/runbook-dlq-redrive", "Runbook · Dead-letter redrive"],
            ["ops/runbook-kafka-broker-lost", "Runbook · Kafka broker lost"],
            ["ops/runbook-keycloak-down", "Runbook · Keycloak down"],
            ["ops/runbook-scoring-down", "Runbook · Scoring down"],
            ["ops/test-environment-runbook", "Test environment"],
            ["ops/aws-emulator-compatibility", "AWS Emulator limits"],
            ["ops/loadtest-2026-11-27-full-flow", "Load test · baseline"],
            ["ops/loadtest-2026-11-28-after-fixes", "Load test · after fixes"],
            ["ops/loadtest-2026-11-29-150", "Load test · capacity follow-up"],
          ]),
        },
        { label: "References", slug: "references" },
      ],
    }),
    mermaid(),
    zoomViewer(),
  ],
});
