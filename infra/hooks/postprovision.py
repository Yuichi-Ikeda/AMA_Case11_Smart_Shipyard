"""azd postprovision hook (Specification/08-infrastructure.md §10.2, DATA-01).

Idempotent and re-runnable (``azd hooks run postprovision``):

1. Cosmos DB: ``store.reseed()`` of the operational containers with ``data/seed``.
2. Enclave storage: ``data/enclave/<container>/<blob>`` (``work-type-map.json`` -> ``reference/``), overwritten.
3. AI Search: create or update the index ``shipyard-knowledge`` and merge-or-upload the knowledge documents.
4. SQL ledger: temporary firewall rule, ``data/sql/001_ledger.sql``, database user and grants of ``id-commit-api``.
5. ``ENTRA_MODE=existing``: the administrator checklist of 08 §6.
6. Summary.

Steps 1-3 retry on HTTP 403 for up to 10 minutes while data-plane role assignments propagate; step 4 retries the
connection while the firewall rule takes effect. A failed step does not stop the others; the hook then exits 1.
"""

from __future__ import annotations

import ipaddress
import os
import sys
import time
from collections.abc import Callable, Mapping
from typing import Any

import hooklib
from hooklib import HookError, log

SQL_API_VERSION = "2023-08-01"
PUBLIC_IP_URL = "https://api.ipify.org"
REQUIRED_OUTPUTS: tuple[str, ...] = (
    "AZURE_SUBSCRIPTION_ID",
    "AZURE_TENANT_ID",
    "AZURE_TOWER_RESOURCE_GROUP",
    "COSMOS_ENDPOINT",
    "COSMOS_DATABASE",
    "ENCLAVE_BLOB_ENDPOINT",
    "SEARCH_ENDPOINT",
    "SQL_SERVER",
    "SQL_SERVER_NAME",
    "SQL_DATABASE",
    "COMMIT_API_CLIENT_ID",
    "COMMIT_API_IDENTITY_NAME",
)


# ---------------------------------------------------------------------------------------------------------------------
# 1. Cosmos DB
# ---------------------------------------------------------------------------------------------------------------------


def seed_cosmos(env: Mapping[str, str], credential: Any, store_factory: Callable[[], Any] | None = None) -> str:
    hooklib.use_shared_code()
    from shipyard_common import store

    cosmos = (
        store_factory()
        if store_factory
        else store.CosmosStore(env["COSMOS_ENDPOINT"], env["COSMOS_DATABASE"], token_credential=credential)
    )
    counts = store.reseed(cosmos, hooklib.SEED_DIR)
    return (
        f"{sum(counts.values())} documents in {len(counts)} operational containers of {env['COSMOS_DATABASE']} "
        "(baseline restored)"
    )


# ---------------------------------------------------------------------------------------------------------------------
# 2. Enclave storage
# ---------------------------------------------------------------------------------------------------------------------


def upload_enclave_documents(env: Mapping[str, str], credential: Any, service: Any = None) -> str:
    from azure.storage.blob import ContentSettings

    targets = hooklib.enclave_blob_targets()
    if service is None:
        from azure.storage.blob import BlobServiceClient

        service = BlobServiceClient(env["ENCLAVE_BLOB_ENDPOINT"], credential=credential)
    for target in targets:
        blob = service.get_blob_client(target.container, target.blob)
        with target.path.open("rb") as data:
            blob.upload_blob(data, overwrite=True, content_settings=ContentSettings(content_type=target.content_type))
    containers = sorted({target.container for target in targets})
    return f"{len(targets)} files uploaded to {', '.join(containers)} (overwrite)"


# ---------------------------------------------------------------------------------------------------------------------
# 3. AI Search
# ---------------------------------------------------------------------------------------------------------------------


def load_knowledge_index(
    env: Mapping[str, str], credential: Any, index_client: Any = None, search_client: Any = None
) -> str:
    name = (env.get("SEARCH_INDEX") or hooklib.SEARCH_INDEX_NAME).strip()
    documents = hooklib.knowledge_documents()
    if index_client is None:
        from azure.search.documents.indexes import SearchIndexClient

        index_client = SearchIndexClient(env["SEARCH_ENDPOINT"], credential)
    if search_client is None:
        from azure.search.documents import SearchClient

        search_client = SearchClient(env["SEARCH_ENDPOINT"], name, credential)
    index_client.create_or_update_index(hooklib.knowledge_index_definition(name))
    results = search_client.merge_or_upload_documents(documents)
    failed = [str(getattr(result, "key", "?")) for result in results if not getattr(result, "succeeded", False)]
    if failed:
        raise HookError(f"{len(failed)} knowledge documents were not indexed: {', '.join(failed)}")
    return f"index {name} (semantic configuration default): {len(documents)} documents merged or uploaded"


