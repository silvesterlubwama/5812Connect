"""Shipments package — combined router.

Split from a single 2700-line file into logical submodules while preserving
all /api/shipments/* and /api/public/shipments/* routes exactly.
"""
from fastapi import APIRouter

from . import core, items, pallets, public, airport, pdfs, invoices, similar, exports

router = APIRouter()
router.include_router(core.router)
router.include_router(items.router)
# similar-item consolidation must be registered before nothing in particular,
# its paths are distinct from the item CRUD routes.
router.include_router(similar.router)
router.include_router(pallets.router)
router.include_router(public.router)
router.include_router(airport.router)
router.include_router(pdfs.router)
router.include_router(invoices.router)
router.include_router(exports.router)

__all__ = ["router"]
