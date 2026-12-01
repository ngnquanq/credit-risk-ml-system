# Business Constraints & Pre-Screening Rules

## Overview
This document defines the hard rejection criteria that automatically decline loan applications before ML scoring, ensuring regulatory compliance and optimizing system resources.

### Status
Not implemented. These rules are the scope of epic **[E10](../02-product/epics.md#e10-pre-screening-business-rules) Pre-screening rules** ([epics](../02-product/epics.md)). Thresholds below are proposals to be confirmed by credit policy.

### Starting points from the business
- Requested credit should not exceed 2 x annual income.
- The applicant must provide at least one reachable contact channel.

## 🚫 Immediate Rejection Rules

### 1. Age Requirements
- **Field:** `DAYS_BIRTH`
- **Rule:** Age < 18 or Age > 75 years
- **Rationale:** Regulatory compliance - cannot lend to minors or high-risk elderly customers

### 2. Income Requirements
- **Field:** `AMT_INCOME_TOTAL`
- **Rule:** Below minimum threshold (e.g., < $15,000/year)
- **Rationale:** Insufficient income to support loan repayment

- **Field:** `AMT_CREDIT/AMT_INCOME_TOTAL` 
- **Rule:** Debt-to-income ratio > 40-50%
- **Rationale:** Excessive debt burden relative to income (expands on your 2*Income rule)

- **Field:** `AMT_ANNUITY/AMT_INCOME_TOTAL`
- **Rule:** Monthly payment > 30% of monthly income
- **Rationale:** Loan payment would create financial hardship

### 3. Employment Status
- **Field:** `NAME_INCOME_TYPE`
- **Rule:** "Unemployed" or "Student" (without co-signer)
- **Rationale:** Unstable income source

- **Field:** `DAYS_EMPLOYED`
- **Rule:** Unemployed (in the Kaggle convention `DAYS_EMPLOYED = 365243`; employed applicants have negative values)
- **Rationale:** No current employment verification

### 4. Contact Information Requirements
- **Fields:** `FLAG_MOBIL` AND `FLAG_PHONE`
- **Rule:** Both = 0 (no mobile AND no phone)
- **Rationale:** No way to contact customer for collections/communication (relates to your "Customer must provide" requirement)

### 5. External Credit Scores
- **Fields:** `EXT_SOURCE_1`, `EXT_SOURCE_2`, `EXT_SOURCE_3`
- **Rule:** All scores below critical threshold (e.g., < 0.3)
- **Rationale:** Bureau data indicates severe credit issues

### 6. High-Risk Asset Indicators
- **Fields:** `CNT_CHILDREN` vs `AMT_INCOME_TOTAL`
- **Rule:** Too many dependents relative to income capacity
- **Rationale:** Limited disposable income after family expenses

- **Fields:** `FLAG_OWN_CAR` AND `FLAG_OWN_REALTY`
- **Rule:** Both = 0 (no car AND no property)
- **Rationale:** No assets available for collateral or stability indication

## 🏗️ Architecture Integration

### Pre-Screening Service Component
A **Business Rules Engine** should be implemented before ML Scoring:

```
API Service → Business Rules Engine → {
  ✅ Pass → ML Scoring Service
  ❌ Fail → Immediate Rejection Response
}
```

### Implementation Benefits
- **Performance:** Faster response times - no ML inference needed for obvious rejections
- **Cost Optimization:** Reduce ML API calls by approximately 20-30%
- **Compliance:** Enforce regulatory requirements consistently across all applications
- **Resource Management:** Reserve computational resources for viable loan candidates

## Configuration Management
- Rules should be externally configurable (environment variables, config files)
- Thresholds should be adjustable based on business policy changes
- All rejections should be logged with specific rule violations for audit trails

## Monitoring & Analytics
- Track rejection rates by rule type
- Monitor false negative rates (good customers rejected by rules)
- A/B test rule threshold adjustments
- Generate business intelligence reports on rejection patterns
## E10 lab acceptance scenarios

Use synthetic fixtures to define how a future screening result would be represented. These scenarios do not activate a policy or change the live decision flow.

| Synthetic case | Expected handling | Evidence |
|---|---|---|
| Required field or document omitted | Ask the applicant to complete intake | Field-specific validation feedback |
| Complete intake and a bureau dependency is unavailable | Leave eligibility unresolved and use the existing retry or manual review path | Dependency reason and no adverse decision from the outage |
| Complete intake and a proposed threshold would match | Record the proposed rule ID and version in a shadow evaluation result | Existing decision remains authoritative |
| Complete intake and no approved hard rule applies | Continue to the model | Separate screening outcome and model outcome |

Before enabling any hard rule, record the credit policy approval, exact units and comparison boundaries, treatment of missing data, applicable cohort, and applicant-facing reason. Compare the proposed rule in shadow mode against the existing process, including affected volume, manual-review impact and group-level outcomes. The candidate must preserve separate audit evidence for rule-based and model-based decisions.
