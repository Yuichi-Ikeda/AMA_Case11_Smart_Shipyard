"""azd preprovision hook (Specification/08-infrastructure.md §10.2).

Validation only: the hook changes nothing except resource provider registration. It checks the Python version and
the azd environment, the ``ENTRA_MODE=existing`` values, registers the resource providers, verifies that the
configured models are available in the region (NFR-08), checks that no Azure Policy blocks the public IP of the
network-integrated Container Apps environments (SEC-10) and warns about soft-deleted resources of this environment.
"""

from __future__ import annotations

import os
import sys
import time
from collections.abc import Callable, Mapping
from typing import Any

import hooklib
from hooklib import HookError

PROVIDERS_API_VERSION = "2021-04-01"
COGNITIVE_API_VERSION = "2024-10-01"
FEATURES_API_VERSION = "2021-07-01"
POLICY_API_VERSION = "2023-04-01"
SOFT_DELETED_SOURCES: tuple[tuple[str, str, str], ...] = (
    ("Key Vault", "providers/Microsoft.KeyVault/deletedVaults", "2023-07-01"),
    ("Foundry (Cognitive Services) account", "providers/Microsoft.CognitiveServices/deletedAccounts", "2024-10-01"),
    ("API Management service", "providers/Microsoft.ApiManagement/deletedservices", "2024-05-01"),
)
REGISTRATION_TIMEOUT_SECONDS = 600.0
REGISTRATION_POLL_SECONDS = 10.0
MAX_ENVIRONMENT_NAME_LENGTH = 20


def check_python(version: tuple[int, ...] | None = None) -> str:
    current = tuple(sys.version_info[:3]) if version is None else version
    text = ".".join(str(part) for part in current)
    if current[:2] < (3, 12):
        raise HookError(
            f"Python 3.12 or later is required, found {text}. Install Python 3.12+ and make it the `python` "
            "(Windows: `py`) on PATH; azd uses it to run the hooks."
        )
    return f"Python {text}"


def check_environment(env: Mapping[str, str], defaults: Mapping[str, str]) -> str:
    """Required azd values (step 1) and the modes; ``AZURE_PRINCIPAL_ID`` is resolved later from the sign-in."""
    missing = hooklib.missing_settings(("AZURE_ENV_NAME", "AZURE_LOCATION", "AZURE_SUBSCRIPTION_ID"), env)
    if missing:
        raise HookError(
            f"missing azd environment values: {', '.join(missing)}. Run `azd env new <name>`, "
            "`azd env set AZURE_LOCATION <region>` and `azd env set AZURE_SUBSCRIPTION_ID <subscription-id>`."
        )
    name = env["AZURE_ENV_NAME"].strip()
    if len(name) > MAX_ENVIRONMENT_NAME_LENGTH:
        raise HookError(
            f"the environment name {name!r} has {len(name)} characters; main.bicep allows at most "
            f"{MAX_ENVIRONMENT_NAME_LENGTH}. Create a shorter environment with `azd env new <name>`."
        )
    if not hooklib.is_guid(env["AZURE_SUBSCRIPTION_ID"].strip()):
        raise HookError("AZURE_SUBSCRIPTION_ID must be a subscription ID (GUID)")
    choices = {"ENTRA_MODE": ("create", "existing"), "LLM_MODE": ("online", "offline")}
    for setting_name, allowed in choices.items():
        value = hooklib.setting(setting_name, env, defaults)
        if value not in allowed:
            raise HookError(
                f"{setting_name}={value!r} is not supported; use `azd env set {setting_name} <{'|'.join(allowed)}>`"
            )
    principal_type = hooklib.setting("AZURE_PRINCIPAL_TYPE", env, defaults)
    if principal_type not in ("User", "ServicePrincipal"):
        raise HookError(f"AZURE_PRINCIPAL_TYPE={principal_type!r} must be User or ServicePrincipal")
    entra_mode = hooklib.setting("ENTRA_MODE", env, defaults)
    llm_mode = hooklib.setting("LLM_MODE", env, defaults)
    return (
        f"environment {name}, location {env['AZURE_LOCATION']}, subscription {env['AZURE_SUBSCRIPTION_ID']}, "
        f"ENTRA_MODE={entra_mode}, LLM_MODE={llm_mode}"
    )


def check_existing_mode(env: Mapping[str, str], defaults: Mapping[str, str]) -> str:
    """Step 4: ``ENTRA_MODE=existing`` needs all ten ``EXISTING_*`` values (08 §6)."""
    if hooklib.setting("ENTRA_MODE", env, defaults) != "existing":
        return "ENTRA_MODE=create; the applications are created by main.bicep"
    missing = hooklib.missing_settings(hooklib.EXISTING_SETTINGS, env)
    if missing:
        raise HookError(
            "ENTRA_MODE=existing needs the applications prepared by an administrator (08 §6). Missing: "
            + ", ".join(missing)
            + ". Set each with `azd env set <NAME> <value>`."
        )
    invalid = [name for name in hooklib.EXISTING_CLIENT_ID_SETTINGS if not hooklib.is_guid(env[name].strip())]
    if invalid:
        raise HookError(f"these values must be application (client) IDs (GUIDs): {', '.join(invalid)}")
    return "ENTRA_MODE=existing; all ten EXISTING_* values are set"


