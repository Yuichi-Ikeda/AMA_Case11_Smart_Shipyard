"""Bicep sources against Specification/08: CLI build and lint (when installed) and static conformance checks."""

from __future__ import annotations

import ipaddress
import json
import os
import re
import shutil
import subprocess
import uuid
from pathlib import Path
from types import ModuleType

import pytest

from tests.infra.support import (
    INFRA_DIR,
    MAIN_BICEP,
    MODULES_DIR,
    PARAMETERS_JSON,
    REPO_ROOT,
    backticked,
    bicep_block,
    bicep_env,
    bicep_files,
    code_block,
    spec_section,
    table_rows,
)

BICEP = shutil.which("bicep")
DIAGNOSTIC = re.compile(r"\(\d+,\d+\) : (Error|Warning|Info) ([\w-]+): (.*)")
GUID = r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"
# GUID literals that are not role definitions: Microsoft Graph's application ID and its delegated User.Read scope.
NON_ROLE_GUIDS = {"00000003-0000-0000-c000-000000000000", "e1fe6dd8-ba31-4d61-89e7-88639da4683d"}
COMMON_SETTINGS = {"APPLICATIONINSIGHTS_CONNECTION_STRING", "AZURE_TENANT_ID", "AZURE_CLIENT_ID"}
# Reserved words of Azure resource names, as the azd preflight check `reserved_resource_names` applies them (08 §2.2).
RESERVED_NAMES = frozenset(
    "ACCESS APP_BROWSERS APP_CODE APP_DATA APP_GLOBALRESOURCES APP_LOCALRESOURCES APP_THEMES APP_WEBREFERENCES "
    "AZURE BING BIZSPARK BIZTALK CORTANA DIRECTX DOTNET DYNAMICS EXCEL EXCHANGE FOREFRONT GROOVE HOLOLENS HYPERV "
    "KINECT LYNC MSDN O365 OFFICE OFFICE365 ONEDRIVE ONENOTE OUTLOOK POWERPOINT SHAREPOINT SKYPE VISIO VISUALSTUDIO "
    "WEB.CONFIG XBOX".split()
)
RESERVED_SUBSTRINGS = ("MICROSOFT", "WINDOWS")
RESERVED_PREFIX = "LOGIN"
# Types whose names ARM accepts with reserved words; azd >= 1.24.2 skips them (azure-dev #7819). The private DNS zone
# names are mandated by Private Link, e.g. privatelink.database.windows.net.
AZD_EXEMPT_TYPES = ("Microsoft.Network/privateDnsZones",)
RESOURCE = re.compile(r"^resource \w+ '(?P<type>[^'@]+)@[^']+' = (?P<value>.*)$", re.MULTILINE)
EXISTING = re.compile(r"^resource \w+ '(?P<type>[^'@]+)@[^']+' existing = (?:if \(.+\) )?\{$", re.MULTILINE)
LOOP = re.compile(r"^  for (?P<item>\w+) in (?P<items>\w+): \{$", re.MULTILINE)
BLOCK_END = re.compile(r"^[}\]]", re.MULTILINE)


def _main() -> str:
    return MAIN_BICEP.read_text(encoding="utf-8")


def _module_text(relative: str) -> str:
    return (MODULES_DIR / relative).read_text(encoding="utf-8")


def _diagnostics(output: str) -> list[str]:
    return [" ".join(match) for match in DIAGNOSTIC.findall(output)]


def _bicep(*args: str) -> subprocess.CompletedProcess[str]:
    assert BICEP is not None
    return subprocess.run([BICEP, *args], capture_output=True, text=True, timeout=600, check=False)


def _restore_or_skip() -> None:
    restore = _bicep("restore", str(MAIN_BICEP))
    if restore.returncode != 0:
        pytest.skip(f"the Microsoft Graph extension cannot be restored (offline?): {restore.stderr.strip()[:300]}")


