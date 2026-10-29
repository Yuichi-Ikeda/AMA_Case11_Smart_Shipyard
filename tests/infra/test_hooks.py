"""Tests of the azd hooks with fakes: preprovision, postprovision and postdown (offline, no Azure).

ARM and Microsoft Graph calls go through the real ``hooklib.RestClient`` with ``httpx.MockTransport``; the Azure AI
Search and Blob Storage SDK clients run unchanged on a fake ``requests`` adapter, so the tests also check how the hooks
use the pinned SDK versions on the wire.
"""

from __future__ import annotations

import ast
import functools
import io
import json
import re
import sys
import urllib.parse
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from types import ModuleType
from typing import Any

import httpx
import pytest

from tests.infra.support import HOOKS_DIR, INFRA_DIR, REPO_ROOT, FakeCredential

SUBSCRIPTION = "00000000-0000-0000-0000-0000000000aa"
ENV_NAME = "demo"
LOCATION = "swedencentral"
BASE_ENV = {"AZURE_ENV_NAME": ENV_NAME, "AZURE_LOCATION": LOCATION, "AZURE_SUBSCRIPTION_ID": SUBSCRIPTION}

Responder = Callable[[httpx.Request, re.Match[str]], httpx.Response]


def reply(status: int = 200, body: Any = None, headers: dict[str, str] | None = None) -> Responder:
    return lambda request, match: httpx.Response(status, json=body, headers=headers)


def no_sleep(seconds: float) -> None:
    raise AssertionError(f"unexpected sleep of {seconds}s")