def resolve_principal(env: Mapping[str, str], arm: hooklib.RestClient) -> str:
    """Step 1 (``AZURE_PRINCIPAL_ID``): azd resolves the deployer itself and does not store it in ``.env``."""
    claims = hooklib.token_claims(arm.access_token())
    principal = (env.get("AZURE_PRINCIPAL_ID") or "").strip() or str(claims.get("oid") or "")
    if not hooklib.is_guid(principal):
        raise HookError(
            "cannot determine the deployer object ID: AZURE_PRINCIPAL_ID is not set and the azd token has no "
            "'oid' claim. Run `azd auth login` (or `azd env set AZURE_PRINCIPAL_ID <object-id>`)."
        )
    kind = "ServicePrincipal" if claims.get("idtyp") == "app" else "User"
    source = "AZURE_PRINCIPAL_ID" if env.get("AZURE_PRINCIPAL_ID") else "azd sign-in"
    return f"{principal} ({kind}, from {source}) in tenant {claims.get('tid', '?')}"


def register_providers(
    arm: hooklib.RestClient,
    subscription_id: str,
    *,
    namespaces: tuple[str, ...] = hooklib.RESOURCE_PROVIDERS,
    sleep: Callable[[float], None] = time.sleep,
    clock: Callable[[], float] = time.monotonic,
) -> str:
    """Step 2: register the resource providers that are not registered and wait until they are."""
    params = {"api-version": PROVIDERS_API_VERSION}

    def state(namespace: str) -> str:
        provider = arm.get_json(f"/subscriptions/{subscription_id}/providers/{namespace}", params)
        return str(provider.get("registrationState", "")).lower()

    pending: list[str] = []
    for namespace in namespaces:
        current = state(namespace)
        if current == "registered":
            continue
        if current != "registering":
            arm.request(
                "POST",
                f"/subscriptions/{subscription_id}/providers/{namespace}/register",
                params=params,
                expected=(200,),
            )
        pending.append(namespace)
    registered_now = list(pending)
    deadline = clock() + REGISTRATION_TIMEOUT_SECONDS
    while pending:
        if clock() >= deadline:
            raise HookError(
                f"resource providers still registering after {REGISTRATION_TIMEOUT_SECONDS:.0f}s: "
                f"{', '.join(pending)}. Wait a few minutes and run `azd provision` again."
            )
        hooklib.log("resource providers", f"waiting for {', '.join(pending)}")
        sleep(REGISTRATION_POLL_SECONDS)
        pending = [namespace for namespace in pending if state(namespace) != "registered"]
    suffix = f" (newly registered: {', '.join(registered_now)})" if registered_now else ""
    return f"{len(namespaces)} registered{suffix}"


def check_model_availability(
    arm: hooklib.RestClient, subscription_id: str, location: str, requests: list[hooklib.ModelRequest]
) -> str:
    """Step 3 (NFR-08): the configured models exist in the region with the SKU; warn about insufficient quota."""
    base = f"/subscriptions/{subscription_id}/providers/Microsoft.CognitiveServices/locations/{location}"
    params = {"api-version": COGNITIVE_API_VERSION}
    catalog = arm.list_all(f"{base}/models", params)
    usages = arm.list_all(f"{base}/usages", params)
    errors, warnings = hooklib.check_models(requests, catalog, usages)
    if errors:
        raise HookError("; ".join(errors) + ". " + hooklib.model_fix_hint(catalog, location))
    for warning in warnings:
        hooklib.log("model quota", f"WARNING {warning}")
    deployments = ", ".join(f"{r.deployment} {r.name} {r.version} {r.capacity}K TPM" for r in requests)
    quota = f"; {len(warnings)} quota warning(s)" if warnings else "; quota sufficient"
    return f"{requests[0].sku} in {location}: {deployments}{quota}"