def _reserved_words(name: str) -> list[str]:
    """Reserved words in the last segment of a resource name (``<parent>/<child>``), as azd reports them."""
    segment = name.rsplit("/", 1)[-1].upper()
    if segment in RESERVED_NAMES:
        return [segment]
    words = [RESERVED_PREFIX] if segment.startswith(RESERVED_PREFIX) else []
    return words + [word for word in RESERVED_SUBSTRINGS if word in segment]


def _spec_outputs() -> list[str]:
    rows = table_rows(spec_section("## 9. Outputs"))
    return [name for row in rows for name in backticked(row[0])]


def _bicep_outputs(text: str) -> list[str]:
    return re.findall(r"^output (\w+) ", text, re.MULTILINE)


def _bicep_params() -> dict[str, str | None]:
    """Parameter name -> default value as azd writes it (quotes removed), or None without a default."""
    params: dict[str, str | None] = {}
    for name, default in re.findall(r"^param (\w+) \w+(?: = (.+))?$", _main(), re.MULTILINE):
        params[name] = default.strip("'") if default else None
    return params


def _azd_variable(parameter: str) -> str:
    """The azd environment variable naming convention of main.parameters.json."""
    special = {
        "environmentName": "AZURE_ENV_NAME",
        "location": "AZURE_LOCATION",
        "principalId": "AZURE_PRINCIPAL_ID",
        "principalType": "AZURE_PRINCIPAL_TYPE",
    }
    if parameter in special:
        return special[parameter]
    snake = re.sub(r"(?<!^)(?=[A-Z])", "_", parameter).upper()
    if parameter.endswith("Exists"):
        return f"SERVICE_{snake.removesuffix('_EXISTS')}_RESOURCE_EXISTS"
    return snake


@pytest.mark.skipif(BICEP is None, reason="the Bicep CLI is not installed")
def test_bicep_build_and_lint_report_no_diagnostics() -> None:
    """Covers: DEP-02, CON-04 (VAL-S01)."""
    _restore_or_skip()

    build = _bicep("build", str(MAIN_BICEP), "--stdout", "--no-restore")
    lint = _bicep("lint", str(MAIN_BICEP), "--no-restore")

    assert build.returncode == 0, build.stderr
    assert _diagnostics(build.stderr) == []
    assert lint.returncode == 0, lint.stdout + lint.stderr
    assert _diagnostics(lint.stdout + lint.stderr) == []
    template = json.loads(build.stdout)
    assert template["$schema"].endswith("/subscriptionDeploymentTemplate.json#")
    assert list(template["outputs"]) == _spec_outputs()
    assert '"microsoftGraphV1"' in build.stdout  # the Entra application modules use the Graph extension


@pytest.mark.skipif(BICEP is None, reason="the Bicep CLI is not installed")
def test_predicted_resource_names_pass_the_azd_reserved_name_check(tmp_path: Path) -> None:
    """Covers: DEP-01, DEP-02 (VAL-S01, VAL-C01)."""
    _restore_or_skip()
    # As azd's preflight does: the resolved parameters in a temporary .bicepparam file, then `bicep snapshot`.
    parameters = tmp_path / "preflight.bicepparam"
    parameters.write_text(
        f"using '{Path(os.path.relpath(MAIN_BICEP, tmp_path)).as_posix()}'\n"
        "param environmentName = 'shipyard'\n"
        "param location = 'japaneast'\n"
        f"param principalId = '{uuid.uuid4()}'\n",
        encoding="utf-8",
    )

    snapshot = _bicep("snapshot", str(parameters), "--subscription-id", str(uuid.uuid4()), "--location", "japaneast")

    assert snapshot.returncode == 0, snapshot.stdout + snapshot.stderr
    resources = json.loads((tmp_path / "preflight.snapshot.json").read_text(encoding="utf-8"))["predictedResources"]
    names = {
        f"{resource['type']} {resource.get('name')}": resource.get("name") or ""
        for resource in resources
        if not any(resource["type"].lower().startswith(exempt.lower()) for exempt in AZD_EXEMPT_TYPES)
    }
    types = {resource["type"] for resource in resources}
    assert "Microsoft.Sql/servers/firewallRules" not in types, "the SQL server has no public endpoint (SEC-10)"
    assert {"Microsoft.Network/privateEndpoints", "Microsoft.Network/privateDnsZones", "Microsoft.App/jobs"} <= types
    # Names that are still expressions (the guid() names of role assignments) are skipped, as azd does.
    violations = {key: _reserved_words(name) for key, name in names.items() if not name.startswith("[")}
    assert {key: words for key, words in violations.items() if words} == {}


