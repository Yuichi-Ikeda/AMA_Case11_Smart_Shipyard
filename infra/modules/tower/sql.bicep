// Azure SQL logical server (Entra-only) and the ledger database (08 §3.3, SEC-01).
// The ledger table and the database user of id-commit-api are created by infra/hooks/postprovision.py.

@description('Azure region.')
param location string

@description('Resource token (13 characters).')
@minLength(13)
@maxLength(13)
param resourceToken string

@description('Tags of every resource.')
param tags object

@description('Object ID of the deployer (Entra administrator of the server).')
param principalId string

@description('Principal type of the deployer.')
@allowed(['User', 'ServicePrincipal'])
param principalType string

@description('Login name shown for the Entra administrator (deployer UPN or azd-deployer).')
param administratorLogin string

resource server 'Microsoft.Sql/servers@2023-08-01' = {
  name: 'sql-${resourceToken}'
  location: location
  tags: tags
  properties: {
    minimalTlsVersion: '1.2'
    publicNetworkAccess: 'Enabled'
    administrators: {
      administratorType: 'ActiveDirectory'
      azureADOnlyAuthentication: true
      login: administratorLogin
      sid: principalId
      tenantId: tenant().tenantId
      // The SQL API names a service principal administrator 'Application'.
      principalType: principalType == 'User' ? 'User' : 'Application'
    }
  }
}

// Lets the Flex Consumption function app (no fixed outbound IP) reach the server. The 0.0.0.0 range, not the name,
// allows connections from Azure; the portal's name AllowAllWindowsAzureIps contains the reserved word WINDOWS (08 §2.2).
resource allowAzure 'Microsoft.Sql/servers/firewallRules@2023-08-01' = {
  parent: server
  name: 'AllowAzureServices'
  properties: {
    startIpAddress: '0.0.0.0'
    endIpAddress: '0.0.0.0'
  }
}

resource database 'Microsoft.Sql/servers/databases@2023-08-01' = {
  parent: server
  name: 'shipyard-ledger'
  location: location
  tags: tags
  sku: {
    name: 'Basic'
    tier: 'Basic'
  }
  properties: {
    maxSizeBytes: 2147483648
    zoneRedundant: false
  }
}

output serverName string = server.name
output serverFqdn string = server.properties.fullyQualifiedDomainName
output databaseName string = database.name
