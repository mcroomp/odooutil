"""Odoo 20.0 native projections with explicit asset-variant identities.

Unchanged projections reuse the 19.4 contracts. Journal entries have their own
contract because an asset variant is not an account.asset identity.
"""

from collections.abc import Mapping
from types import MappingProxyType
from typing import Literal, Required, TypedDict

from pydantic import ConfigDict, with_config

from .v19_4 import (
    MODELS as _PREVIOUS_MODELS,
)
from .v19_4 import (
    RawAccount as RawAccount,
)
from .v19_4 import (
    RawAnalyticAccount as RawAnalyticAccount,
)
from .v19_4 import (
    RawAnalyticApplicability as RawAnalyticApplicability,
)
from .v19_4 import (
    RawAnalyticBudget as RawAnalyticBudget,
)
from .v19_4 import (
    RawAnalyticLine as RawAnalyticLine,
)
from .v19_4 import (
    RawAnalyticPlan as RawAnalyticPlan,
)
from .v19_4 import (
    RawAsset as RawAsset,
)
from .v19_4 import (
    RawAttachment as RawAttachment,
)
from .v19_4 import (
    RawBankStatement as RawBankStatement,
)
from .v19_4 import (
    RawBankStatementLine as RawBankStatementLine,
)
from .v19_4 import (
    RawBudgetLine as RawBudgetLine,
)
from .v19_4 import (
    RawCompany as RawCompany,
)
from .v19_4 import (
    RawJournal as RawJournal,
)
from .v19_4 import (
    RawMoveLine as RawMoveLine,
)
from .v19_4 import (
    RawPartialReconcile as RawPartialReconcile,
)
from .v19_4 import (
    RawPartner as RawPartner,
)
from .v19_4 import (
    RawPartnerCategory as RawPartnerCategory,
)
from .v19_4 import (
    RawPayment as RawPayment,
)
from .v19_4 import (
    RawProduct as RawProduct,
)
from .v19_4 import (
    RawTax as RawTax,
)
from .v19_4 import (
    Relation as Relation,
)

ODOO_VERSION = "20.0"


@with_config(ConfigDict(strict=True, extra="allow"))
class RawMove(TypedDict, total=False):
    """account.move; asset_variant_id references account.asset.variant."""

    id: Required[int]
    name: str | Literal[False]
    ref: str | Literal[False]
    journal_id: Relation
    company_id: Relation
    partner_id: Relation
    currency_id: Relation
    date: str
    move_type: str
    state: str
    invoice_date: str | Literal[False]
    invoice_date_due: str | Literal[False]
    amount_untaxed_signed: float
    amount_tax_signed: float
    amount_total_signed: float
    amount_residual_signed: float
    payment_state: str
    auto_post: str | Literal[False]
    asset_variant_id: Relation
    asset_move_type: str | Literal[False]
    write_date: str | Literal[False]
    deferred_move_ids: list[int]
    deferred_original_move_ids: list[int]
    line_ids: list[int]
    statement_line_id: Relation


MODELS: Mapping[str, type[object]] = MappingProxyType({**_PREVIOUS_MODELS, "account.move": RawMove})