def test_declared_resource_names_contain_no_reserved_words() -> None:
    """Covers: DEP-01, DEP-02 (VAL-S01, VAL-C01)."""
    literals: dict[str, str] = {}
    for path in bicep_files():
        text = path.read_text(encoding="utf-8")
        # Resources that the template creates; `existing` references are not matched.
        for declaration in RESOURCE.finditer(text):
            if declaration.group("type").startswith("Microsoft.Graph/"):
                continue  # Graph objects have no ARM resource name
            value = declaration.group("value")
            end = BLOCK_END.search(text, declaration.end())
            assert value.endswith(("{", "[")) and end, f"{path.name}: {declaration.group()}"
            body = text[declaration.end() : end.start()]
            # A multi-line `[ for ...: {` loop indents the resource body one level deeper.
            indent = "    " if value == "[" else "  "
            name = re.search(rf"^{indent}name: (.+)$", body, re.MULTILINE)
            assert name, f"{path.name}: {declaration.group()} has no name"
            if name.group(1).startswith("'"):
                # An interpolation stands for unknown text; the literal parts alone must not be reserved words.
                literals[f"{path.name}: {name.group(1)}"] = re.sub(r"\$\{[^}]*\}", "-", name.group(1).strip("'"))

    assert "private-endpoint.bicep: 'default'" in literals
    assert {where: _reserved_words(literal) for where, literal in literals.items() if _reserved_words(literal)} == {}


def test_existing_references_do_not_redeclare_resources_of_the_same_file() -> None:
    """Covers: DEP-01, DEP-02 (VAL-S01).

    Symbolic-name templates (languageVersion 2.0) keep ``existing`` references, and ARM rejects a template that also
    deploys the referenced resource ("defined multiple times in a template"); reference the deployed symbol instead.
    """
    clashes: list[str] = []
    for path in bicep_files():
        text = path.read_text(encoding="utf-8")
        deployed: set[tuple[str, str]] = set()
        for declaration in RESOURCE.finditer(text):
            if declaration.group("type").startswith("Microsoft.Graph/"):
                continue  # Graph objects have no ARM resource name
            body = text[declaration.end() : BLOCK_END.search(text, declaration.end()).start()]
            indent = "    " if declaration.group("value") == "[" else "  "
            name = re.search(rf"^{indent}name: (.+)$", body, re.MULTILINE).group(1)
            names = [name.strip("'")]
            loop = LOOP.search(body)
            if loop and name == loop.group("item") and f"var {loop.group('items')} = [" in text:
                names = re.findall(r"'([^']+)'", bicep_block(text, f"var {loop.group('items')} = ["))
            deployed.update((declaration.group("type"), item) for item in names)
        for reference in EXISTING.finditer(text):
            body = text[reference.end() : BLOCK_END.search(text, reference.end()).start()]
            name = re.search(r"^  name: (.+)$", body, re.MULTILINE)
            if name and (reference.group("type"), name.group(1).strip("'")) in deployed:
                clashes.append(f"{path.name}: {reference.group()} {name.group(1)}")

    assert clashes == []


def test_bicepconfig_is_the_specified_configuration() -> None:
    """Covers: DEP-02, SEC-01 (VAL-S01)."""
    expected = json.loads(code_block(spec_section("### 1.1 `bicepconfig.json`"), "json"))
    actual = json.loads((INFRA_DIR / "bicepconfig.json").read_text(encoding="utf-8"))

    assert actual == expected


