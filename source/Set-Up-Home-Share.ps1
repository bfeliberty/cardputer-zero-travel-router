#requires -Version 5.1
[CmdletBinding(SupportsShouldProcess, ConfirmImpact='High')]
param(
    [Parameter(Mandatory)][string]$Folder,
    [string]$CardputerIP,
    [ValidatePattern('^[A-Za-z][A-Za-z0-9_-]{0,39}$')][string]$ShareName = 'TravelFiles',
    [ValidatePattern('^[A-Za-z][A-Za-z0-9_-]{0,19}$')][string]$AccountName = 'trfiles',
    [ValidateSet('ReadOnly','ReadWrite')][string]$Access = 'ReadOnly',
    [Parameter(Mandatory)][ValidateNotNullOrEmpty()][string]$CardputerName,
    [switch]$ShareExistingContents
)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
$marker = "Travel Router home share $ShareName"
$ruleName = "TravelRouter-SMB-$ShareName"

function Get-TailnetIPv4([string]$Value) {
    $ip = [Net.IPAddress]::Parse($Value)
    $bytes = $ip.GetAddressBytes()
    if ($ip.ToString() -cne $Value -or $bytes.Count -ne 4 -or $bytes[0] -ne 100 -or
            $bytes[1] -lt 64 -or $bytes[1] -gt 127) { throw "Expected a Tailscale IPv4 address. Received '$Value'." }
    return $ip.ToString()
}

function Show-Profile {
    Write-Host "PC label         $env:COMPUTERNAME"
    Write-Host "Tailscale IPv4   $serverIP"
    Write-Host "Windows share    $ShareName"
    Write-Host "Windows username $identity"
    Write-Host "Windows password Use the dedicated account password on the Cardputer."
    Write-Host "Local folder     $($item.FullName)"
    Write-Host "Permissions      $Access"
}

function Test-SingleAddress($Addresses, [string]$Expected) {
    return (@($Addresses).Count -eq 1 -and (@($Addresses)[0] -in @($Expected, "$Expected/32", "$Expected/255.255.255.255")))
}

if (-not [Environment]::Is64BitProcess) { throw 'Run 64-bit PowerShell as administrator.' }
$windowsUser = [Security.Principal.WindowsIdentity]::GetCurrent()
$principal = [Security.Principal.WindowsPrincipal]::new($windowsUser)
if (-not $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
    throw 'Open PowerShell with Run as administrator on the Windows PC hosting the folder.'
}
foreach ($name in 'Get-LocalUser','New-LocalUser','Get-SmbServerConfiguration','New-SmbShare','New-NetFirewallRule') {
    if (-not (Get-Command $name -ErrorAction SilentlyContinue)) { throw "This Windows installation needs the $name cmdlet." }
}
if ((Get-Service -Name LanmanServer).Status -ne 'Running') {
    throw 'Start the Windows Server service (LanmanServer) for file sharing, then rerun setup.'
}
$smb = Get-SmbServerConfiguration
if (-not $smb.EnableSMB2Protocol -or -not $smb.RejectUnencryptedAccess) {
    throw 'Review the SMB2/3 and RejectUnencryptedAccess server settings in the guide before setting up the share.'
}

$cli = Join-Path $env:ProgramFiles 'Tailscale\tailscale.exe'
if (-not (Test-Path -LiteralPath $cli -PathType Leaf)) { throw 'Install Tailscale for Windows and sign in.' }
$stateText = & $cli status --json
if ($LASTEXITCODE -ne 0) { throw 'Tailscale could not read the current connection.' }
$state = ($stateText -join [Environment]::NewLine) | ConvertFrom-Json
if ($state.BackendState -ne 'Running') { throw 'Connect Tailscale on this PC and rerun setup.' }
$localV4 = @($state.Self.TailscaleIPs | Where-Object { $_ -notmatch ':' })
if ($localV4.Count -ne 1) { throw 'Expected one IPv4 address on this PC from Tailscale.' }
$serverIP = Get-TailnetIPv4 $localV4[0]
$peers = @($state.Peer.PSObject.Properties.Value | Where-Object {
    $_.HostName -eq $CardputerName -or ($_.DNSName -split '\.')[0] -eq $CardputerName
})
if ($CardputerIP) {
    $peers = @($peers | Where-Object { $_.TailscaleIPs -contains $CardputerIP })
}
if ($peers.Count -ne 1) {
    throw "Cannot identify a single peer named '$CardputerName'. Check Tailscale Machines, then supply -CardputerIP and the matching -CardputerName."
}
$peerV4 = @($peers[0].TailscaleIPs | Where-Object { $_ -notmatch ':' })
if ($peerV4.Count -ne 1) { throw "Check the IPv4 address for $CardputerName in Tailscale Machines." }
$peerIP = Get-TailnetIPv4 $peerV4[0]
if ($peerIP -eq $serverIP -or ($CardputerIP -and $CardputerIP -cne $peerIP)) {
    throw "The local PC and the Cardputer must have different Tailscale IPv4 addresses. Check the named peers."
}
$assigned = @(Get-NetIPAddress -AddressFamily IPv4 -IPAddress $serverIP)
if ($assigned.Count -ne 1) { throw 'Unable to identify the Tailscale IPv4 interface.' }
$interface = $assigned[0].InterfaceAlias
if ([string]::IsNullOrWhiteSpace($interface) -or $interface.IndexOfAny([char[]]'*?[]') -ge 0) {
    throw 'Cannot bind the firewall rule to a literal interface name.'
}

