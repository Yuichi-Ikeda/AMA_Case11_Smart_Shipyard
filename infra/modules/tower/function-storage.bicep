// Storage account of the Functions hosts and deployment packages (08 §3.6, R14).
import { roles } from '../shared/types.bicep'

@description('Azure region.')
param location string

@description('Resource token (13 characters).')
@minLength(13)
@maxLength(13)
param resourceToken string

@description('Tags of every resource.')
param tags object

@description('Principal IDs of the function app identities (id-yard-tools, id-commit-api).')
param functionPrincipalIds string[]

var deploymentContainers = [
  'deploy-yard-tools'
  'deploy-commit-api'
]

var functionRoles = [
  roles.storageBlobDataOwner
  roles.storageQueueDataContributor
  roles.storageTableDataContributor
]

resource storage 'Microsoft.Storage/storageAccounts@2025-01-01' = {
  name: 'st${resourceToken}'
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
    defaultToOAuthAuthentication: true
    supportsHttpsTrafficOnly: true
  }
}

resource blobService 'Microsoft.Storage/storageAccounts/blobServices@2025-01-01' = {
  parent: storage
  name: 'default'
}

resource containers 'Microsoft.Storage/storageAccounts/blobServices/containers@2025-01-01' = [
  for container in deploymentContainers: {
    parent: blobService
    name: container
    properties: {
      publicAccess: 'None'
    }
  }
]

resource storageRoles 'Microsoft.Authorization/roleAssignments@2022-04-01' = [
  for assignment in flatten(map(
    functionPrincipalIds,
    functionPrincipalId => map(functionRoles, roleId => { principalId: functionPrincipalId, roleId: roleId })
  )): {
    scope: storage
    name: guid(storage.id, assignment.principalId, assignment.roleId)
    properties: {
      principalId: assignment.principalId
      principalType: 'ServicePrincipal'
      roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', assignment.roleId)
    }
  }
]

output name string = storage.name
output blobEndpoint string = storage.properties.primaryEndpoints.blob