def test_specified_files_exist_and_every_module_is_used() -> None:
    """Covers: DEP-01, DEP-02, CON-04 (VAL-S01)."""
    for row in table_rows(spec_section("## 1. File layout")):
        folder: Path | None = None
        for token in backticked(row[0]):
            path = REPO_ROOT / token if "/" in token or folder is None else folder / token
            folder = path.parent
            assert path.is_file(), f"08 §1 lists {path.relative_to(REPO_ROOT)}"

    reachable: set[Path] = set()
    pending = [MAIN_BICEP]
    while pending:
        current = pending.pop()
        if current in reachable:
            continue
        reachable.add(current)
        text = current.read_text(encoding="utf-8")
        references = re.findall(r"^module \w+ '([^']+)'", text, re.MULTILINE)
        references += re.findall(r"^import .+ from '([^']+)'", text, re.MULTILINE)
        loaded = re.findall(r"load(?:Text|Json)Content\('([^']+)'\)", text)
        for reference in references:
            target = (current.parent / reference).resolve()
            assert target.is_file(), f"{current.name} references missing {reference}"
            pending.append(target)
        for reference in loaded:
            assert (current.parent / reference).resolve().is_file(), f"{current.name} loads missing {reference}"
    assert sorted(reachable) == [path.resolve() for path in bicep_files()]


def test_main_parameters_bind_every_parameter_as_specified() -> None:
    """Covers: DEP-01, NFR-08 (VAL-C01)."""
    bindings = {
        name: entry["value"]
        for name, entry in json.loads(PARAMETERS_JSON.read_text(encoding="utf-8"))["parameters"].items()
    }
    params = _bicep_params()
    assert list(bindings) == list(params)

    for name, binding in bindings.items():
        match = re.fullmatch(r"\$\{(\w+)(?:=(.*))?\}", binding)
        assert match, f"{name}: {binding} is not an azd ${{VARIABLE}} binding"
        assert match.group(1) == _azd_variable(name)
        assert match.group(2) == params[name], f"{name}: azd default differs from the Bicep default"

    specified: list[str] = []
    for row in table_rows(spec_section("### 2.1 Parameters")):
        names = [token for token in backticked(row[0]) if re.fullmatch(r"[a-z]\w+", token)]
        defaults = [token.strip("'") for token in backticked(row[2])]
        templates = [token for token in backticked(row[3]) if token.startswith("${")]
        specified += names
        for index, name in enumerate(names):
            default = (defaults[index] if len(defaults) == len(names) else defaults[0]) if defaults else None
            assert params[name] == default, f"{name}: default differs from 08 §2.1"
            if len(templates) == len(names):
                expected = templates[index]
            elif "<X>" in templates[0]:
                expected = templates[0].replace("<X>", _azd_variable(name).split("_")[1])
            elif index == 0:
                expected = templates[0]
            else:
                expected = f"${{{_azd_variable(name)}={default}}}"
            assert bindings[name] == expected
    assert sorted(specified) == sorted(params)


def test_outputs_are_the_specified_outputs_and_contain_no_secrets() -> None:
    """Covers: DEP-01, SEC-01 (VAL-S01, VAL-C01)."""
    text = _main()
    outputs = _bicep_outputs(text)

    assert outputs == _spec_outputs()
    assert len(outputs) == len(set(outputs)) == 49
    assert not re.search(r"listKeys|listConnectionStrings|@secure\(\)\s*output", text)
    output_lines = [line for line in text.splitlines() if line.startswith("output ")]
    assert all(" string = " in line for line in output_lines)


def test_hooks_read_only_outputs_of_main_bicep(
    postprovision: ModuleType, postdeploy: ModuleType, postdown: ModuleType
) -> None:
    """Covers: DATA-01, DEP-05 (VAL-C01, VAL-C07)."""
    outputs = set(_bicep_outputs(_main()))
    azd_values = {"AZURE_SUBSCRIPTION_ID", "AZURE_ENV_NAME", "AZURE_PRINCIPAL_ID", "AZURE_PRINCIPAL_TYPE"}

    assert set(postprovision.REQUIRED_OUTPUTS) - azd_values <= outputs
    assert set(postdeploy.REQUIRED_OUTPUTS) - azd_values <= outputs
    assert {"ENTRA_MODE", "SEARCH_INDEX", "UI_URL", "ENTRA_APP_UNIQUE_NAMES", "AZURE_TENANT_ID"} <= outputs
    assert "ENTRA_APP_UNIQUE_NAMES" in Path(postdown.__file__).read_text(encoding="utf-8")