$item = Get-Item -LiteralPath $Folder -Force
if ($item -isnot [IO.DirectoryInfo] -or $item.FullName -notmatch '^[a-zA-Z]:\\' -or -not $item.Parent) {
    throw 'Choose an existing folder on a local NTFS drive, below the root.'
}
$volume = Get-Volume -DriveLetter $item.Root.Name.Substring(0,1)
if ($volume.FileSystemType -ne 'NTFS') { throw 'Choose an NTFS folder for per-account file permissions.' }
$protected = @($env:windir, $env:ProgramFiles, ${env:ProgramFiles(x86)}, $env:ProgramData) | Where-Object { $_ }
$usersRoot = Split-Path -LiteralPath $env:USERPROFILE
$parent = $item
while ($parent) {
    if (($parent.Attributes -band [IO.FileAttributes]::ReparsePoint) -or $protected -contains $parent.FullName) {
        throw 'Choose an ordinary data folder outside Windows system and application directories.'
    }
    $parent = $parent.Parent
}
if ($item.FullName -eq $usersRoot -or $item.Parent.FullName -eq $usersRoot) {
    throw 'Choose a folder below a user profile or a separate data folder.'
}

$identity = "$env:COMPUTERNAME\$AccountName"
$rights = if ($Access -eq 'ReadWrite') { [Security.AccessControl.FileSystemRights]::Modify }
          else { [Security.AccessControl.FileSystemRights]::ReadAndExecute }
$shareRight = if ($Access -eq 'ReadWrite') { 'Change' } else { 'Read' }
$inherit = [Security.AccessControl.InheritanceFlags]'ContainerInherit, ObjectInherit'
$user = Get-LocalUser -Name $AccountName -ErrorAction SilentlyContinue
$share = Get-SmbShare -Name $ShareName -ErrorAction SilentlyContinue
$firewall = Get-NetFirewallRule -Name $ruleName -PolicyStore PersistentStore -ErrorAction SilentlyContinue
if ($user -or $share -or $firewall) {
    if (-not ($user -and $share -and $firewall) -or $user.Description -ne $marker -or
            $share.Description -ne $marker -or $firewall.Description -ne $marker -or
            -not $user.Enabled -or $share.Path -ne $item.FullName -or -not $share.EncryptData) {
        throw 'The account, share or firewall rule already exists with different settings. Review it using the guide.'
    }
    $adminMembers = @(Get-LocalGroupMember -SID 'S-1-5-32-544')
    if ($adminMembers.SID.Value -contains $user.SID.Value) {
        throw 'This share account has administrator privileges. Use a dedicated standard account.'
    }
    $accessRows = @(Get-SmbShareAccess -Name $ShareName)
    $port = $firewall | Get-NetFirewallPortFilter
    $addr = $firewall | Get-NetFirewallAddressFilter
    $adapter = $firewall | Get-NetFirewallInterfaceFilter
    $aces = @((Get-Acl -LiteralPath $item.FullName).GetAccessRules($true, $false, [Security.Principal.SecurityIdentifier]) |
        Where-Object { $_.IdentityReference.Value -eq $user.SID.Value })
    $expectedRule = [Security.AccessControl.FileSystemAccessRule]::new(
        $user.SID,$rights,$inherit,[Security.AccessControl.PropagationFlags]::None,[Security.AccessControl.AccessControlType]::Allow)
    if ($accessRows.Count -ne 1 -or $accessRows[0].AccountName -ne $identity -or
            $accessRows[0].AccessControlType -ne 'Allow' -or $accessRows[0].AccessRight -ne $shareRight -or
            $firewall.Enabled -ne 'True' -or $firewall.Direction -ne 'Inbound' -or $firewall.Action -ne 'Allow' -or
            $port.Protocol -notin @('TCP','6') -or (@($port.LocalPort) -join ',') -ne '445' -or
            (@($adapter.InterfaceAlias) -join ',') -ne $interface -or
            -not (Test-SingleAddress @($addr.LocalAddress) $serverIP) -or
            -not (Test-SingleAddress @($addr.RemoteAddress) $peerIP) -or $aces.Count -ne 1 -or
            $aces[0].AccessControlType -ne 'Allow' -or $aces[0].InheritanceFlags -ne $inherit -or
            $aces[0].PropagationFlags -ne 'None' -or $aces[0].FileSystemRights -ne $expectedRule.FileSystemRights) {
        throw 'Existing permissions differ from the requested settings. Inspect the share before making changes.'
    }
    Write-Host 'This share already has the requested configuration.'
    Show-Profile
    return
}
if (Get-ChildItem -LiteralPath $item.FullName -Force | Select-Object -First 1) {
    if (-not $ShareExistingContents) {
        throw 'This folder already contains data. Review the Existing files section in the guide before sharing it.'
    }
    Write-Host 'The account will receive an inheritable permission on the selected folder and its existing contents.'
}

