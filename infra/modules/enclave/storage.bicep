// Enclave storage account (08 §3.8): design data of the enclave, readable only by id-design-agent
// (R15, R16) and the deployer (R17, seeding by postprovision.py). SEC-05.
import { roles } from '../shared/types.bicep'

@description('Azure region.')
param location string

@description('Resource token (13 characters).')
@minLength(13)
@maxLength(13)
param resourceToken string

@description('Tags of every resource.')
param tags object

@description('Principal ID of id-design-agent (R15 reader on the account, R16 contributor on impact-summaries).')
param designAgentPrincipalId string

@description('Object ID of the deployer (R17, seeding).')
param principalId string

@description('Principal type of the deployer.')
@allowed(['User', 'ServicePrincipal'])
param principalType string

// Read-only containers (seeded by postprovision.py); impact-summaries is declared on its own below.
var containerNames = [
  'change-orders'
  'design-extracts'
  'reference'
]

resource storage 'Microsoft.Storage/storageAccounts@2025-01-01' = {
  name: 'stenc${resourceToken}'
  location: location
  tags: tags
  kind: 'StorageV2'
  sku: {
    name: 'Standard_LRS'
  }
  properties: {
    allowSharedKeyAccess: false
    allowBlobPublicAccess: false
    minimumTlsVersion: 'TLS1_2'
    supportsHttpsTrafficOnly: true
  }
}

resource blobService 'Microsoft.Storage/storageAccounts/blobServices@2025-01-01' = {
  parent: storage
  name: 'default'
}

resource containers 'Microsoft.Storage/storageAccounts/blobServices/containers@2025-01-01' = [
  for containerName in containerNames: {
    parent: blobService
    name: containerName
    properties: {
      publicAccess: 'None'
    }
  }
]

// Deployed here rather than referenced as `existing`: ARM rejects a template that declares the same container twice.
resource impactSummaries 'Microsoft.Storage/storageAccounts/blobServices/containers@2025-01-01' = {
  parent: blobService
  name: 'impact-summaries'
  properties: {
    publicAccess: 'None'
  }
}

// R15
resource designAgentReader 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  scope: storage
  name: guid(storage.id, designAgentPrincipalId, roles.storageBlobDataReader)
  properties: {
    principalId: designAgentPrincipalId
    principalType: 'ServicePrincipal'
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', roles.storageBlobDataReader)
  }
}

// R16: write access is limited to the impact-summaries container.
resource designAgentWriter 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  scope: impactSummaries
  name: guid(impactSummaries.id, designAgentPrincipalId, roles.storageBlobDataContributor)
  properties: {
    principalId: designAgentPrincipalId
    principalType: 'ServicePrincipal'
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', roles.storageBlobDataContributor)
  }
}

// R17
resource deployerContributor 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  scope: storage
  name: guid(storage.id, principalId, roles.storageBlobDataContributor)
  properties: {
    principalId: principalId
    principalType: principalType
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', roles.storageBlobDataContributor)
  }
}

output name string = storage.name
output blobEndpoint string = storage.properties.primaryEndpoints.blob