def test_role_definitions_are_exactly_the_rbac_matrix() -> None:
    """Covers: SEC-01, SEC-02, SEC-05 (VAL-S01, VAL-C02)."""
    section = spec_section("## 4. Role assignments")
    specified = set(re.findall(GUID, section))
    used = {guid for path in bicep_files() for guid in re.findall(rf"'({GUID})'", path.read_text(encoding="utf-8"))}

    assert len(specified) == 16
    assert used - NON_ROLE_GUIDS == specified


def test_cosmos_containers_match_the_shared_store() -> None:
    """Covers: DATA-01, DATA-02 (VAL-U11)."""
    from shipyard_common import store

    block = re.search(r"var containers = \[(.*?)\n\]", _module_text("tower/cosmos.bicep"), re.DOTALL)
    assert block
    containers = re.findall(r"\{ name: '(\w+)', partitionKey: '([/\w]+)' \}", block.group(1))

    assert dict(containers) == store.CONTAINERS
    assert [name for name, _ in containers] == list(store.CONTAINERS)


def test_orchestrator_identities_reach_models_prompt_shields_and_key_vault(monkeypatch: pytest.MonkeyPatch) -> None:
    """Covers: SEC-02, SEC-07, FR-19 (VAL-C02)."""
    from shipyard_common.config import Settings

    main = _main()
    roles = dict(re.findall(rf"^\s+(\w+): '({GUID})'$", _module_text("shared/types.bicep"), re.MULTILINE))
    matrix = {row[0]: row for row in table_rows(spec_section("## 4. Role assignments"))}
    assert roles["cognitiveServicesOpenAIUser"] in matrix["R09"][2]
    assert roles["cognitiveServicesUser"] in matrix["R10"][2]
    assert roles["keyVaultSecretsUser"] in matrix["R13"][2]

    # R09/R10/R11 on the tower Foundry resource that AZURE_OPENAI_ENDPOINT and CONTENT_SAFETY_ENDPOINT point to.
    assignments = re.findall(
        r"\{ principalId: (\w+), principalType: [^,]+, roleId: roles\.(\w+) \}", _module_text("tower/foundry.bicep")
    )
    assert sorted(assignments) == sorted(
        [
            ("riskPrincipalId", "cognitiveServicesOpenAIUser"),
            ("orchestratorPrincipalId", "cognitiveServicesOpenAIUser"),
            ("principalId", "cognitiveServicesOpenAIUser"),
            ("negotiationPrincipalId", "cognitiveServicesUser"),
            ("principalId", "azureAIUser"),
        ]
    )
    foundry = bicep_block(main, "module foundry '")
    assert "riskPrincipalId: ids['agent-risk'].principalId" in foundry
    assert "orchestratorPrincipalId: ids.orchestrator.principalId" in foundry
    assert "negotiationPrincipalId: ids['agent-negotiation'].principalId" in foundry
    key_vault = bicep_block(main, "module keyVault '")
    assert "negotiationPrincipalId: ids['agent-negotiation'].principalId" in key_vault
    assert "roles.keyVaultSecretsUser" in _module_text("tower/keyvault.bicep")

    orchestrator = bicep_block(main, "module orchestrator '")
    attached = bicep_block(orchestrator, "identities: ").strip("[]").split()
    env = bicep_env(orchestrator)
    agents = {
        "ORCHESTRATOR": "ids.orchestrator",
        "RISK": "ids['agent-risk']",
        "NEGOTIATION": "ids['agent-negotiation']",
        "SAFETY": "ids['agent-safety']",
        "SCHEDULE": "ids['agent-schedule']",
    }
    for agent, identity in agents.items():
        assert env[f"{agent}_CLIENT_ID"] == f"{identity}.clientId"
        assert identity in attached
    assert env["AZURE_CLIENT_ID"] == "ids.orchestrator.clientId"
    assert env["AZURE_OPENAI_ENDPOINT"] == "foundry.outputs.openAiEndpoint"
    assert env["CONTENT_SAFETY_ENDPOINT"] == "foundry.outputs.contentSafetyEndpoint"

    # shipyard_common.config picks each agent identity from exactly these variables.
    for agent in agents:
        monkeypatch.setenv(f"{agent}_CLIENT_ID", f"client-{agent.lower()}")
    assert Settings.from_env().agent_client_ids == {agent.lower(): f"client-{agent.lower()}" for agent in agents}


