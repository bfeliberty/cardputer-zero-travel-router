# Use a Windows folder with Travel Router

Your gaming PC can host a folder that opens in the same browser page as an SD or USB folder. Upload a file through the Cardputer and it appears in that folder on the PC. At home, open the ordinary folder in File Explorer. Each home PC can host its own folder, and Travel Router uses one selected folder at a time.

## Prepare each PC

1. On the Windows 10/11 PC you own or administer, sign in to Tailscale on the same tailnet as the Cardputer. The PC must be awake and connected while serving files. **Run unattended** in Tailscale is useful if you want access after restarting or signing out. Your gaming PC can also serve as the exit node. Other file-host PCs only need a connection to the tailnet.
2. In Tailscale's **Machines** list, find your Cardputer and copy *the Cardputer's* Tailscale IPv4 address. The setup helper uses that address for the source of its Windows firewall rule. If you use custom Tailscale grants or ACLs, allow the Cardputer to reach the chosen PC on TCP port 445. Public port forwarding on your home router is unnecessary. [Tailscale guide to file shares](https://tailscale.com/docs/use-cases/personal-or-at-home-use/access-nas-media-file-servers?tab=windows)
3. In File Explorer, create a dedicated empty folder on a local NTFS drive, for example `D:\TravelFiles`. If you have just a C drive, use a folder in your local Documents or another data directory. Cloud placeholders, redirected folders and junctions are unsuitable for the helper. See **Existing files** below for a folder that already holds data.
4. Extract the release ZIP on this PC. Open **64-bit PowerShell as administrator** in the extracted folder. Windows must provide the LocalAccounts, SmbShare and NetSecurity cmdlets and the Server service. If a cmdlet is missing in PowerShell 7, try the built-in 64-bit Windows PowerShell. Check with the administrator before configuring an organization-managed PC.

## Run the setup helper

For a new, empty folder at `C:\TravelFiles`, use this command in the elevated PowerShell window. The helper finds the Tailscale address for the named Cardputer and shows it before applying changes. Enter the actual folder you created. **ReadWrite** permits browser uploads. For downloads only, choose **ReadOnly**.

```powershell
.\Set-Up-Home-Share.ps1 -Folder 'C:\TravelFiles' -CardputerName (Read-Host 'Cardputer name in Tailscale') -Access ReadWrite
```

For a preview or custom names, use the following settings. Enter the Cardputer hostname as it appears in Tailscale. An explicit `CardputerIP` verifies the exact device if multiple names match.

```powershell
$options = @{
    Folder      = 'D:\TravelFiles'
    CardputerName = (Read-Host 'Cardputer name in Tailscale')
    CardputerIP = (Read-Host 'Cardputer Tailscale IPv4 address')
    ShareName   = 'TravelFiles'
    AccountName = 'trfiles'
    Access      = 'ReadWrite'
}
.\Set-Up-Home-Share.ps1 @options -WhatIf
```

Review the folder, permission and source address. To apply the displayed plan, run the next line, confirm, then type a new password for the dedicated local account in the masked prompt. Keep that password for the Cardputer. It is separate from your Windows login and Windows Hello PIN. If Windows blocks this downloaded script, review it, right-click **Set-Up-Home-Share.ps1 → Properties → Unblock**, and run the command again.

```powershell
.\Set-Up-Home-Share.ps1 @options
```

The helper creates a standard local account and grants it read-and-execute or modify permission for the chosen folder and its children. It creates an encrypted SMB 3 share with the corresponding read or change permission. Its inbound TCP 445 rule matches the PC's Tailscale interface and address and the single Cardputer peer. The helper checks for name conflicts before making changes. Repeating a successful setup with matching settings prints the profile again.

Windows applies all enabled firewall rules. An existing broad inbound SMB allow rule can independently permit other devices to connect to the SMB server. Review **Windows Defender Firewall with Advanced Security → Inbound Rules** if you already use Windows file sharing. Check enabled rules covering TCP 445 and their interfaces, address scopes and active profiles. Preserve rules used by your other shares. The encrypted share also requires the dedicated account. [Windows firewall rules](https://learn.microsoft.com/windows/security/operating-system-security/network-security/windows-firewall/rules) · [Microsoft SMB share settings](https://learn.microsoft.com/powershell/module/smbshare/new-smbshare)

### Existing files

For an empty folder, you can copy existing files into it after setup. To share an existing data folder in place, review its contents and permissions first, set `Folder` in `$options` to its path, then add `-ShareExistingContents` to both helper commands. This explicitly authorizes an inheritable account permission on that folder. Children with permission inheritance disabled may need an individual grant in **Properties → Security**. Windows also sometimes preserves old permissions when moving files on the same disk. Copy a test file in first and verify it through the browser.

## Add the PC on the Cardputer

1. In **Private router** mode, turn on **Home VPN** and select your exit node. Open **Connection options → File sharing** before starting, or **Settings → File sharing** while running. Open **Choose folder → Home PC (Tailscale) → Add PC share**.
2. Use the helper's output for the host IP, share and username. Type the dedicated account password on the Cardputer. The app saves the password unencrypted in a root-only file on the Cardputer's SD card, and **Delete profile** removes the saved login. For example, a profile labeled **Gaming PC** could use the gaming PC's Tailscale IPv4, Windows share **TravelFiles**, and username **HOMEPC\trfiles**. The Windows folder path and the share name are separate values.
3. Select **Save profile** and **Use this folder**, choose **Read only** or **Upload & download**, then select **Apply settings**. Start the private connection if it is stopped. Both Windows and the Cardputer have to permit writes for an upload to succeed.
4. Connect a phone or laptop to the private Wi-Fi or private Ethernet output. Open **Connection info → File share** on the Cardputer, then scan **Show QR code** or type the address in the browser. The Cardputer retrieves the files over encrypted SMB through Tailscale. The browser uses local HTTP between the connected device and the Cardputer. Devices you connect to the private outputs can use the chosen folder while sharing is active.
5. To add another PC, run the helper on that PC with the same Cardputer source IP and give its profile a distinct label on the Cardputer. Each PC prints its own destination IP. When using local SD or USB storage, the selected folder and its transfers are on the Cardputer.

To forget a saved PC, open **File sharing → Saved PC shares**, select its name, choose **Delete profile**, and confirm. You can do this while the PC is offline. If that profile is currently serving files, deletion also stops that file share. Your Windows folder and its files stay on the PC.

## Verify or troubleshoot

If Travel Router reports that private LAN port 8080 is in use, open **Settings → File sharing → Browser port** on the running Cardputer, enter **8081** or another available port, press **Enter**, then choose **Apply settings**. Open **Connection info → File share** to scan the updated QR code. This setting controls the browser address your devices use on the travel network. The PC continues using SMB on TCP port 445 over Tailscale.

On the PC, these read-only commands check the share, access rule, and active SMB session. Use your chosen share name. Run the session check after opening the browser share from a connected device.

```powershell
$shareName = 'TravelFiles'
$shareAccount = 'trfiles'
Get-SmbShare -Name $shareName | Select-Object Name,Path,EncryptData
Get-SmbShareAccess -Name $shareName
Get-NetFirewallRule -Name "TravelRouter-SMB-$shareName" | Get-NetFirewallAddressFilter
Get-SmbSession | Select-Object ClientComputerName,ClientUserName,Dialect,Encrypted
```

- **Host unavailable.** Confirm the IP belongs to the intended PC, Tailscale is signed in on both ends, Home VPN is ready, the PC is awake and the Server service is running. From the Cardputer, `tailscale ping <PC-Tailscale-IP>` checks the peer path. A successful ping still requires a tailnet policy and effective Windows firewall rules that permit TCP 445.
- **Access denied.** Verify the share name, local username and account password. Confirm access to the actual folder under **Properties → Security** and review the SMB share permissions. To update the dedicated account password, run `Set-LocalUser -Name $shareAccount -Password (Read-Host -AsSecureString 'New share account password')` on the PC. Turn file sharing off and apply before editing the saved profile on the Cardputer.
- **Encryption check fails.** Inspect `Get-SmbServerConfiguration | Select-Object EnableSMB2Protocol,RejectUnencryptedAccess`. The helper expects both values to be true. Changes to these are PC-wide and can affect older shares. [Microsoft SMB encryption guidance](https://learn.microsoft.com/en-us/troubleshoot/windows-server/networking/negotiate-session-setup-tree-connect-fails)
- **Verify both access modes.** In **Read only**, download a test file. For **Upload & download** with Windows write access, upload a small new file and open it directly on the PC. Select **Off** on the Cardputer to close browser access while retaining the saved profile.

## Remove a share

Stop or switch the Cardputer file share first, then check the share path and access with the commands above. In an elevated PowerShell on the host PC, remove the share and its named firewall rule. Removing an SMB share leaves its files in the local folder.

```powershell
Remove-SmbShare -Name $shareName -Confirm
Remove-NetFirewallRule -Name "TravelRouter-SMB-$shareName" -Confirm
```

In the folder's **Properties → Security → Advanced**, remove the explicit permission entry for the dedicated account. If this account was created only for this folder, remove it with `Remove-LocalUser -Name $shareAccount -Confirm`. The same checks apply after an interrupted setup. Resolve any matching leftover account, share or rule before running setup again. Remove the corresponding saved profile from the Cardputer if you retire the PC.