Write-Host "New encrypted SMB share on $env:COMPUTERNAME"
Write-Host "Local account $identity with $Access on $($item.FullName)"
Write-Host "Inbound TCP 445 on $interface ($serverIP) from $CardputerName ($peerIP) only for this rule."
if (-not $PSCmdlet.ShouldProcess($item.FullName,"Create account $AccountName, grant folder access, add a firewall rule and share $ShareName")) { return }
$password = Read-Host "New password for dedicated local user $AccountName" -AsSecureString
if ($password.Length -eq 0) { throw 'The dedicated account requires a password.' }
$grant = $null
$newUser = $null
$newFirewall = $false
$newShare = $false
try {
    $newUser = New-LocalUser -Name $AccountName -Password $password -Description $marker
    $grant = [Security.AccessControl.FileSystemAccessRule]::new(
        $newUser.SID,$rights,$inherit,[Security.AccessControl.PropagationFlags]::None,[Security.AccessControl.AccessControlType]::Allow)
    $acl = Get-Acl -LiteralPath $item.FullName
    $acl.AddAccessRule($grant)
    Set-Acl -LiteralPath $item.FullName -AclObject $acl
    $filter = @{
        Name=$ruleName; DisplayName=$marker; Description=$marker; Direction='Inbound'; Action='Allow'
        Enabled='True'; Protocol='TCP'; LocalPort=445; LocalAddress=$serverIP
        RemoteAddress="$peerIP/32"; InterfaceAlias=$interface; Profile='Any'; PolicyStore='PersistentStore'
    }
    $null = New-NetFirewallRule @filter
    $newFirewall = $true
    $params = @{
        Name=$ShareName; Path=$item.FullName; EncryptData=$true; Description=$marker
        CachingMode='None'; FolderEnumerationMode='AccessBased'
    }
    $params["${shareRight}Access"] = $identity
    $null = New-SmbShare @params
    $newShare = $true
    Show-Profile
} catch {
    $failure = $_
    if ($newShare) { try { Remove-SmbShare -Name $ShareName -Force -Confirm:$false } catch { Write-Warning $_ } }
    if ($newFirewall) { try { Remove-NetFirewallRule -Name $ruleName -PolicyStore PersistentStore } catch { Write-Warning $_ } }
    if ($grant) {
        try {
            $acl = Get-Acl -LiteralPath $item.FullName
            $acl.RemoveAccessRuleSpecific($grant)
            Set-Acl -LiteralPath $item.FullName -AclObject $acl
        } catch { Write-Warning $_ }
    }
    if ($newUser) { try { Remove-LocalUser -SID $newUser.SID -Confirm:$false } catch { Write-Warning $_ } }
    throw $failure
} finally {
    $password.Dispose()
}