def test_service_configuration_is_the_specified_configuration() -> None:
    """Covers: DEP-01, SEC-02, SEC-09 (VAL-C01, VAL-C02)."""
    main = _main()
    function_common = bicep_env(bicep_block(_module_text("tower/function-app.bicep"), "properties: union("))
    blocks = {
        "ui": bicep_env(bicep_block(main, "module ui '")),
        "orchestrator": bicep_env(bicep_block(main, "module orchestrator '")),
        "solver": bicep_env(bicep_block(main, "module solver '")),
        "design-agent": bicep_env(bicep_block(_module_text("enclave/enclave.bicep"), "var designAgentEnv")),
        "partners": bicep_env(bicep_block(_module_text("partners/partners.bicep"), "var partnersEnv")),
        "yard-tools": function_common | bicep_env(bicep_block(main, "module yardTools '")),
        "commit-api": function_common | bicep_env(bicep_block(main, "module commitApi '")),
        "data-seed": bicep_env(bicep_block(main, "module dataSeed '")),
        "caj-seed-enclave": bicep_env(bicep_block(_module_text("enclave/enclave.bicep"), "var seedJobEnv")),
    }
    rows = table_rows(spec_section("## 7. Service configuration"))
    assert [backticked(row[0])[0] for row in rows] == list(blocks)

    for row in rows:
        service = backticked(row[0])[0]
        actual = blocks[service]
        specified = {}
        for token in backticked(row[1]):
            name, _, value = token.partition("=")
            if re.fullmatch(r"[A-Z][A-Z0-9_]*", name):
                specified[name] = value
        assert set(actual) - {name for name in actual if name.startswith("AzureWebJobsStorage__")} == (
            COMMON_SETTINGS | set(specified)
        ), service
        for name, value in specified.items():
            if value and "<" not in value and actual[name].startswith("'"):
                assert actual[name] == f"'{value}'", f"{service}: {name}"


# Private networking (08 §3.10, SEC-10) and the seeding jobs (08 §3.11)
AZURE_CLOUD_SUFFIXES = {
    "${environment().suffixes.storage}": "core.windows.net",
    "${environment().suffixes.sqlServerHostname}": ".database.windows.net",
}
PRIVATE_MODULES = {
    "cosmos-<token>": "tower/cosmos.bicep",
    "sql-<token>": "tower/sql.bicep",
    "kv-<token>": "tower/keyvault.bicep",
    "st<token>": "tower/function-storage.bicep",
    "stenc<token>": "enclave/storage.bicep",
}
SUBNET = re.compile(
    r"\{ name: '(?P<name>[\w-]+)', addressPrefix: '(?P<prefix>[\d./]+)'(?:, delegation: '(?P<delegation>[\w./]+)')? \}"
)


def _zone_name(expression: str) -> str:
    name = expression.strip("'")
    for placeholder, value in AZURE_CLOUD_SUFFIXES.items():
        name = name.replace(placeholder, value)
    return name


def _group_ids(text: str) -> set[str]:
    groups = set(re.findall(r"groupId: '(\w+)'", text))
    for loop in re.findall(r"for groupId in \[([^\]]+)\]", text):
        groups.update(re.findall(r"'(\w+)'", loop))
    return groups


def _subnets(block: str) -> dict[str, tuple[ipaddress.IPv4Network, str | None]]:
    return {
        match["name"]: (ipaddress.IPv4Network(match["prefix"]), match["delegation"]) for match in SUBNET.finditer(block)
    }


