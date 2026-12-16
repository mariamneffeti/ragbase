from __future__ import annotations

import argparse
import asyncio
import json
import sys

from app.core.config import settings
from app.repositories.documents import DocumentRepository, DocumentRegistryError
from app.services.vector_store import VectorStoreError, VectorStoreService
from app.tasks.reconciliation import (
    DocumentReconciliationService,
    ReconciliationError,
)


async def _run(args: argparse.Namespace) -> int:
    repository = DocumentRepository(settings.DOCUMENT_DB_PATH)
    await repository.initialize()
    try:
        vector_store = VectorStoreService(tenant_id=args.tenant_id)
        service = DocumentReconciliationService(repository, vector_store)
        result = await service.reconcile_tenant(
            args.tenant_id, dry_run=args.dry_run
        )
    except (ReconciliationError, VectorStoreError, DocumentRegistryError) as exc:
        print(f"Reconciliation failed: {exc}", file=sys.stderr)
        return 2

    print(json.dumps(result, indent=2, default=str))
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Reconcile the document registry against Pinecone vectors."
    )
    parser.add_argument("--tenant-id", required=True, help="Tenant namespace to reconcile.")
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Report orphaned/missing documents without changing data.",
    )
    args = parser.parse_args(argv)
    return asyncio.run(_run(args))


if __name__ == "__main__":
    raise SystemExit(main())
