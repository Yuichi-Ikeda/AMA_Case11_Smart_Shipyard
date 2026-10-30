"""Data seeding job (component C23, Specification/08-infrastructure.md §3.11).

The job runs inside the tower or the enclave virtual network, where Cosmos DB, Azure SQL and the enclave storage are
reachable only through their private endpoints (SEC-10). ``python -m shipyard_seed`` runs the steps of ``SEED_TARGET``.
"""