def _spec_subnets(cell: str) -> dict[str, tuple[ipaddress.IPv4Network, str | None]]:
    tokens = backticked(cell)
    subnets: dict[str, tuple[ipaddress.IPv4Network, str | None]] = {}
    for index, token in enumerate(tokens):
        if token.startswith("snet-"):
            delegation = tokens[index + 2] if index + 2 < len(tokens) and "/" in tokens[index + 2] else None
            delegation = delegation if delegation and not delegation[0].isdigit() else None
            subnets[token] = (ipaddress.IPv4Network(tokens[index + 1]), delegation)
    return subnets


def test_data_services_are_reached_only_through_private_endpoints() -> None:
    """Covers: SEC-10, SEC-05, SEC-01 (VAL-S01, VAL-C02)."""
    main = _main()
    everything = "\n".join(path.read_text(encoding="utf-8") for path in bicep_files())
    assert "firewallRules" not in everything, "no SQL firewall rule: the server has no public endpoint"
    assert "virtualNetworkPeerings" not in everything, "the tower and enclave networks are not connected"

    specified: dict[str, set[str]] = {}
    zones: dict[str, set[str]] = {"tower": set(), "enclave": set()}
    for row in table_rows(spec_section("#### Private endpoints")):
        resource = backticked(row[0])[0]
        specified[resource] = set(backticked(row[1]))
        zones[row[3].strip()].update(backticked(row[2]))
    assert set(specified) == set(PRIVATE_MODULES)
    for resource, module in PRIVATE_MODULES.items():
        text = _module_text(module)
        assert "publicNetworkAccess: 'Disabled'" in text and "'Enabled'" not in text, module
        assert "module privateEndpoint" in text or "module privateEndpoints" in text, module
        assert _group_ids(text) == specified[resource], module
    for storage in ("tower/function-storage.bicep", "enclave/storage.bicep"):
        assert "defaultAction: 'Deny'" in _module_text(storage) and "bypass: 'None'" in _module_text(storage)

    zone_names = {
        key: _zone_name(value)
        for key, value in re.findall(
            r"^  (\w+): ('[^']+')$", bicep_block(main, "var privateDnsZoneNames"), re.MULTILINE
        )
    }
    assert set(zone_names.values()) == zones["tower"]
    enclave = _module_text("enclave/enclave.bicep")
    enclave_zone = re.search(r"^var blobDnsZoneName = ('[^']+')$", enclave, re.MULTILINE)
    assert enclave_zone and {_zone_name(enclave_zone.group(1))} == zones["enclave"]
    for module, keys in {
        "keyVault": ["vault"],
        "cosmos": ["cosmos"],
        "sql": ["sql"],
        "functionStorage": ["blob", "queue", "table"],
    }.items():
        block = bicep_block(main, f"module {module} '")
        assert "subnetIds['snet-private-endpoints']" in block, module
        assert {key for key in zone_names if f"privateDnsZoneNames.{key}]" in block} == set(keys), module
    assert "privateEndpointSubnetId: network.outputs.subnetIds['snet-private-endpoints']" in enclave


