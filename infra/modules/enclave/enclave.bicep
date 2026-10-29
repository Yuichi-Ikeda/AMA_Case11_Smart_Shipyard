// Enclave resource group composition (08 §3.8): identity, storage, Foundry, Container Apps environment
// and the design-change agent (A2A server, ADR-04). The enclave has no network path or role from the
// tower except the A2A endpoint guarded by Easy Auth in code (SEC-05).
import { envVar, identityInfo, roles } from '../shared/types.bicep'

@description('Azure region.')
param location string

@description('Resource token (13 characters).')
@minLength(13)
@maxLength(13)
param resourceToken string

@description('Tags of every resource.')
param tags object

@description('Name of the tower resource group (registry and Log Analytics workspace).')
param towerResourceGroupName string

@description('Name of the tower Log Analytics workspace.')
param logAnalyticsWorkspaceName string

@description('Name of the tower container registry.')
param registryName string

@description('Login server of the tower container registry.')
param registryServer string

@description('True when ca-design-agent exists already (SERVICE_DESIGN_AGENT_RESOURCE_EXISTS).')
param designAgentExists bool

@description('LLM_MODE of the design agent (online or offline).')
param llmMode string

@description('Identifier URI of shipyard-enclave.')
param enclaveAppIdUri string

@description('Client ID of shipyard-enclave.')
param enclaveClientId string

@description('Client ID of id-orchestrator, the only caller allowed by the design agent.')
param orchestratorClientId string

@description('Application Insights connection string (an identifier, not a credential).')
param appInsightsConnectionString string

@description('Model of the enclave `small` deployment.')
param smallModelName string

@description('Model version of the enclave `small` deployment.')
param smallModelVersion string

@description('Capacity of the enclave `small` deployment (K TPM).')
param enclaveModelCapacity int

@description('Deployment SKU.')
param modelSkuName string

@description('Object ID of the deployer (seeding of the enclave storage, R17).')
param principalId string

@description('Principal type of the deployer.')
@allowed(['User', 'ServicePrincipal'])
param principalType string

var appName = 'ca-design-agent-${resourceToken}'

resource designAgentIdentity 'Microsoft.ManagedIdentity/userAssignedIdentities@2024-11-30' = {
  name: 'id-design-agent-${resourceToken}'
  location: location
  tags: tags
}

var designAgent identityInfo = {
  id: designAgentIdentity.id
  name: designAgentIdentity.name
  clientId: designAgentIdentity.properties.clientId
  principalId: designAgentIdentity.properties.principalId
}

module storage 'storage.bicep' = {
  name: 'enclave-storage'
  params: {
    location: location
    resourceToken: resourceToken
    tags: tags
    designAgentPrincipalId: designAgent.principalId
    principalId: principalId
    principalType: principalType
  }
}

module foundry 'foundry.bicep' = {
  name: 'enclave-foundry'
  params: {
    location: location
    resourceToken: resourceToken
    tags: tags
    modelName: smallModelName
    modelVersion: smallModelVersion
    modelCapacity: enclaveModelCapacity
    modelSkuName: modelSkuName
    designAgentPrincipalId: designAgent.principalId
  }
}

module containerEnv '../shared/container-env.bicep' = {
  name: 'enclave-environment'
  params: {
    location: location
    tags: tags
    name: 'cae-enclave-${resourceToken}'
    logAnalyticsWorkspaceName: logAnalyticsWorkspaceName
    logAnalyticsResourceGroupName: towerResourceGroupName
  }
}

// R01 (cross-RG): id-design-agent pulls images from the tower registry.
module acrPull '../shared/role-assignment.bicep' = {
  name: 'acrpull-design-agent-${resourceToken}'
  scope: resourceGroup(towerResourceGroupName)
  params: {
    principalId: designAgent.principalId
    roleDefinitionId: roles.acrPull
    registryName: registryName
  }
}

var designAgentEnv envVar[] = [
  { name: 'APPLICATIONINSIGHTS_CONNECTION_STRING', value: appInsightsConnectionString }
  { name: 'AZURE_TENANT_ID', value: tenant().tenantId }
  { name: 'AZURE_CLIENT_ID', value: designAgent.clientId }
  { name: 'AUTH_MODE', value: 'entra' }
  { name: 'LLM_MODE', value: llmMode }
  { name: 'DATA_BACKEND', value: 'azure' }
  { name: 'API_AUDIENCE', value: '${enclaveAppIdUri},${enclaveClientId}' }
  { name: 'ALLOWED_CLIENT_IDS', value: orchestratorClientId }
  { name: 'ENCLAVE_BLOB_ENDPOINT', value: storage.outputs.blobEndpoint }
  { name: 'AZURE_OPENAI_ENDPOINT', value: foundry.outputs.openAiEndpoint }
  { name: 'SMALL_MODEL_DEPLOYMENT', value: 'small' }
  { name: 'LLM_TIMEOUT_SECONDS', value: '20' }
  { name: 'PUBLIC_BASE_URL', value: 'https://${appName}.${containerEnv.outputs.defaultDomain}' }
]

module app '../shared/container-app.bicep' = {
  name: 'design-agent-app'
  params: {
    location: location
    tags: tags
    name: appName
    serviceName: 'design-agent'
    environmentId: containerEnv.outputs.id
    exists: designAgentExists
    registryServer: registryServer
    identities: [
      designAgent
    ]
    externalIngress: true
    targetPort: 8081
    cpu: '0.5'
    memory: '1Gi'
    env: designAgentEnv
  }
  dependsOn: [
    acrPull
  ]
}

output designAgentUrl string = 'https://${app.outputs.fqdn}/'
output blobEndpoint string = storage.outputs.blobEndpoint
output storageName string = storage.outputs.name
output designAgentPrincipalId string = designAgent.principalId
