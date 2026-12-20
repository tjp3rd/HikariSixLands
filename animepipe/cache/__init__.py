"""cache: stdlib sha256 content-addressed DAG cache, StageReceipt helpers, and portable bundles."""

from animepipe.cache.bundle import (
    BUNDLE_FORMAT,
    BUNDLE_VERSION,
    CacheBundleError,
    CacheVerifyReport,
    export_cache_bundle,
    import_cache_bundle,
    verify_cache_integrity,
)
from animepipe.cache.dag_cache import (
    build_receipt,
    compute_input_hash,
    contract_input_hash,
    hash_bytes,
    hash_file,
    load_receipt,
    lookup_cache,
    receipt_path_for,
    write_receipt,
)

__all__ = [
    "BUNDLE_FORMAT",
    "BUNDLE_VERSION",
    "CacheBundleError",
    "CacheVerifyReport",
    "build_receipt",
    "compute_input_hash",
    "contract_input_hash",
    "export_cache_bundle",
    "hash_bytes",
    "hash_file",
    "import_cache_bundle",
    "load_receipt",
    "lookup_cache",
    "receipt_path_for",
    "verify_cache_integrity",
    "write_receipt",
]
