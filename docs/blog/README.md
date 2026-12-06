# Engineering the credit-risk platform

This series explains how we built a credit decisioning system, why we chose its boundaries and what the evidence says about those choices. Follow it in order from intake to operations, or jump to the engineering decision you want to understand.

| Chapter | Design question |
| --- | --- |
| [1. Architecture, lab scope and decision flow](02-score-to-decision.md) | What makes an application decision complete, and where do we record it? |
| [2. Streaming features](03-streaming-features.md) | Why start from database CDC and wait for feature readiness? |
| [3. Training and serving](04-model-training-and-serving.md) | How do we change features without breaking the model currently in service? |
| [4. Reporting and business impact](07-reporting-and-business-impact.md) | What can decision records tell us about the portfolio? |
| [5. Testing, drift and incidents](05-drift-and-incident-response.md) | How do we find bottlenecks and decide when to retrain? |
| [6. Security and recovery](06-security-and-recovery.md) | How do we protect identity data and verify erasure after restore? |
| [7. Two AWS deployment designs](01-two-ways-to-run-a-credit-risk-platform-on-aws.md) | What changes when AWS operates the infrastructure? |

[Codebase guide](../architecture/codebase-guide.md) · [Verification ledger](02-score-to-decision.md#verification-ledger) · [Architecture decisions](../adr/README.md)
