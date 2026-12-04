from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.future import select

from domain.entities.loan_application import LoanApplication
from domain.interfaces.loan_repository import LoanRepository
from infrastructure.persistence.models.sqlalchemy_models import LoanApplication as DbLoanApplication

class PostgresLoanRepository(LoanRepository):
    """
    Infrastructure implementation of the Domain Repository.
    Bridges the gap between pure Domain Entities and SQLAlchemy Models.
    """
    
    def __init__(self, session: AsyncSession, *, insert_only: bool = False):
        self.session = session
        self.insert_only = insert_only

    async def save(self, application: LoanApplication) -> None:
        """
        Converts Domain Entity -> DB Model and saves it.
        """
        db_model = None
        if not self.insert_only:
            existing_stmt = select(DbLoanApplication).where(DbLoanApplication.sk_id_curr == application.sk_id_curr)
            result = await self.session.execute(existing_stmt)
            db_model = result.scalar_one_or_none()

        # Flatten details: promote nested document_ids dict to top-level keys
        # e.g. {"document_ids": {"document_id_2": "doc_abc"}} 
        #   -> {"document_id_2": "doc_abc", ...}
        flat_details = dict(application.details or {})
        doc_ids = flat_details.pop('document_ids', None)
        if isinstance(doc_ids, dict):
            flat_details.update(doc_ids)
        
        # Get valid DB column names for filtering
        valid_columns = {c.key for c in DbLoanApplication.__table__.columns}
        
        if db_model:
            # Update existing — update fields from details
            for key, value in flat_details.items():
                if key in valid_columns and key != 'sk_id_curr' and value is not None:
                    setattr(db_model, key, value)
        else:
            # Create new from entity
            db_kwargs = {
                'sk_id_curr': application.sk_id_curr,
                'amt_credit': application.amt_credit,
                'amt_income_total': application.amt_income_total,
            }
            # Add any additional details that match valid DB columns
            for key, value in flat_details.items():
                if key in valid_columns and key not in db_kwargs and value is not None:
                    db_kwargs[key] = value
            
            db_model = DbLoanApplication(**db_kwargs)
            self.session.add(db_model)
            
        if self.insert_only:
            # The intake endpoint commits the application and its replay record together.
            await self.session.flush()
        else:
            await self.session.commit()