def check_public_ip_policy(arm: hooklib.RestClient, subscription_id: str) -> str:
    """Step 5: the Container Apps environments in the networks create a public IP for outbound traffic (08 §3.10).

    When an enforced Azure Policy adds IP tags to public IPs, creating that IP needs the subscription feature
    ``Microsoft.Network/AllowBringYourOwnPublicIpAddress`` (registration needs approval); without it the environment
    fails late in provisioning, so the hook fails first with the remedy.
    """
    feature_path = hooklib.feature_path(subscription_id)
    try:
        feature = arm.get_json(feature_path, {"api-version": FEATURES_API_VERSION})
        state = str((feature.get("properties") or {}).get("state") or "unknown")
    except HookError:
        state = "unknown"
    if state.lower() == "registered":
        return f"feature {hooklib.PUBLIC_IP_TAG_FEATURE} is registered"
    policy_base = f"/subscriptions/{subscription_id}/providers/Microsoft.Authorization"
    params = {"api-version": POLICY_API_VERSION}
    try:
        custom = arm.list_all(f"{policy_base}/policyDefinitions", {**params, "$filter": "policyType eq 'Custom'"})
        assignments = arm.list_all(f"{policy_base}/policyAssignments", {**params, "$filter": "atScope()"})
        policies = hooklib.public_ip_tag_policies(
            assignments, custom, lambda definition_id: arm.get_json(definition_id, params)
        )
    except HookError as error:
        hooklib.log(
            "public IP policy",
            f"WARNING cannot read the policy assignments ({hooklib.short_error(error)}); if a policy adds IP tags "
            f"to public IPs, the Container Apps environments need the feature {hooklib.PUBLIC_IP_TAG_FEATURE}",
        )
        return "not checked"
    if not policies:
        return "no Azure Policy adds IP tags to public IPs"
    found = "; ".join(f"'{policy.assignment}' ({policy.definition}: {policy.ip_tags})" for policy in policies)
    raise HookError(
        f"Azure Policy {found} adds IP tags to every public IP. The Container Apps environments in the tower and "
        "enclave networks create a public IP for outbound traffic, and a tagged public IP needs the subscription "
        f"feature {hooklib.PUBLIC_IP_TAG_FEATURE} (state: {state}; its registration needs approval). Register it "
        "(Azure portal > Subscriptions > Preview features, or `POST https://management.azure.com"
        f"{feature_path}/register?api-version={FEATURES_API_VERSION}`), wait until the state is Registered and run "
        "`azd provision` again, or ask the policy owner for an exemption (Specification/08-infrastructure.md §3.10)."
    )


def warn_soft_deleted(arm: hooklib.RestClient, subscription_id: str, environment_name: str, location: str) -> str:
    """Step 6: soft-deleted resources of this environment block re-provisioning with the same names."""
    found: list[str] = []
    for kind, path, api_version in SOFT_DELETED_SOURCES:
        try:
            items = arm.list_all(f"/subscriptions/{subscription_id}/{path}", {"api-version": api_version})
        except HookError as error:
            hooklib.log("soft-deleted resources", f"WARNING cannot list deleted {kind}s ({hooklib.short_error(error)})")
            continue
        for item in hooklib.soft_deleted_matches(items, environment_name, location):
            found.append(f"{hooklib.describe_deleted(kind, item)}, id {item.get('id', '?')}")
    for entry in found:
        hooklib.log("soft-deleted resources", f"WARNING {entry}")
    if not found:
        return "none for this environment"
    return (
        f"{len(found)} found. Provisioning fails with a name conflict until they are purged: purge them in the "
        "Azure portal (Key vaults > Manage deleted vaults; Foundry > Manage deleted resources; API Management "
        "soft-deleted services with the ARM DELETE of the listed id), or use a new environment name. "
        "Tear down with `azd down --purge` next time."
    )


def run(env: Mapping[str, str], arm: Any = None) -> bool:
    defaults = hooklib.parameter_defaults()
    steps: list[tuple[str, Callable[[], str]]] = [
        ("python", check_python),
        ("environment", lambda: check_environment(env, defaults)),
        ("entra mode", lambda: check_existing_mode(env, defaults)),
    ]
    for name, action in steps:
        if not hooklib.run_step(name, action):
            return False
    try:
        requests = hooklib.model_requests(env, defaults)
    except HookError as error:
        hooklib.log("models", f"FAILED - {error}")
        return False
    subscription_id = env["AZURE_SUBSCRIPTION_ID"].strip()
    location = env["AZURE_LOCATION"].strip()
    own_client = arm is None
    if own_client:
        tenant_id = (env.get("AZURE_TENANT_ID") or "").strip() or hooklib.discover_tenant_id(subscription_id)
        try:
            arm = hooklib.RestClient(hooklib.azd_credential(tenant_id))
        except HookError as error:
            hooklib.log("credential", f"FAILED - {error}")
            return False
    try:
        cloud_steps: list[tuple[str, Callable[[], str]]] = [
            ("deployer", lambda: resolve_principal(env, arm)),
            ("resource providers", lambda: register_providers(arm, subscription_id)),
            ("models", lambda: check_model_availability(arm, subscription_id, location, requests)),
            ("public IP policy", lambda: check_public_ip_policy(arm, subscription_id)),
            (
                "soft-deleted resources",
                lambda: warn_soft_deleted(arm, subscription_id, env["AZURE_ENV_NAME"], location),
            ),
        ]
        for name, action in cloud_steps:
            if not hooklib.run_step(name, action):
                return False
    finally:
        if own_client:
            arm.close()
    return True


def main() -> int:
    if run(os.environ):
        hooklib.log("preprovision", "all checks passed")
        return 0
    hooklib.log("preprovision", "FAILED - fix the issue above and run `azd provision` (or `azd up`) again")
    return 1


if __name__ == "__main__":
    sys.exit(main())