# ---------------------------------------------------------------------------------------------------------------------
# 4. SQL ledger
# ---------------------------------------------------------------------------------------------------------------------


def detect_public_ip(get: Callable[..., Any] | None = None) -> str | None:
    """The deployer's public IPv4 address, or None (the IP reported by Azure SQL error 40615 is used then)."""
    try:
        if get is None:
            import httpx

            get = httpx.get
        response = get(PUBLIC_IP_URL, timeout=15.0)
        response.raise_for_status()
        return str(ipaddress.IPv4Address(response.text.strip()))
    except Exception as error:
        log("sql firewall", f"WARNING cannot detect the public IP via {PUBLIC_IP_URL} ({hooklib.short_error(error)})")
        return None


class FirewallRules:
    """Temporary SQL server firewall rules ``azd-hook-<ip>``; ``remove_all`` runs in ``finally``."""

    def __init__(self, arm: Any, subscription_id: str, resource_group: str, server_name: str) -> None:
        self._arm = arm
        self._server = server_name
        self._base = (
            f"/subscriptions/{subscription_id}/resourceGroups/{resource_group}"
            f"/providers/Microsoft.Sql/servers/{server_name}/firewallRules"
        )
        self._params = {"api-version": SQL_API_VERSION}
        self.rules: dict[str, str] = {}

    def add(self, ip: str) -> str:
        name = hooklib.firewall_rule_name(ip)
        response = self._arm.request(
            "PUT",
            f"{self._base}/{name}",
            params=self._params,
            body={"properties": {"startIpAddress": ip, "endIpAddress": ip}},
            expected=(200, 201, 202),
        )
        self._arm.wait_for_operation(response)
        self.rules[ip] = name
        log("sql firewall", f"temporary rule {name} added for {ip}")
        return name

    def remove_all(self) -> bool:
        removed_all = True
        for ip, name in list(self.rules.items()):
            try:
                response = self._arm.request(
                    "DELETE", f"{self._base}/{name}", params=self._params, expected=(200, 202, 204)
                )
                self._arm.wait_for_operation(response)
            except Exception as error:
                removed_all = False
                log(
                    "sql firewall",
                    f"WARNING could not delete the temporary rule {name} ({hooklib.short_error(error)}). Delete it "
                    f"in the Azure portal: SQL server {self._server} > Security > Networking > Firewall rules.",
                )
                continue
            del self.rules[ip]
            log("sql firewall", f"temporary rule {name} deleted")
        return removed_all


def connect_sql(connection_string: str, credential: Any) -> Any:
    """``mssql_python.connect`` with an Entra token of the azd credential (``token_provider=``)."""
    try:
        import mssql_python
    except ImportError as error:
        raise HookError(hooklib.missing_packages_message(error)) from error
    return mssql_python.connect(connection_string, autocommit=True, timeout=30, token_provider=credential)


def _first_value(cursor: Any) -> Any:
    try:
        row = cursor.fetchone()
    except Exception:
        return None
    return row[0] if row else None


