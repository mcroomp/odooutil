"""Odoo 19.4 exceptions to the canonical Odoo 20.0 native projections."""

from collections.abc import Mapping
from types import MappingProxyType
from typing import Literal, Required, TypedDict

from pydantic import ConfigDict, with_config

from .v20_0 import (
    MODELS as _CURRENT_MODELS,
)
from .v20_0 import (
    RawAccount as RawAccount,
)
from .v20_0 import (
    RawAnalyticAccount as RawAnalyticAccount,
)
from .v20_0 import (
    RawAnalyticApplicability as RawAnalyticApplicability,
)
from .v20_0 import (
    RawAnalyticBudget as RawAnalyticBudget,
)
from .v20_0 import (
    RawAnalyticLine as RawAnalyticLine,
)
from .v20_0 import (
    RawAnalyticPlan as RawAnalyticPlan,
)
from .v20_0 import (
    RawAsset as RawAsset,
)
from .v20_0 import (
    RawAttachment as RawAttachment,
)
from .v20_0 import (
    RawBankStatement as RawBankStatement,
)
from .v20_0 import (
    RawBankStatementLine as RawBankStatementLine,
)
from .v20_0 import (
    RawBudgetLine as RawBudgetLine,
)
from .v20_0 import (
    RawCompany as RawCompany,
)
from .v20_0 import (
    RawJournal as RawJournal,
)
from .v20_0 import (
    RawMoveLine as RawMoveLine,
)
from .v20_0 import (
    RawPartialReconcile as RawPartialReconcile,
)
from .v20_0 import (
    RawPartner as RawPartner,
)
from .v20_0 import (
    RawPartnerCategory as RawPartnerCategory,
)
from .v20_0 import (
    RawPayment as RawPayment,
)
from .v20_0 import (
    RawProduct as RawProduct,
)
from .v20_0 import (
    RawTax as RawTax,
)
from .v20_0 import (
    Relation as Relation,
)

ODOO_VERSION = "19.4"


@with_config(ConfigDict(strict=True, extra="allow"))
class RawMove(TypedDict, total=False):
    """account.move; asset_id references account.asset."""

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
    asset_id: Relation
    asset_move_type: str | Literal[False]
    write_date: str | Literal[False]
    deferred_move_ids: list[int]
    deferred_original_move_ids: list[int]
    line_ids: list[int]
    statement_line_id: Relation


MODELS: Mapping[str, type[object]] = MappingProxyType({**_CURRENT_MODELS, "account.move": RawMove})
