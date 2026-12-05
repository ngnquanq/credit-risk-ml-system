# Engineering the credit-risk platform

This series explains how we built a credit decisioning system, why we chose its boundaries and what the evidence says about those choices. Follow it in order from intake to operations, or jump to the engineering decision you want to understand.

| Chapter | Design question |
| --- | --- |
| [1. From score to decision](02-score-to-decision.md) | What makes an application decision complete, and where do we record it? |
| [2. Streaming features](03-streaming-features.md) | Why start from database CDC and wait for feature readiness? |
| [3. Training and serving](04-model-training-and-serving.md) | How do we change features without breaking the model currently in service? |
| [4. Drift and incident response](05-drift-and-incident-response.md) | When should the team investigate, fix the pipeline, or train a candidate? |
| [5. Security and recovery](06-security-and-recovery.md) | How do we protect identity data and verify that a restore respects erasure? |
| [6. Reporting and business impact](07-reporting-and-business-impact.md) | How do we turn recorded decisions into evidence a stakeholder can act on? |
| [7. Two AWS deployment designs](01-two-ways-to-run-a-credit-risk-platform-on-aws.md) | Which components do we operate ourselves, and what changes with managed services? |

Use the [codebase guide](../architecture/codebase-guide.md) for the complete source map. The [reviewer's guide](../03-handoff/reviewer-guide.md) gives instructors a shorter route through the architecture, implementation and release evidence. The [guided lab](../learn/first-lab.md) lets you follow an application yourself.
