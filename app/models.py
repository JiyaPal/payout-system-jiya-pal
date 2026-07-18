"""Plain dataclasses mirroring the DB rows. Kept deliberately thin --
all business rules live in services.py, not here."""

from dataclasses import dataclass
from typing import Optional


@dataclass
class User:
    id: str
    name: str
    created_at: str


@dataclass
class Brand:
    id: str
    name: str


@dataclass
class Sale:
    id: str
    user_id: str
    brand_id: str
    earning: float
    status: str            # pending | approved | rejected
    advance_status: str    # none | transferred
    advance_amount: float
    reconciled: int
    created_at: str
    reconciled_at: Optional[str]


@dataclass
class LedgerEntry:
    id: str
    user_id: str
    sale_id: Optional[str]
    payout_id: Optional[str]
    entry_type: str
    amount: float
    description: str
    created_at: str


@dataclass
class Payout:
    id: str
    user_id: str
    amount: float
    status: str  # initiated | completed | failed | cancelled | rejected
    created_at: str
    updated_at: str
