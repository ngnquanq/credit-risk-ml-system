from domain.entities.loan_application import LoanApplication, ApplicationStatus
from domain.interfaces.loan_repository import LoanRepository
from workflows.dtos import SubmitLoanInput, SubmitLoanOutput
from loguru import logger
from opentelemetry import trace

from observability.tracing import application_context

tracer = trace.get_tracer("api-service")

class SubmitLoanWorkflow:
    def __init__(self, loan_repo: LoanRepository):
        self.loan_repo = loan_repo

    async def execute(self, input_data: SubmitLoanInput, ownership: dict | None = None) -> SubmitLoanOutput:
        """``ownership`` (channel, created_by_sub, applicant_sub, branch_id) comes from the verified caller, never the body."""
        # 1. Create Domain Entity
        application = LoanApplication(
            sk_id_curr=input_data.sk_id_curr,
            amt_credit=input_data.amt_credit,
            amt_income_total=input_data.amt_income_total,
            amt_goods_price=input_data.amt_goods_price,
            # Pass all fields for persistence
            details={**input_data.model_dump(), **(ownership or {})}
        )
        
        # The intake span opens the application's trace; the consumers, scoring and the decision recorder join it by the same key.
        with tracer.start_as_current_span("application.submit", context=application_context(application.sk_id_curr)) as span:
            span.set_attribute("application.channel", str((ownership or {}).get("channel", "")))
            logger.info("Application received", event="application.received", sk_id_curr=application.sk_id_curr)

            # 2. Persist Initial State
            application.status = ApplicationStatus.SUBMITTED
            await self.loan_repo.save(application)

        # Debezium publishes the committed row. It is the only application-event source.
        return SubmitLoanOutput(
            application_id=application.sk_id_curr,
            status=application.status.value,
            is_approved=None, # Decision pending
            risk_score=None
        )