class FakeAzure:
    """ARM / Microsoft Graph routes for ``hooklib.RestClient`` (``httpx.MockTransport``); unknown routes are 404."""

    def __init__(self) -> None:
        self.routes: list[tuple[str, re.Pattern[str], Responder]] = []
        self.requests: list[httpx.Request] = []
        self.sleeps: list[float] = []

    def on(self, method: str, path: str, responder: Responder) -> None:
        self.routes.append((method, re.compile(path), responder))

    def handle(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        for method, pattern, responder in self.routes:
            match = pattern.fullmatch(request.url.path)
            if method == request.method and match:
                return responder(request, match)
        error = {"code": "NotFound", "message": f"no fake for {request.method} {request.url.path}"}
        return httpx.Response(404, json={"error": error})

    def client(self, hooklib: ModuleType, credential: Any = None, *, graph: bool = False) -> Any:
        endpoint, scope = (
            (hooklib.GRAPH_ENDPOINT, hooklib.GRAPH_SCOPE) if graph else (hooklib.ARM_ENDPOINT, hooklib.ARM_SCOPE)
        )
        return hooklib.RestClient(
            credential or FakeCredential(),
            endpoint,
            scope,
            transport=httpx.MockTransport(self.handle),
            sleep=self.sleeps.append,
        )

    def paths(self, method: str) -> list[str]:
        return [request.url.path for request in self.requests if request.method == method]


# ---------------------------------------------------------------------------------------------------------------------
# preprovision
# ---------------------------------------------------------------------------------------------------------------------


def test_preprovision_checks_python_and_the_environment(preprovision: ModuleType, hooklib: ModuleType) -> None:
    """Covers: CON-02, DEP-01, NFR-08 (VAL-C01)."""
    defaults = hooklib.parameter_defaults()
    assert preprovision.check_python((3, 12, 4)) == "Python 3.12.4"
    assert preprovision.check_python((3, 13, 0)) == "Python 3.13.0"
    with pytest.raises(hooklib.HookError, match="3.12 or later"):
        preprovision.check_python((3, 11, 9))
    assert preprovision.check_environment(BASE_ENV, defaults) == (
        f"environment demo, location swedencentral, subscription {SUBSCRIPTION}, ENTRA_MODE=create, LLM_MODE=online"
    )
    assert "LLM_MODE=offline" in preprovision.check_environment({**BASE_ENV, "LLM_MODE": "offline"}, defaults)
    invalid = [
        ({"AZURE_LOCATION": " "}, "AZURE_LOCATION"),
        ({"AZURE_ENV_NAME": "x" * 21}, "at most 20"),
        ({"AZURE_SUBSCRIPTION_ID": "my-subscription"}, "GUID"),
        ({"ENTRA_MODE": "import"}, "ENTRA_MODE='import'"),
        ({"LLM_MODE": "mock"}, "LLM_MODE='mock'"),
        ({"AZURE_PRINCIPAL_TYPE": "Group"}, "User or ServicePrincipal"),
    ]
    for override, message in invalid:
        with pytest.raises(hooklib.HookError, match=message):
            preprovision.check_environment({**BASE_ENV, **override}, defaults)


def test_preprovision_existing_mode_needs_all_application_values(preprovision: ModuleType, hooklib: ModuleType) -> None:
    """Covers: DEP-01, SEC-03 (VAL-C01)."""
    defaults = hooklib.parameter_defaults()
    assert set(hooklib.EXISTING_SETTINGS) <= set(defaults), "every EXISTING_* value is a main.parameters.json binding"
    assert "created by main.bicep" in preprovision.check_existing_mode(BASE_ENV, defaults)
    existing = {**BASE_ENV, "ENTRA_MODE": "existing"}
    with pytest.raises(hooklib.HookError) as error:
        preprovision.check_existing_mode(existing, defaults)
    assert all(name in str(error.value) for name in hooklib.EXISTING_SETTINGS)
    values = {
        name: f"0000000{i}-0000-0000-0000-000000000000" for i, name in enumerate(hooklib.EXISTING_CLIENT_ID_SETTINGS)
    }
    values |= {name: f"api://shipyard-{i}" for i, name in enumerate(hooklib.EXISTING_APP_ID_URI_SETTINGS)}
    assert len(values) == 10
    assert "all ten" in preprovision.check_existing_mode({**existing, **values}, defaults)
    first = hooklib.EXISTING_CLIENT_ID_SETTINGS[0]
    with pytest.raises(hooklib.HookError, match=first):
        preprovision.check_existing_mode({**existing, **values, first: "shipyard-api"}, defaults)


def test_preprovision_resolves_the_deployer_from_the_azd_sign_in(preprovision: ModuleType, hooklib: ModuleType) -> None:
    """Covers: DEP-01, DEP-03 (VAL-C01)."""
    oid, tid = "11111111-1111-1111-1111-111111111111", "22222222-2222-2222-2222-222222222222"
    user = FakeAzure().client(hooklib, FakeCredential({"oid": oid, "tid": tid}))
    assert preprovision.resolve_principal(BASE_ENV, user) == f"{oid} (User, from azd sign-in) in tenant {tid}"
    explicit = "33333333-3333-3333-3333-333333333333"
    resolved = preprovision.resolve_principal({**BASE_ENV, "AZURE_PRINCIPAL_ID": explicit}, user)
    assert resolved.startswith(f"{explicit} (User, from AZURE_PRINCIPAL_ID)")
    app = FakeAzure().client(hooklib, FakeCredential({"oid": oid, "tid": tid, "idtyp": "app"}))
    assert "(ServicePrincipal, from azd sign-in)" in preprovision.resolve_principal(BASE_ENV, app)
    anonymous = FakeAzure().client(hooklib, FakeCredential({"tid": tid}))
    with pytest.raises(hooklib.HookError, match="AZURE_PRINCIPAL_ID"):
        preprovision.resolve_principal(BASE_ENV, anonymous)


def _bicep_resource_namespaces() -> set[str]:
    namespaces = set()
    for path in INFRA_DIR.rglob("*.bicep"):
        namespaces.update(re.findall(r"'(Microsoft\.[A-Za-z]+)/[^'@]+@", path.read_text(encoding="utf-8")))
    return namespaces - {"Microsoft.Authorization", "Microsoft.Graph", "Microsoft.Resources"}


def test_preprovision_registers_the_resource_providers(preprovision: ModuleType, hooklib: ModuleType) -> None:
    """Covers: DEP-01, DEP-04 (VAL-C01, VAL-C06)."""
    assert set(hooklib.RESOURCE_PROVIDERS) == _bicep_resource_namespaces()
    states = {
        "Microsoft.App": ["Registered"],
        "Microsoft.Sql": ["NotRegistered", "Registering", "Registered"],
        "Microsoft.Search": ["Registering", "Registered"],
    }

    def provider(request: httpx.Request, match: re.Match[str]) -> httpx.Response:
        queue = states[match["namespace"]]
        state = queue.pop(0) if len(queue) > 1 else queue[0]
        return httpx.Response(200, json={"namespace": match["namespace"], "registrationState": state})

    fake = FakeAzure()
    fake.on("GET", rf"/subscriptions/{SUBSCRIPTION}/providers/(?P<namespace>[\w.]+)", provider)
    fake.on("POST", rf"/subscriptions/{SUBSCRIPTION}/providers/(?P<namespace>[\w.]+)/register", reply(200, {}))
    now, sleeps = [0.0], []

    def sleep(seconds: float) -> None:
        sleeps.append(seconds)
        now[0] += seconds

    result = preprovision.register_providers(
        fake.client(hooklib), SUBSCRIPTION, namespaces=tuple(states), sleep=sleep, clock=lambda: now[0]
    )
    assert result == "3 registered (newly registered: Microsoft.Sql, Microsoft.Search)"
    assert fake.paths("POST") == [f"/subscriptions/{SUBSCRIPTION}/providers/Microsoft.Sql/register"]
    assert sleeps == [10.0, 10.0]
    assert {request.url.params["api-version"] for request in fake.requests} == {"2021-04-01"}

    stuck = FakeAzure()
    stuck.on(
        "GET", rf"/subscriptions/{SUBSCRIPTION}/providers/[\w.]+", reply(200, {"registrationState": "Registering"})
    )
    now[0] = 0.0
    with pytest.raises(hooklib.HookError, match="still registering after 600s: Microsoft.App"):
        preprovision.register_providers(
            stuck.client(hooklib), SUBSCRIPTION, namespaces=("Microsoft.App",), sleep=sleep, clock=lambda: now[0]
        )
    assert stuck.paths("POST") == []


def _model_routes(fake: FakeAzure, catalog: list[dict[str, Any]], usages: list[dict[str, Any]]) -> None:
    base = rf"/subscriptions/{SUBSCRIPTION}/providers/Microsoft.CognitiveServices/locations/{LOCATION}"

    def models(request: httpx.Request, match: re.Match[str]) -> httpx.Response:
        if request.url.params.get("$skipToken"):
            return httpx.Response(200, json={"value": catalog[1:]})
        next_link = str(request.url.copy_add_param("$skipToken", "page-2"))
        return httpx.Response(200, json={"value": catalog[:1], "nextLink": next_link})

    fake.on("GET", base + "/models", models)
    fake.on("GET", base + "/usages", reply(200, {"value": usages}))


def _catalog(requests: list[Any]) -> list[dict[str, Any]]:
    entries = {
        (r.name, r.version): {
            "kind": "OpenAI",
            "model": {
                "name": r.name,
                "version": r.version,
                "skus": [{"name": r.sku, "usageName": f"OpenAI.{r.sku}.{r.name}"}],
            },
        }
        for r in requests
    }
    return [*entries.values(), {"model": {"name": "gpt-4.1", "version": "2025-04-14", "skus": [{"name": "Standard"}]}}]


def _usages(requests: list[Any], limit: int) -> list[dict[str, Any]]:
    names = {f"OpenAI.{r.sku}.{r.name}" for r in requests}
    return [{"name": {"value": name}, "limit": limit, "currentValue": 0} for name in sorted(names)]


def test_preprovision_checks_models_and_quota_in_the_region(
    capsys: pytest.CaptureFixture[str], preprovision: ModuleType, hooklib: ModuleType
) -> None:
    """Covers: NFR-08 (VAL-C01)."""
    requests = hooklib.model_requests({}, hooklib.parameter_defaults())
    fake = FakeAzure()
    _model_routes(fake, _catalog(requests), _usages(requests, limit=1000))
    result = preprovision.check_model_availability(fake.client(hooklib), SUBSCRIPTION, LOCATION, requests)
    assert result.startswith(f"{requests[0].sku} in {LOCATION}: reasoning (tower) {requests[0].name}")
    assert result.endswith("; quota sufficient")
    assert {request.url.params["api-version"] for request in fake.requests} == {"2024-10-01"}
    assert len(fake.paths("GET")) == 3, "models (two pages) and usages"

    low = FakeAzure()
    _model_routes(low, _catalog(requests), _usages(requests, limit=5))
    result = preprovision.check_model_availability(low.client(hooklib), SUBSCRIPTION, LOCATION, requests)
    assert result.endswith("; 2 quota warning(s)")
    warnings = [line for line in capsys.readouterr().out.splitlines() if line.startswith("[hook] model quota: WARNING")]
    assert len(warnings) == 2

    missing = hooklib.model_requests({"SMALL_MODEL_NAME": "gpt-unknown"}, hooklib.parameter_defaults())
    with pytest.raises(hooklib.HookError) as error:
        preprovision.check_model_availability(fake.client(hooklib), SUBSCRIPTION, LOCATION, missing)
    message = str(error.value)
    assert f"small (tower): model gpt-unknown {missing[1].version} ({missing[1].sku}) is not available" in message
    assert f"GPT models in {LOCATION}: gpt-4.1 2025-04-14 (Standard)" in message


def _deleted_vault(name: str, resource_group: str, location: str = LOCATION) -> dict[str, Any]:
    vault_id = (
        f"/subscriptions/{SUBSCRIPTION}/resourceGroups/{resource_group}/providers/Microsoft.KeyVault/vaults/{name}"
    )
    return {
        "id": f"/subscriptions/{SUBSCRIPTION}/providers/Microsoft.KeyVault/locations/{location}/deletedVaults/{name}",
        "name": name,
        "properties": {
            "vaultId": vault_id,
            "location": location,
            "deletionDate": "2026-04-01T08:00:00Z",
            "scheduledPurgeDate": "2026-06-30T08:00:00Z",
        },
    }


def test_preprovision_warns_about_soft_deleted_resources(
    capsys: pytest.CaptureFixture[str], preprovision: ModuleType, hooklib: ModuleType
) -> None:
    """Covers: NFR-05, DEP-04 (VAL-C07, VAL-C06)."""
    fake = FakeAzure()
    vaults = [_deleted_vault("kv-demo", "rg-demo-tower"), _deleted_vault("kv-other", "rg-other-tower")]
    fake.on(
        "GET",
        rf"/subscriptions/{SUBSCRIPTION}/providers/Microsoft.KeyVault/deletedVaults",
        reply(200, {"value": vaults}),
    )
    denied = {"error": {"code": "AuthorizationFailed", "message": "no access"}}
    fake.on(
        "GET",
        rf"/subscriptions/{SUBSCRIPTION}/providers/Microsoft.CognitiveServices/deletedAccounts",
        reply(403, denied),
    )
    fake.on(
        "GET",
        rf"/subscriptions/{SUBSCRIPTION}/providers/Microsoft.ApiManagement/deletedservices",
        reply(200, {"value": []}),
    )
    result = preprovision.warn_soft_deleted(fake.client(hooklib), SUBSCRIPTION, ENV_NAME, LOCATION)
    assert result.startswith("1 found. Provisioning fails with a name conflict until they are purged")
    out = capsys.readouterr().out
    assert "[hook] soft-deleted resources: WARNING cannot list deleted Foundry (Cognitive Services) accounts" in out
    assert (
        "[hook] soft-deleted resources: WARNING soft-deleted Key Vault kv-demo (deleted 2026-04-01, purge scheduled "
        f"2026-06-30), id {vaults[0]['id']}"
    ) in out
    assert "kv-other" not in out

    empty = FakeAzure()
    for path in ("Microsoft.KeyVault/deletedVaults", "Microsoft.CognitiveServices/deletedAccounts"):
        empty.on("GET", rf"/subscriptions/{SUBSCRIPTION}/providers/{path}", reply(200, {"value": []}))
    empty.on("GET", rf"/subscriptions/{SUBSCRIPTION}/providers/Microsoft.ApiManagement/deletedservices", reply(200, {}))
    assert preprovision.warn_soft_deleted(empty.client(hooklib), SUBSCRIPTION, ENV_NAME, LOCATION) == (
        "none for this environment"
    )


def _ready_subscription(hooklib: ModuleType) -> FakeAzure:
    fake = FakeAzure()
    requests = hooklib.model_requests({}, hooklib.parameter_defaults())
    fake.on("GET", rf"/subscriptions/{SUBSCRIPTION}/providers/[\w.]+", reply(200, {"registrationState": "Registered"}))
    _model_routes(fake, _catalog(requests), _usages(requests, limit=1000))
    fake.on(
        "GET",
        rf"/subscriptions/{SUBSCRIPTION}/providers/[\w.]+/(deletedVaults|deletedAccounts|deletedservices)",
        reply(200, {"value": []}),
    )
    return fake


def test_preprovision_run_checks_locally_before_calling_azure(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch, preprovision: ModuleType, hooklib: ModuleType
) -> None:
    """Covers: DEP-01, DEP-03, NFR-08 (VAL-C01)."""
    fake = _ready_subscription(hooklib)
    assert preprovision.run(BASE_ENV, arm=fake.client(hooklib))
    out = capsys.readouterr().out
    for step in ("python", "environment", "entra mode", "deployer", "resource providers", "models"):
        assert re.search(rf"^\[hook\] {step}: (?!FAILED)", out, re.MULTILINE), step
    assert "[hook] soft-deleted resources: none for this environment" in out
    assert "[hook] resource providers: 13 registered" in out

    untouched = _ready_subscription(hooklib)
    assert not preprovision.run({**BASE_ENV, "AZURE_ENV_NAME": "x" * 21}, arm=untouched.client(hooklib))
    assert not preprovision.run({**BASE_ENV, "SMALL_MODEL_CAPACITY": "many"}, arm=untouched.client(hooklib))
    assert untouched.requests == [], "local checks fail before any Azure call"
    out = capsys.readouterr().out
    assert "[hook] environment: FAILED - the environment name" in out
    assert "[hook] models: FAILED - SMALL_MODEL_CAPACITY must be an integer" in out

    monkeypatch.setattr(preprovision, "run", lambda env: True)
    assert preprovision.main() == 0
    monkeypatch.setattr(preprovision, "run", lambda env: False)
    assert preprovision.main() == 1
    assert "[hook] preprovision: FAILED - fix the issue above" in capsys.readouterr().out


# ---------------------------------------------------------------------------------------------------------------------
# postprovision: Cosmos DB, enclave storage, AI Search
# ---------------------------------------------------------------------------------------------------------------------


def test_seed_cosmos_restores_the_operational_baseline(
    tmp_path: Path, postprovision: ModuleType, hooklib: ModuleType
) -> None:
    """Covers: DATA-01, DATA-02, DEP-04 (VAL-C01, VAL-U11)."""
    hooklib.use_shared_code()
    from shipyard_common import store

    local = store.LocalJsonStore(tmp_path / "state", hooklib.SEED_DIR)
    kept = next(name for name in store.CONTAINERS if name not in store.OPERATIONAL_CONTAINERS)
    partition = store.CONTAINERS[kept].lstrip("/")
    kept_doc = {"id": "kept-1", partition: "kept-1"}
    local.replace_all(kept, [kept_doc])
    local.replace_all("permits", [])
    env = {"COSMOS_ENDPOINT": "https://cosmos-demo.documents.azure.com:443/", "COSMOS_DATABASE": "shipyard"}
    expected = {name: len(store.load_seed(hooklib.SEED_DIR, name)) for name in store.OPERATIONAL_CONTAINERS}
    message = (
        f"{sum(expected.values())} documents in {len(expected)} operational containers of shipyard (baseline restored)"
    )
    assert postprovision.seed_cosmos(env, FakeCredential(), store_factory=lambda: local) == message
    assert len(local.list("permits")) == expected["permits"] > 0
    assert local.list(kept) == [kept_doc], "proposals, runs and checkpoints are kept"
    assert postprovision.seed_cosmos(env, FakeCredential(), store_factory=lambda: local) == message


@dataclass
class Sent:
    method: str
    path: str
    query: dict[str, str]
    headers: Any
    body: bytes

    def json(self) -> Any:
        return json.loads(self.body)


def sdk_transport(handler: Callable[[Sent], tuple[int, Any]]) -> tuple[Any, list[Sent]]:
    """``RequestsTransport`` for Azure SDK clients; every request is recorded and answered by ``handler``."""
    requests = pytest.importorskip("requests")
    from azure.core.pipeline.transport import RequestsTransport
    from requests.adapters import HTTPAdapter
    from urllib3.response import HTTPResponse

    recorded: list[Sent] = []

    class FakeAdapter(HTTPAdapter):
        def send(
            self,
            request: Any,
            stream: bool = False,
            timeout: Any = None,
            verify: Any = True,
            cert: Any = None,
            proxies: Any = None,
        ) -> Any:
            body = request.body
            if hasattr(body, "read"):
                body = body.read()
            elif body is not None and not isinstance(body, bytes | str):
                body = b"".join(body)
            if isinstance(body, str):
                body = body.encode()
            url = urllib.parse.urlsplit(request.url)
            sent = Sent(
                request.method,
                urllib.parse.unquote(url.path),
                dict(urllib.parse.parse_qsl(url.query)),
                request.headers,
                body or b"",
            )
            recorded.append(sent)
            status, payload = handler(sent)
            content = b"" if payload is None else json.dumps(payload).encode()
            headers = {"Content-Type": "application/json; charset=utf-8", "Content-Length": str(len(content))}
            raw = HTTPResponse(body=io.BytesIO(content), headers=headers, status=status, preload_content=False)
            return self.build_response(request, raw)

    session = requests.Session()
    session.mount("https://", FakeAdapter())
    return RequestsTransport(session=session, session_owner=False), recorded


def test_upload_enclave_documents_overwrites_the_blobs(
    monkeypatch: pytest.MonkeyPatch, postprovision: ModuleType, hooklib: ModuleType
) -> None:
    """Covers: DATA-01, SEC-05, DEP-04 (VAL-C01, VAL-C06)."""
    blob_module = pytest.importorskip("azure.storage.blob")
    transport, sent = sdk_transport(lambda request: (201, None))
    monkeypatch.setattr(
        blob_module, "BlobServiceClient", functools.partial(blob_module.BlobServiceClient, transport=transport)
    )
    credential = FakeCredential()
    env = {"ENCLAVE_BLOB_ENDPOINT": "https://stencdemo.blob.core.windows.net/"}
    result = postprovision.upload_enclave_documents(env, credential)
    assert result == "8 files uploaded to change-orders, design-extracts, reference (overwrite)"
    targets = {f"/{target.container}/{target.blob}": target for target in hooklib.enclave_blob_targets()}
    assert [request.path for request in sent] == list(targets)
    for request in sent:
        target = targets[request.path]
        assert request.method == "PUT"
        assert request.headers["x-ms-blob-type"] == "BlockBlob"
        assert request.headers["x-ms-blob-content-type"] == target.content_type
        assert "If-None-Match" not in request.headers, "overwrite=True"
        assert request.headers["Authorization"].startswith("Bearer ")
        assert request.body == target.path.read_bytes()
    assert set(credential.scopes) == {("https://storage.azure.com/.default",)}


def _search_service(failed: frozenset[str] = frozenset()) -> Callable[[Sent], tuple[int, Any]]:
    def handler(request: Sent) -> tuple[int, Any]:
        if request.method == "PUT" and request.path == "/indexes('shipyard-knowledge')":
            return 201, {**request.json(), "@odata.etag": '"0x8DD0000000000001"'}
        if request.method == "POST" and request.path == "/indexes('shipyard-knowledge')/docs/search.index":
            results = [
                {
                    "key": action["id"],
                    "status": action["id"] not in failed,
                    "errorMessage": "Document is invalid" if action["id"] in failed else None,
                    "statusCode": 400 if action["id"] in failed else 201,
                }
                for action in request.json()["value"]
            ]
            return (207 if failed else 200), {"value": results}
        return 404, {"error": {"code": "ResourceNotFound", "message": request.path}}

    return handler


def _patch_search_clients(monkeypatch: pytest.MonkeyPatch, transport: Any) -> None:
    documents_module = pytest.importorskip("azure.search.documents")
    indexes_module = pytest.importorskip("azure.search.documents.indexes")
    monkeypatch.setattr(
        indexes_module, "SearchIndexClient", functools.partial(indexes_module.SearchIndexClient, transport=transport)
    )
    monkeypatch.setattr(
        documents_module, "SearchClient", functools.partial(documents_module.SearchClient, transport=transport)
    )


def test_load_knowledge_index_creates_the_index_and_merges_the_documents(
    monkeypatch: pytest.MonkeyPatch, postprovision: ModuleType, hooklib: ModuleType
) -> None:
    """Covers: DATA-01, DEP-04 (VAL-C01, VAL-C06)."""
    transport, sent = sdk_transport(_search_service())
    _patch_search_clients(monkeypatch, transport)
    credential = FakeCredential()
    env = {"SEARCH_ENDPOINT": "https://srch-demo.search.windows.net"}
    result = postprovision.load_knowledge_index(env, credential)
    assert result == "index shipyard-knowledge (semantic configuration default): 23 documents merged or uploaded"
    index_request, documents_request = sent
    assert index_request.method == "PUT"
    assert index_request.json() == hooklib.knowledge_index_definition()
    assert index_request.headers["Prefer"] == "return=representation"
    actions = documents_request.json()["value"]
    assert {action.pop("@search.action") for action in actions} == {"mergeOrUpload"}
    assert actions == hooklib.knowledge_documents()
    assert all(request.headers["Authorization"].startswith("Bearer ") for request in sent)
    assert set(credential.scopes) == {("https://search.azure.com/.default",)}


def test_load_knowledge_index_fails_when_documents_are_rejected(
    monkeypatch: pytest.MonkeyPatch, postprovision: ModuleType, hooklib: ModuleType
) -> None:
    """Covers: DATA-01 (VAL-C01)."""
    rejected = hooklib.knowledge_documents()[0]["id"]
    transport, _ = sdk_transport(_search_service(frozenset({rejected})))
    _patch_search_clients(monkeypatch, transport)
    with pytest.raises(hooklib.HookError, match=f"1 knowledge documents were not indexed: {rejected}"):
        postprovision.load_knowledge_index(
            {"SEARCH_ENDPOINT": "https://srch-demo.search.windows.net"}, FakeCredential()
        )


# ---------------------------------------------------------------------------------------------------------------------
# postprovision: SQL ledger
# ---------------------------------------------------------------------------------------------------------------------

SQL_ENV = {
    "AZURE_SUBSCRIPTION_ID": SUBSCRIPTION,
    "AZURE_TOWER_RESOURCE_GROUP": "rg-demo-tower",
    "SQL_SERVER": "sql-abc.database.windows.net",
    "SQL_SERVER_NAME": "sql-abc",
    "SQL_DATABASE": "shipyard-ledger",
    "COMMIT_API_IDENTITY_NAME": "id-commit-api-abc",
    "COMMIT_API_CLIENT_ID": "01234567-89ab-cdef-0123-456789abcdef",
}
FIREWALL_RULE = (
    rf"/subscriptions/{SUBSCRIPTION}/resourceGroups/rg-demo-tower/providers/Microsoft.Sql/servers/sql-abc"
    r"/firewallRules/(?P<rule>[\w-]+)"
)
FIREWALL_ERROR = (
    "[Microsoft][ODBC Driver 18 for SQL Server][SQL Server]Cannot open server 'sql-abc' requested by the login. "
    "Client with IP address '198.51.100.23' is not allowed to access the server. (40615)"
)


def detect_ip_response(text: str, status: int = 200) -> Callable[..., httpx.Response]:
    return lambda url, timeout: httpx.Response(status, text=text, request=httpx.Request("GET", url))


def test_detect_public_ip_returns_ipv4_or_none(capsys: pytest.CaptureFixture[str], postprovision: ModuleType) -> None:
    """Covers: DATA-01 (VAL-C01)."""
    calls = []

    def get(url: str, timeout: float) -> httpx.Response:
        calls.append((url, timeout))
        return detect_ip_response(" 203.0.113.7\n")(url, timeout)

    assert postprovision.detect_public_ip(get) == "203.0.113.7"
    assert calls == [("https://api.ipify.org", 15.0)]

    def offline(url: str, timeout: float) -> httpx.Response:
        raise httpx.ConnectError("name resolution failed")

    for get_ip in (detect_ip_response("2001:db8::7"), detect_ip_response("", 503), offline):
        assert postprovision.detect_public_ip(get_ip) is None
    assert capsys.readouterr().out.count("[hook] sql firewall: WARNING cannot detect the public IP") == 3


def _sql_server(delete_status: int = 200) -> tuple[FakeAzure, dict[str, Any]]:
    """Firewall rules of the SQL server; PUT answers 202 with an Azure-AsyncOperation that succeeds."""
    fake = FakeAzure()
    rules: dict[str, Any] = {}

    def put(request: httpx.Request, match: re.Match[str]) -> httpx.Response:
        rules[match["rule"]] = json.loads(request.content)
        operation = f"https://management.azure.com/operations/{match['rule']}"
        return httpx.Response(202, headers={"Azure-AsyncOperation": operation, "Retry-After": "1"})

    def delete(request: httpx.Request, match: re.Match[str]) -> httpx.Response:
        if delete_status >= 300:
            return httpx.Response(
                delete_status, json={"error": {"code": "Conflict", "message": "operation in progress"}}
            )
        rules.pop(match["rule"], None)
        return httpx.Response(delete_status)

    fake.on("PUT", FIREWALL_RULE, put)
    fake.on("DELETE", FIREWALL_RULE, delete)
    fake.on("GET", r"/operations/[\w-]+", reply(200, {"status": "Succeeded"}))
    return fake, rules


def test_firewall_rules_are_added_and_removed(
    capsys: pytest.CaptureFixture[str], postprovision: ModuleType, hooklib: ModuleType
) -> None:
    """Covers: DATA-01, DEP-04 (VAL-C06)."""
    fake, rules = _sql_server()
    firewall = postprovision.FirewallRules(fake.client(hooklib), SUBSCRIPTION, "rg-demo-tower", "sql-abc")
    assert firewall.add("203.0.113.7") == "azd-hook-203-0-113-7"
    assert rules == {
        "azd-hook-203-0-113-7": {"properties": {"startIpAddress": "203.0.113.7", "endIpAddress": "203.0.113.7"}}
    }
    assert fake.paths("GET") == ["/operations/azd-hook-203-0-113-7"], "waits for the asynchronous operation"
    assert firewall.remove_all()
    assert rules == {} and firewall.rules == {}
    assert {r.url.params["api-version"] for r in fake.requests if "firewallRules" in r.url.path} == {"2023-08-01"}

    busy, remaining = _sql_server(delete_status=409)
    firewall = postprovision.FirewallRules(busy.client(hooklib), SUBSCRIPTION, "rg-demo-tower", "sql-abc")
    firewall.add("203.0.113.7")
    assert not firewall.remove_all()
    assert firewall.rules == {"203.0.113.7": "azd-hook-203-0-113-7"} and list(remaining) == ["azd-hook-203-0-113-7"]
    assert "WARNING could not delete the temporary rule azd-hook-203-0-113-7" in capsys.readouterr().out


class FakeCursor:
    def __init__(self, connection: FakeConnection) -> None:
        self.connection = connection
        self.row: Any = None

    def execute(self, operation: str, *parameters: Any, use_prepare: bool = True) -> FakeCursor:
        self.connection.executed.append((operation, parameters, use_prepare))
        if self.connection.fail_on and self.connection.fail_on in operation:
            raise RuntimeError("[42000] Incorrect syntax near 'LEDGER'. (102)")
        self.row = self.connection.rows.get(operation)
        return self

    def fetchone(self) -> Any:
        return self.row


class FakeConnection:
    """The subset of ``mssql_python.Connection`` used by the hook."""

    def __init__(self, rows: dict[str, Any], fail_on: str | None = None) -> None:
        self.rows = rows
        self.fail_on = fail_on
        self.executed: list[tuple[str, tuple[Any, ...], bool]] = []
        self.closed = False

    def cursor(self) -> FakeCursor:
        return FakeCursor(self)

    def close(self) -> None:
        self.closed = True


def test_setup_sql_ledger_applies_the_ddl_and_grants_the_commit_api(
    postprovision: ModuleType, hooklib: ModuleType
) -> None:
    """Covers: DATA-01, DATA-03, SEC-02 (VAL-C01, VAL-C08)."""
    fake, rules = _sql_server()
    connection = FakeConnection(
        {hooklib.COMMIT_API_USER_SQL: ("created",), hooklib.LEDGER_STATUS_SQL: ("APPEND_ONLY_LEDGER_TABLE", 0)}
    )
    credential = FakeCredential()
    attempts: list[tuple[str, Any]] = []

    def connect(connection_string: str, token_provider: Any) -> FakeConnection:
        attempts.append((connection_string, token_provider))
        if len(attempts) == 1:
            raise RuntimeError(FIREWALL_ERROR)
        return connection

    sleeps: list[float] = []
    result = postprovision.setup_sql_ledger(
        SQL_ENV,
        credential,
        arm=fake.client(hooklib),
        connect=connect,
        public_ip=lambda: "203.0.113.7",
        sleep=sleeps.append,
        clock=lambda: 0.0,
    )
    assert result == (
        "data/sql/001_ledger.sql applied (2 batches); ledger.ScheduleLedger APPEND_ONLY_LEDGER_TABLE with 0 rows; "
        "database user [id-commit-api-abc] created, SELECT and INSERT granted"
    )
    connection_string = (
        "Server=tcp:sql-abc.database.windows.net,1433;Database=shipyard-ledger;Encrypt=yes;TrustServerCertificate=no"
    )
    assert attempts == [(connection_string, credential)] * 2
    assert sleeps == [10.0]
    added = [path.rsplit("/", 1)[1] for path in fake.paths("PUT")]
    assert added == ["azd-hook-203-0-113-7", "azd-hook-198-51-100-23"], "the IP reported by SQL error 40615 is added"
    assert sorted(path.rsplit("/", 1)[1] for path in fake.paths("DELETE")) == sorted(added)
    assert rules == {}
    assert connection.closed
    batches = hooklib.split_sql_batches(hooklib.LEDGER_SQL_FILE.read_text(encoding="utf-8"))
    assert connection.executed == [(batch, (), False) for batch in batches] + [
        (hooklib.COMMIT_API_USER_SQL, ("id-commit-api-abc", "0x67452301AB89EFCD0123456789ABCDEF"), False),
        (hooklib.LEDGER_STATUS_SQL, (), False),
    ]


def test_setup_sql_ledger_always_removes_the_temporary_rules(postprovision: ModuleType, hooklib: ModuleType) -> None:
    """Covers: DATA-01, DEP-04 (VAL-C06)."""
    fake, rules = _sql_server()
    broken = FakeConnection({}, fail_on="CREATE TABLE")
    with pytest.raises(RuntimeError, match="Incorrect syntax"):
        postprovision.setup_sql_ledger(
            SQL_ENV,
            FakeCredential(),
            arm=fake.client(hooklib),
            connect=lambda connection_string, credential: broken,
            public_ip=lambda: "203.0.113.7",
            sleep=no_sleep,
            clock=lambda: 0.0,
        )
    assert broken.closed and rules == {} and len(fake.paths("DELETE")) == 1

    def login_failed(connection_string: str, credential: Any) -> Any:
        raise RuntimeError("Login failed for user '<token-identified principal>'. (18456)")

    fake, rules = _sql_server()
    with pytest.raises(RuntimeError, match="18456"):
        postprovision.setup_sql_ledger(
            SQL_ENV,
            FakeCredential(),
            arm=fake.client(hooklib),
            connect=login_failed,
            public_ip=lambda: "203.0.113.7",
            sleep=no_sleep,
            clock=lambda: 0.0,
        )
    assert rules == {} and len(fake.paths("DELETE")) == 1

    untouched, _ = _sql_server()
    with pytest.raises(hooklib.HookError, match="COMMIT_API_IDENTITY_NAME"):
        postprovision.setup_sql_ledger(
            {**SQL_ENV, "COMMIT_API_IDENTITY_NAME": "x]; DROP TABLE ledger.ScheduleLedger; --"},
            FakeCredential(),
            arm=untouched.client(hooklib),
            connect=login_failed,
            public_ip=lambda: "203.0.113.7",
        )
    assert untouched.requests == []


# ---------------------------------------------------------------------------------------------------------------------
# postprovision: run, checklist and summary
# ---------------------------------------------------------------------------------------------------------------------


def test_postprovision_run_continues_after_a_failed_step(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch, postprovision: ModuleType, hooklib: ModuleType
) -> None:
    """Covers: DATA-01, DEP-01, DEP-04 (VAL-C01, VAL-C06)."""
    env = {name: "value" for name in postprovision.REQUIRED_OUTPUTS} | {"UI_URL": "https://ui.example/"}
    called: list[str] = []

    def step(name: str, error: str | None = None) -> Callable[[Any, Any], str]:
        def action(env: Any, credential: Any) -> str:
            called.append(name)
            if error:
                raise hooklib.HookError(error)
            return f"{name} done"

        return action

    monkeypatch.setattr(postprovision, "seed_cosmos", step("cosmos"))
    monkeypatch.setattr(postprovision, "upload_enclave_documents", step("storage"))
    monkeypatch.setattr(postprovision, "load_knowledge_index", step("search", "index rejected"))
    monkeypatch.setattr(postprovision, "setup_sql_ledger", step("sql"))
    assert not postprovision.run(env, credential=FakeCredential())
    assert called == ["cosmos", "storage", "search", "sql"]
    out = capsys.readouterr().out.splitlines()
    assert "[hook] search index: FAILED - index rejected" in out
    assert "[hook] sql ledger: sql done" in out
    assert "[hook] summary: UI_URL https://ui.example/ (LLM_MODE=online)" in out
    assert any(line.startswith("[hook] summary: FAILED steps: search index.") for line in out)

    monkeypatch.setattr(postprovision, "load_knowledge_index", step("search"))
    assert postprovision.run(env, credential=FakeCredential())
    assert "FAILED" not in capsys.readouterr().out

    assert not postprovision.run({"AZURE_SUBSCRIPTION_ID": SUBSCRIPTION}, credential=FakeCredential())
    out = capsys.readouterr().out
    assert "[hook] postprovision: FAILED - missing azd environment values AZURE_TENANT_ID," in out


def test_postprovision_checklist_and_summary(
    capsys: pytest.CaptureFixture[str], postprovision: ModuleType, hooklib: ModuleType
) -> None:
    """Covers: DEP-01, SEC-02 (VAL-C01)."""
    defaults = hooklib.parameter_defaults()
    assert postprovision.entra_checklist({}, defaults).startswith("ENTRA_MODE=create;")
    assert capsys.readouterr().out == ""
    message = postprovision.entra_checklist({"ENTRA_MODE": "existing", "APIM_PRINCIPAL_ID": "apim-oid"}, defaults)
    assert "an administrator must complete the steps above" in message
    lines = capsys.readouterr().out.splitlines()
    assert len(lines) == 6 and all(line.startswith("[hook] entra checklist: ") for line in lines)
    assert any("apim-oid -> shipyard-partners app role Partner.Invoke" in line for line in lines)
    summary = postprovision.summary_lines({"UI_URL": "https://ui.example"}, defaults, ["sql ledger"])
    assert summary[0] == "UI_URL https://ui.example (LLM_MODE=online)"
    assert summary[3].startswith("deployer roles: AcrPush on the container registry;")
    assert summary[3].endswith("app roles Planner and SafetyOfficer on shipyard-ui and shipyard-api")
    assert summary[-1].startswith("FAILED steps: sql ledger.") and "azd hooks run postprovision" in summary[-1]
    service_principal = postprovision.summary_lines({"AZURE_PRINCIPAL_TYPE": "ServicePrincipal"}, defaults, [])
    assert "Planner" not in service_principal[3] and len(service_principal) == 4


# ---------------------------------------------------------------------------------------------------------------------
# postdown
# ---------------------------------------------------------------------------------------------------------------------

GRAPH_APPLICATION = r"/v1\.0/applications\(uniqueName='(?P<name>[\w.-]+)'\)"


def _directory(applications: dict[str, str], purge_after: int = 0) -> tuple[FakeAzure, list[str], dict[str, int]]:
    """Microsoft Graph: applications by uniqueName; ``deletedItems`` answers 404 ``purge_after`` times first."""
    fake = FakeAzure()
    deleted: list[str] = []
    purges: dict[str, int] = {}

    def get(request: httpx.Request, match: re.Match[str]) -> httpx.Response:
        object_id = applications.get(match["name"])
        if object_id is None:
            return httpx.Response(404, json={"error": {"code": "Request_ResourceNotFound", "message": "not found"}})
        return httpx.Response(200, json={"id": object_id})

    def delete(request: httpx.Request, match: re.Match[str]) -> httpx.Response:
        deleted.append(match["id"])
        return httpx.Response(204)

    def purge(request: httpx.Request, match: re.Match[str]) -> httpx.Response:
        purges[match["id"]] = purges.get(match["id"], 0) + 1
        return httpx.Response(204 if purges[match["id"]] > purge_after else 404)

    fake.on("GET", GRAPH_APPLICATION, get)
    fake.on("DELETE", r"/v1\.0/applications/(?P<id>[\w-]+)", delete)
    fake.on("DELETE", r"/v1\.0/directory/deletedItems/(?P<id>[\w-]+)", purge)
    return fake, deleted, purges


def test_postdown_deletes_applications_permanently(postdown: ModuleType, hooklib: ModuleType) -> None:
    """Covers: DEP-05, NFR-05 (VAL-C07)."""
    fake, deleted, purges = _directory({"shipyard-api-abc": "obj-api"}, purge_after=2)
    credential = FakeCredential()
    graph = fake.client(hooklib, credential, graph=True)
    sleeps: list[float] = []
    assert (
        postdown.delete_application(graph, "shipyard-api-abc", sleeps.append)
        == "application obj-api deleted permanently"
    )
    assert deleted == ["obj-api"] and purges == {"obj-api": 3} and sleeps == [5.0, 5.0]
    assert str(fake.requests[0].url).startswith(
        "https://graph.microsoft.com/v1.0/applications(uniqueName='shipyard-api-abc')"
    )
    assert fake.requests[0].url.params["$select"] == "id"
    assert credential.scopes == [("https://graph.microsoft.com/.default",)]
    assert postdown.delete_application(graph, "shipyard-ui-abc", no_sleep) == "not found (already deleted)"

    slow, _, purges = _directory({"shipyard-ui-abc": "obj-ui"}, purge_after=99)
    sleeps.clear()
    assert postdown.delete_application(slow.client(hooklib, graph=True), "shipyard-ui-abc", sleeps.append) == (
        "application obj-ui deleted; not yet in deleted items (Entra purges it after 30 days)"
    )
    assert purges == {"obj-ui": 6} and sleeps == [5.0] * 5


def test_postdown_never_fails_azd_down(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch, postdown: ModuleType, hooklib: ModuleType
) -> None:
    """Covers: DEP-05 (VAL-C07)."""
    names = "shipyard-api-abc, shipyard-ui-abc"
    untouched = FakeAzure()
    assert postdown.run(
        {"ENTRA_MODE": "existing", "ENTRA_APP_UNIQUE_NAMES": names}, graph=untouched.client(hooklib, graph=True)
    )
    assert postdown.run({"ENTRA_APP_UNIQUE_NAMES": " "}, graph=untouched.client(hooklib, graph=True))
    assert untouched.requests == [], "ENTRA_MODE=existing applications are never touched"

    fake, deleted, _ = _directory({"shipyard-api-abc": "obj-api", "shipyard-ui-abc": "obj-ui"})
    assert postdown.run({"ENTRA_APP_UNIQUE_NAMES": names}, graph=fake.client(hooklib, graph=True), sleep=no_sleep)
    assert deleted == ["obj-api", "obj-ui"]
    assert "[hook] entra apps: 2 applications removed" in capsys.readouterr().out

    forbidden = FakeAzure()
    denied = {"error": {"code": "Authorization_RequestDenied", "message": "Insufficient privileges"}}
    forbidden.on("GET", GRAPH_APPLICATION, reply(403, denied))
    assert not postdown.run(
        {"ENTRA_APP_UNIQUE_NAMES": names}, graph=forbidden.client(hooklib, graph=True), sleep=no_sleep
    )
    out = capsys.readouterr().out
    assert "returned HTTP 403: Authorization_RequestDenied: Insufficient privileges" in out
    assert (
        "[hook] entra apps: WARNING not deleted: shipyard-api-abc, shipyard-ui-abc. Delete the applications manually"
        in out
    )

    def explode(env: Any) -> bool:
        raise RuntimeError("token expired")

    monkeypatch.setattr(postdown, "run", explode)
    assert postdown.main() == 0
    assert "[hook] entra apps: FAILED - RuntimeError: token expired." in capsys.readouterr().out
    monkeypatch.setattr(postdown, "run", lambda env: False)
    assert postdown.main() == 0


# ---------------------------------------------------------------------------------------------------------------------
# Hook dependencies
# ---------------------------------------------------------------------------------------------------------------------

REQUIRED_PINS = {
    "azure-identity": "1.27.0",
    "azure-cosmos": "4.17.1",
    "azure-search-documents": "12.0.0",
    "azure-storage-blob": "12.31.0",
    "mssql-python": "1.16.0",
    "httpx": "0.28.1",
}
DISTRIBUTIONS = {
    "azure.identity": "azure-identity",
    "azure.cosmos": "azure-cosmos",
    "azure.search.documents": "azure-search-documents",
    "azure.storage.blob": "azure-storage-blob",
    "mssql_python": "mssql-python",
    "httpx": "httpx",
}
SHARED_PACKAGE = REPO_ROOT / "src" / "shared" / "shipyard_common"


def _hook_requirements() -> dict[str, str]:
    pins = {}
    for line in (HOOKS_DIR / "requirements.txt").read_text(encoding="utf-8").splitlines():
        requirement = line.split("#", 1)[0].strip()
        if requirement:
            match = re.fullmatch(r"(?P<name>[A-Za-z0-9_.-]+)(\[[\w,]+\])?==(?P<version>[0-9][\w.]*)", requirement)
            assert match, f"not pinned with ==: {requirement}"
            pins[match["name"].lower()] = match["version"]
    return pins


def _imports(path: Path, package: str | None = None) -> set[str]:
    modules = set()
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Import):
            modules.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            module = (
                f"{package}.{node.module}" if node.level and node.module else (package if node.level else node.module)
            )
            modules.add(module)
            if module == "shipyard_common":
                modules.update(f"shipyard_common.{alias.name}" for alias in node.names)
    return modules


