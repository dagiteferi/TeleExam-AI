from __future__ import annotations

from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, Field


class UserUpsertRequest(BaseModel):
    telegram_id: int
    telegram_username: str | None = None
    first_name: str | None = None
    last_name: str | None = None
    ref_code: UUID | None = None
    # The code of the promo link the user started from; a new user gets its offer
    promo_code: str | None = Field(default=None, max_length=32)
    department_id: UUID | None = None



class DualDepartmentRequest(BaseModel):
    department_id: UUID


class ActiveDepartmentRequest(BaseModel):
    department_id: UUID


class UserResponse(BaseModel):
    user_id: UUID
    telegram_id: int
    invite_code: UUID
    invite_count: int
    is_pro: bool
    is_full_access: bool = False
    plan_expiry: datetime | None = None
    department_id: UUID | None = None
    department_name: str | None = None
    secondary_department_id: UUID | None = None
    secondary_department_name: str | None = None
    secondary_department_unlocked: bool = False
    # True when the second department is usable (PRO + approved dual fee, or full access)
    has_dual_access: bool = False
    # True when every Most Repeated topic is open (PRO + approved add-on, or full access)
    most_repeated_unlocked: bool = False
    # Set while the user may buy their promo link's offer: PRO + Most Repeated for this price
    promo_offer_price_birr: int | None = None
    # Department currently being studied (the main one unless switched)
    active_department_id: UUID | None = None
    active_department_name: str | None = None
    # Admin-granted: the bot sends this user unprotected messages (screenshots/recording allowed)
    can_record: bool = False
