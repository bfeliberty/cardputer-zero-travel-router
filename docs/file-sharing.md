# Share a folder with travel devices

In **Private router** mode, the Cardputer can serve one folder to devices on its private Wi-Fi or wired output. Clients open a browser address or scan a QR code. Choose **Read only** for downloads or **Upload & download** to accept new files.

| Folder location | What needs to be online |
| --- | --- |
| Cardputer's SD card or an attached USB drive | A running private router session. File transfers stay on its private network. Home VPN is optional. |
| A folder on a Windows PC | The private router with **Home VPN** connected, plus an awake Windows host on the same Tailscale network. The file host can be the exit node or a separate PC. |

## Share an SD or USB folder

1. Open **Connection options → File sharing** before starting, or **Settings → File sharing** while routing.
2. Select **Choose folder**. For SD, choose **Travel Share** or another subfolder inside the regular user's home directory. For USB, select the volume, mount it if prompted, and open the folder you want. Select **Use this folder**.
3. Highlight **Access mode**, select **Read only** or **Upload & download**, and choose **Apply settings**. Start the router if it is stopped.
4. Connect a phone or laptop to the private output. On the Cardputer open **Connection info → File share → Show QR code**, or type the displayed address on the client. The address may resemble `http://192.168.73.1:8080/`. Use the on-screen address for your session.

The browser uses local HTTP, and any connected private client can use the chosen access mode. To upload, open the destination folder in the browser, choose your files and select **Upload**. If a filename already exists, rename the incoming file and try again. To finish, choose **Access mode → Off** and **Apply settings**. Use **Eject USB volume** before unplugging shared USB storage.

## Host a Windows folder over Tailscale

### Prepare the Windows PC

1. Set up [Home VPN](home-vpn.md) and sign the Windows file host into the same tailnet. If you use custom Tailscale grants or ACLs, allow the Cardputer to reach this host on TCP **445**. This setup uses the Tailscale address and needs no port forwarding on your home router. [Tailscale file-server guide](https://tailscale.com/docs/use-cases/personal-or-at-home-use/access-nas-media-file-servers?tab=windows)
2. Create an empty data folder on a local NTFS drive, for example `C:\TravelShare`. Choose a folder you want all of your private router clients to be able to access. The helper supports regular folders and checks the Windows Server service, SMB encryption settings and required PowerShell modules.
3. Open **64-bit PowerShell as administrator** in the directory containing the [Windows setup helper](../source/Set-Up-Home-Share.ps1). Use the following example to preview the setup. Enter the Cardputer's Tailscale device name and its **own** IPv4 from `tailscale ip -4` on the Cardputer.

```powershell
$options = @{
    Folder        = 'C:\TravelShare'
    CardputerName = (Read-Host 'Cardputer name shown in Tailscale')
    CardputerIP   = (Read-Host 'Cardputer Tailscale IPv4')
    ShareName     = 'TravelFiles'
    AccountName   = 'trfiles'
    Access        = 'ReadOnly'
}
.\Set-Up-Home-Share.ps1 @options -WhatIf
```

For uploads, set `Access` to `'ReadWrite'` before running the preview. For a folder that already contains data, review the folder and its permissions, then set `$options.ShareExistingContents = $true` and repeat the preview. This grants the new account inheritable access to the selected contents.

4. Review the folder, addresses and permissions shown in the preview. Apply the same options, confirm, and enter a **new password for the dedicated Windows account** when prompted.

```powershell
.\Set-Up-Home-Share.ps1 @options
```

The helper creates a local standard user, sets NTFS and share permissions, publishes an encrypted SMB share and adds a Windows Firewall rule for TCP 445 on the PC's Tailscale interface from the single Cardputer address. Any existing Windows firewall rules also apply. Review broader SMB rules separately if the PC already serves other shares. [Microsoft SMB share settings](https://learn.microsoft.com/powershell/module/smbshare/new-smbshare)

### Save the profile on the Cardputer

With Home VPN set up, open **File sharing → Choose folder → Home PC (Tailscale) → Add PC share**. Use the helper's output for the fields below.

| App field | Value |
| --- | --- |
| Profile name | A label you will recognize, such as `Home desktop` |
| Tailscale IPv4 | The **Windows file host's** Tailscale IPv4 printed by the helper |
| Windows share name | The SMB name, such as `TravelFiles`. Windows can use this name for the folder `C:\TravelShare`. |
| Windows username | The printed PC-qualified username, such as `HOMEPC\trfiles` |
| Password | The dedicated account password you entered during setup |

Choose **Save profile → Use this folder**. Select **Read only** or **Upload & download**, then **Apply settings**. Open **Connection info → File share** on the Cardputer and use its QR or address on a connected device. For uploads, both the Windows helper and the Cardputer must allow writing. Test with a small file and open it directly in the Windows folder.

The Cardputer stores the SMB password in a root-only file on its SD card without at-rest encryption. Use the dedicated account for this share. To forget a host, select **File sharing → Saved PC shares → [profile] → Delete profile** and confirm. This works while the PC is offline and removes the login from the Cardputer. Retire the Windows share and account separately if you no longer need them.

## If it doesn't connect

| What you see | What to check |
| --- | --- |
| **Private LAN port 8080 … in use** | Highlight **Browser port**, press **C** or **Right** once for **8081**, then select **Apply settings**. Press **Enter** on Browser port to type another available port from 1024 to 65535. Use the updated address and QR under **Connection info → File share**. Windows still uses SMB port 445. |
| **VPN BLOCKED** or the host is unavailable | Check that the exit node and file host are awake and signed in. Check **Settings → Home VPN → Connection details**. From the Cardputer, `tailscale ping <file-host-Tailscale-IP>` tests the peer path. |
| PC unreachable on **SMB port 445** | Check the tailnet's access policy, the Windows Server service, and the inbound rule for the Cardputer's current Tailscale address. |
| Cannot open the Windows share | Check the share name, PC-qualified username and password. In elevated PowerShell on the host, run `Get-SmbShare -Name TravelFiles \| Select-Object Name,Path,EncryptData` and `Get-SmbShareAccess -Name TravelFiles`. Substitute your share name. The path should be your chosen folder, encryption should be `True`, and the dedicated user should have `Read` or `Change`. |

For the specific error during a session, open **Settings → File sharing → File share status**. Keep passwords and unredacted network details out of public issue reports.
