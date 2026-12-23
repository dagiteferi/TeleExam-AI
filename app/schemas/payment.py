from pydantic import BaseModel, ConfigDict
from uuid import UUID
from datetime import datetime
from typing import Optional

class BankAccountBase(BaseModel):
    bank_name: str
    account_name: str
    account_number: str
    is_active: bool = True

class BankAccountCreate(BankAccountBase):
    pass

class BankAccountUpdate(BaseModel):
    bank_name: Optional[str] = None
    account_name: Optional[str] = None
    account_number: Optional[str] = None
    is_active: Optional[bool] = None

class BankAccountResponse(BankAccountBase):
    id: UUID
    created_at: datetime
    updated_at: datetime
    
    model_config = ConfigDict(from_attributes=True)

class PaymentRequestResponse(BaseModel):
    id: UUID
    user_id: UUID
    screenshot_url: str
    status: str
    rejection_reason: Optional[str] = None
    kind: str = "pro"  # "pro", "dual_department", "most_repeated" (add-on) or "promo_offer" (PRO + Most Repeated)
    target_department_id: Optional[UUID] = None
    # Filled in for the admin list so a dual payment is easy to tell apart
    target_department_name: Optional[str] = None
    amount_birr: Optional[int] = None
    admin_id: Optional[UUID] = None
    # Admin list only: how many times the user tried to upload again while this was pending
    blocked_attempts: int = 0
    created_at: datetime
    updated_at: datetime

    model_config = ConfigDict(from_attributes=True)


class PaymentCheckRequest(BaseModel):
    kind: str = "pro"


class PaymentCheckResponse(BaseModel):
    """
    Answer to "may this user upload a receipt now?", asked by the bot before it requests a photo.
    status: ok | pending_exists | limit_reached | not_allowed
    """
    status: str
    message: Optional[str] = None
    pending: Optional[PaymentRequestResponse] = None


class PaymentEventResponse(BaseModel):
    id: UUID
    request_id: Optional[UUID] = None
    user_id: UUID
    action: str
    kind: str
    actor: str
    detail: Optional[str] = None
    created_at: datetime

    model_config = ConfigDict(from_attributes=True)