def setup_sql_ledger(
    env: Mapping[str, str],
    credential: Any,
    *,
    arm: Any = None,
    connect: Callable[[str, Any], Any] = connect_sql,
    public_ip: Callable[[], str | None] = detect_public_ip,
    sleep: Callable[[float], None] = time.sleep,
    clock: Callable[[], float] = time.monotonic,
) -> str:
    identity_name = hooklib.validate_identity_name(env["COMMIT_API_IDENTITY_NAME"].strip())
    sid = hooklib.sql_sid_literal(env["COMMIT_API_CLIENT_ID"].strip())
    batches = hooklib.split_sql_batches(hooklib.LEDGER_SQL_FILE.read_text(encoding="utf-8"))
    connection_string = hooklib.sql_connection_string(env["SQL_SERVER"].strip(), env["SQL_DATABASE"].strip())
    own_arm = arm is None
    if own_arm:
        arm = hooklib.RestClient(credential)
    rules = FirewallRules(
        arm, env["AZURE_SUBSCRIPTION_ID"].strip(), env["AZURE_TOWER_RESOURCE_GROUP"].strip(), env["SQL_SERVER_NAME"]
    )
    try:
        ip = public_ip()
        if ip:
            rules.add(ip)

        def open_connection() -> Any:
            try:
                return connect(connection_string, credential)
            except Exception as error:
                blocked = hooklib.blocked_client_ip(error)
                if blocked and blocked not in rules.rules:
                    rules.add(blocked)
                raise

        connection = hooklib.retry("sql ledger", open_connection, sleep=sleep, clock=clock)
        try:
            cursor = connection.cursor()
            for batch in batches:
                cursor.execute(batch, use_prepare=False)
            cursor.execute(hooklib.COMMIT_API_USER_SQL, identity_name, sid, use_prepare=False)
            user_action = _first_value(cursor) or "granted"
            cursor.execute(hooklib.LEDGER_STATUS_SQL, use_prepare=False)
            status = cursor.fetchone()
        finally:
            connection.close()
    finally:
        rules.remove_all()
        if own_arm:
            arm.close()
    if not status:
        raise HookError("ledger.ScheduleLedger does not exist after running data/sql/001_ledger.sql")
    return (
        f"data/sql/001_ledger.sql applied ({len(batches)} batches); ledger.ScheduleLedger {status[0]} with "
        f"{status[1]} rows; database user [{identity_name}] {user_action}, SELECT and INSERT granted"
    )


# ---------------------------------------------------------------------------------------------------------------------
# 5. ENTRA_MODE=existing checklist and 6. summary
# ---------------------------------------------------------------------------------------------------------------------


def entra_checklist(env: Mapping[str, str], defaults: Mapping[str, str]) -> str:
    if hooklib.setting("ENTRA_MODE", env, defaults) != "existing":
        return "ENTRA_MODE=create; applications, federated credential and app-role assignments were created"
    for line in hooklib.existing_mode_checklist(env):
        log("entra checklist", line)
    return "ENTRA_MODE=existing; an administrator must complete the steps above (08 §6) before the first sign-in"


def summary_lines(env: Mapping[str, str], defaults: Mapping[str, str], failed: list[str]) -> list[str]:
    principal_type = hooklib.setting("AZURE_PRINCIPAL_TYPE", env, defaults)
    entra_mode = hooklib.setting("ENTRA_MODE", env, defaults)
    lines = [
        f"UI_URL {env.get('UI_URL') or '<not set>'} (LLM_MODE={hooklib.setting('LLM_MODE', env, defaults)})",
        "next: `azd up` deploys the services now; after `azd provision` alone, run `azd deploy`",
        "then: open UI_URL, sign in and run the warm-up in the presenter panel",
        "deployer roles: " + "; ".join(hooklib.deployer_roles(principal_type, entra_mode)),
    ]
    if failed:
        lines.append(
            f"FAILED steps: {', '.join(failed)}. Fix the cause above, then re-run `azd hooks run postprovision` "
            "(idempotent)"
        )
    return lines


def run(env: Mapping[str, str], credential: Any = None) -> bool:
    defaults = hooklib.parameter_defaults()
    missing = hooklib.missing_settings(REQUIRED_OUTPUTS, env)
    if missing:
        log("postprovision", f"FAILED - missing azd environment values {', '.join(missing)}; run `azd provision`")
        return False
    if credential is None:
        try:
            credential = hooklib.azd_credential(env["AZURE_TENANT_ID"].strip())
        except HookError as error:
            log("credential", f"FAILED - {error}")
            return False

    def with_retry(step: str, action: Callable[[], str]) -> Callable[[], str]:
        return lambda: hooklib.retry(step, action)

    steps: list[tuple[str, Callable[[], str]]] = [
        ("cosmos seed", with_retry("cosmos seed", lambda: seed_cosmos(env, credential))),
        ("enclave storage", with_retry("enclave storage", lambda: upload_enclave_documents(env, credential))),
        ("search index", with_retry("search index", lambda: load_knowledge_index(env, credential))),
        ("sql ledger", lambda: setup_sql_ledger(env, credential)),
    ]
    failed = [name for name, action in steps if not hooklib.run_step(name, action)]
    hooklib.run_step("entra checklist", lambda: entra_checklist(env, defaults))
    for line in summary_lines(env, defaults, failed):
        log("summary", line)
    return not failed


def main() -> int:
    return 0 if run(os.environ) else 1


if __name__ == "__main__":
    sys.exit(main())