def test_hook_requirements_are_pinned_and_cover_every_import() -> None:
    """Covers: CON-05, DEP-03, NFR-09 (VAL-S02)."""
    pins = _hook_requirements()
    assert pins == REQUIRED_PINS
    pending = [(path, None) for path in sorted(HOOKS_DIR.glob("*.py"))]
    seen: set[Path] = set()
    third_party: set[str] = set()
    while pending:
        path, package = pending.pop()
        if path in seen:
            continue
        seen.add(path)
        for module in _imports(path, package):
            top = module.split(".")[0]
            if top == "shipyard_common":
                shared = SHARED_PACKAGE / (module.split(".")[1] + ".py") if "." in module else None
                if shared and shared.exists():
                    pending.append((shared, "shipyard_common"))
            elif top not in sys.stdlib_module_names and top not in {"hooklib", "__future__"}:
                third_party.add(module)
    assert SHARED_PACKAGE / "store.py" in seen, "postprovision seeds Cosmos DB with shipyard_common.store"
    for module in sorted(third_party):
        distribution = next(
            (d for prefix, d in DISTRIBUTIONS.items() if module == prefix or module.startswith(prefix + ".")), None
        )
        assert distribution in pins, f"{module} is imported by a hook but not pinned in infra/hooks/requirements.txt"