def test_apps_reach_the_private_endpoints_through_their_networks() -> None:
    """Covers: SEC-10, SEC-09, SEC-05, NFR-04 (VAL-S01, VAL-C02)."""
    main = _main()
    enclave = _module_text("enclave/enclave.bicep")
    networks = {
        "tower": (bicep_block(main, "module towerNetwork '"), "vnet-tower-"),
        "enclave": (bicep_block(enclave, "module network '"), "vnet-enclave-"),
    }
    spec_rows = {backticked(row[0])[0]: row for row in table_rows(spec_section("#### Virtual networks"))}
    spaces = []
    for label, (block, prefix) in networks.items():
        space = ipaddress.IPv4Network(re.search(r"addressPrefix: '([\d./]+)'\n", block).group(1))
        subnets = _subnets(block)
        row = spec_rows[f"{prefix}<token>"]
        assert ipaddress.IPv4Network(backticked(row[1])[0]) == space, label
        assert _spec_subnets(row[2]) == subnets, label
        assert all(subnet.subnet_of(space) for subnet, _ in subnets.values()), label
        prefixes = [subnet for subnet, _ in subnets.values()]
        assert not any(a.overlaps(b) for i, a in enumerate(prefixes) for b in prefixes[i + 1 :]), label
        assert subnets["snet-private-endpoints"][1] is None, "private endpoints need an undelegated subnet"
        assert subnets["snet-apps"][1] == "Microsoft.App/environments" and subnets["snet-apps"][0].prefixlen <= 27
        spaces.append(space)
    assert not spaces[0].overlaps(spaces[1])

    functions = _subnets(networks["tower"][0])["snet-functions"]
    assert functions[1] == "Microsoft.App/environments" and functions[0].prefixlen <= 26, "two Flex apps share it"
    for module in ("yardTools", "commitApi"):
        assert "virtualNetworkSubnetId: subnetIds['snet-functions']" in bicep_block(main, f"module {module} '")
    assert "virtualNetworkSubnetId: virtualNetworkSubnetId" in _module_text("tower/function-app.bicep")
    assert "infrastructureSubnetId: subnetIds['snet-apps']" in bicep_block(main, "module towerEnv '")
    assert "infrastructureSubnetId: network.outputs.subnetIds['snet-apps']" in bicep_block(
        enclave, "module containerEnv '"
    )
    partners_env = bicep_block(_module_text("partners/partners.bicep"), "module containerEnv '")
    assert "infrastructureSubnetId" not in partners_env, "the partner app reaches no private resource"
    environment = _module_text("shared/container-env.bicep")
    assert "infrastructureSubnetId: infrastructureSubnetId" in environment
    assert "internal: false" in environment, "external ingress stays public; internal ingress stays internal (SEC-09)"


def test_seeding_jobs_replace_the_deployer_on_private_data() -> None:
    """Covers: SEC-10, SEC-02, SEC-05, DATA-01 (VAL-S01, VAL-C02)."""
    main = _main()
    enclave = _module_text("enclave/enclave.bicep")
    tower_job = bicep_block(main, "module dataSeed '")
    assert "environmentId: towerEnv.outputs.id" in tower_job
    assert "identity: ids['seed-tower']" in tower_job
    assert "serviceName: 'data-seed'" in tower_job and "exists: dataSeedExists" in tower_job
    enclave_job = bicep_block(enclave, "module seedJob '")
    assert "environmentId: containerEnv.outputs.id" in enclave_job and "identity: seed" in enclave_job
    assert "serviceName" not in enclave_job, "azd deploys no image to the enclave job; the hook runs it"

    cosmos = _module_text("tower/cosmos.bicep")
    assert "{ principalId: seedPrincipalId, roleId: dataContributorRoleId, scope: databaseScope }" in cosmos
    assert "param principalId " not in cosmos, "the deployer has no Cosmos DB data role"
    assert "seedPrincipalId: ids['seed-tower'].principalId" in bicep_block(main, "module cosmos '")
    sql = _module_text("tower/sql.bicep")
    assert "sid: administrator.clientId" in sql and "principalType: 'Application'" in sql
    assert "azureADOnlyAuthentication: true" in sql
    assert "administrator: ids['seed-tower']" in bicep_block(main, "module sql '")
    storage = _module_text("enclave/storage.bicep")
    assert "param principalId " not in storage, "the deployer has no enclave storage role (SEC-05)"
    assert "principalId: seedPrincipalId" in storage and "seedPrincipalId: seed.principalId" in enclave
    assert "ids['seed-tower'].principalId" in bicep_block(main, "module registry '")
    assert "principalId: seed.principalId" in bicep_block(enclave, "module seedAcrPull '")
    job = _module_text("shared/container-job.bicep")
    assert "triggerType: 'Manual'" in job and "replicaRetryLimit: 0" in job
    assert "image: exists ? fetchImage.outputs.containers[0].image : placeholderJobImage" in job
