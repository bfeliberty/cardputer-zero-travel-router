# Travel Router 1.3.4 for Cardputer Zero

Text fields show an insertion caret. Fn+Z/C moves it left/right, Fn+K/N jumps to the start/end, and Fn+Backspace deletes the next character. Backspace deletes the previous character. Plain Z, C, K and N type letters. Esc cancels the edit. Passwords remain masked according to the field’s existing visibility setting.

Travel Router can create a private IPv4 network from a Wi-Fi or Ethernet connection, or extend an existing Ethernet LAN through a WPA2 hotspot. On Home, choose **Connection options → Network mode**. **Private router** is the default for new installs and upgrades from 1.1.10. Press **Tab** to see the connection map.

Home VPN is optional in private router mode. New installations and upgrades from 1.0.3 start in direct mode. When enabled, Home VPN routes Wi-Fi and wired client internet through a Tailscale exit node. The example screens use fictional network details.

## Install on the Cardputer

1. Set the physical USB switch to **Host** (right / down) so the USB radio and onboard Ethernet jack are available. Leave Ethernet unplugged during initial setup. Connect the T2UB Nano or the USB radio you plan to use.
2. Connect the Cardputer to an internet connection for Debian dependencies. Exit DualRadio and stop other hotspot, Wi-Fi monitoring or USB gadget apps. This package uses the drivers already installed. It does not build or install a BrosTrend driver.
3. Stop sharing and exit Travel Router on the Cardputer. In Windows, use **Extract All** on the release ZIP, then double-click **Install-on-BFCZ.cmd** from the extracted folder. Leave the Debian package beside the launcher. Enter your Cardputer SSH username and hostname or IPv4 address when asked. SSH prompts for credentials if needed. The launcher installs Travel Router and runs the hardware check.
4. Check that the hardware report shows the built-in Wi-Fi radio and any attached adapters. Open **Travel Router** in APPLaunch.

### Manual installation with PowerShell 7

As an alternative to the launcher, run these commands in PowerShell 7 from the extracted folder.

```powershell
$target = Read-Host 'Cardputer SSH target (username@hostname.local or username@IPv4)'
scp .\travelrouter_1.3.4-2_all.deb "${target}:"
if ($LASTEXITCODE -eq 0) {
    ssh -t "$target" "sudo apt install ./travelrouter_1.3.4-2_all.deb && sudo travelrouter-check"
}
```

The diagnostic lists drivers, NetworkManager ownership and available AP channels. It checks firewall and DHCP syntax. If the launcher list needs refreshing, reboot when convenient. Changing network roles may disconnect SSH.

The app needs a Debian-based Cardputer image with Python 3.11 or newer, NetworkManager and systemd. Apt installs its declared dependencies. Root runs the UI and session service. For launchers running as a normal administrator, the package grants the sudo group passwordless access to the fixed local display command with no arguments. No network-facing admin page is installed.

## Choose a setup

| Page | What you can do |
| --- | --- |
| Home before sharing | Choose **Input** or **Output** on the top row. **Connection options** and **Start connection** are on the bottom row. |
| Input | Choose the adapter that connects to the internet, then select its upstream Wi-Fi network if needed. |
| Output | Enable the Wi-Fi hotspot, Ethernet output, or both. Choose the adapter, private Wi-Fi name, password and hotspot band here. Ethernet shows **Used for internet** if it is already the input. |
| Connection options | Choose a network mode. In **Private router**, set internet checks, Home VPN, ad blocking and file sharing. The bottom row opens **All settings**. |
| All settings | Open the complete settings list, including the color scheme and Wi-Fi labels. |

On Home, move vertically with **F / X** and horizontally with **Z / C**, or use the arrow keys. Press **Enter** to open the selected tile. In a list, use **F / X** or Up/Down to select a row and **Esc** to return. Press **Tab** to switch from Home to the connection map, then to the client list. Check the roles before pressing **R** and confirming with Enter.

While sharing, Home offers four different actions.

| Home tile | What you can do during a session |
| --- | --- |
| Connection info | Open **Join Wi-Fi** for the hotspot QR code. Open **File share** for the selected folder, its browser address and its own QR code. Check the router IP, active ports, Ethernet cable state, internet details and portal help. |
| Settings | In **Private router**, change Home VPN, ad blocking, internet checks or file sharing while devices stay connected. In **Bridge to Ethernet network**, Home VPN and ad blocking are disabled. |
| Devices & info | See connected clients and the total WAN download and upload rates. Press Enter on a client for its details. |
| Stop connection | Review and confirm to stop sharing, restore the prior network connection and return to the app. Use this before changing network roles or hotspot credentials. |

In **Private router**, a successful live change reuses the hotspot, Ethernet bridge, private address range and DHCP leases. Wait for **Settings applied** and check the displayed mode. When you switch to Home VPN, client internet pauses until the home exit node and routes are ready.

Press **S** to open **All settings**. Select **Color scheme** and press Enter to cycle Teal, Amber, Ice blue, Lavender and Original. The change applies immediately, including during sharing. Teal is the fresh-install default. The setting is saved with your hotspot preferences.

Open **All settings → Wi-Fi labels** and use Left/Right or Z/C to choose how the radios appear. Friendly is the default.

| Display choice | Built-in radio | USB radio |
| --- | --- | --- |
| Friendly | Built-in Wi-Fi | USB Wi-Fi |
| Compact | INT-WiFi | EXT-WiFi |
| Linux names | The assigned interface name, for example `wlan0` | The assigned interface name, for example `wlan1` |

Friendly and Compact follow the detected hardware. If two USB radios are present, each label includes its Linux name so you can tell them apart. **Linux names** shows the interface names used by command-line diagnostics. Changing this preference keeps the same internet and hotspot adapters selected.

| Connection you have | Internet input | Hotspot | Wired output |
| --- | --- | --- | --- |
| Hotel Wi-Fi with a USB radio attached | USB Wi-Fi, preferably 5 GHz | Built-in 2.4 GHz | Select Ethernet if you also want a wired client |
| Hotel Wi-Fi and a wired laptop, no AX7 | Built-in Wi-Fi | Off | Ethernet |
| Hotel Ethernet, no AX7 required | Ethernet | Built-in 2.4 GHz | Off |
| Ethernet or built-in Wi-Fi, with USB AP support | Ethernet or built-in Wi-Fi | USB Wi-Fi, 2.4 or 5 GHz if permitted | Optional with Wi-Fi input |
| Just one Wi-Fi radio and no cable | Built-in Wi-Fi | Same radio, experimental | Off |

**Keep the two cable roles separate.** For an Ethernet input, plug the upstream cable in first. For a wired output, select the port while unplugged. Start sharing, then connect it directly to your laptop, console or other client. The output serves DHCP. Never connect that output to hotel infrastructure, a home router or another DHCP server. The app rejects an output already holding a global IPv4 address, but it cannot determine what is on the far end of every cable.

The app recommends roles from the adapters it finds. With two radios it favors USB for internet and the onboard radio for local devices. Stop sharing before changing cables or moving the USB switch.

- Opening **Input** or **Output** before sharing automatically rescans the adapters. For example, plug in the T2UB Nano and reopen **Input** to see it. When the selected internet input is still present, the app keeps its staged network and available outputs. If it disappeared, the app suggests roles for the detected adapters and keeps any output you had turned off.
- **All settings → Refresh hardware** recalculates suggested roles from scratch and clears the staged upstream network and password. Your saved hotspot, VPN, ad blocking and display preferences carry over.

### Extend a wired LAN through Wi-Fi

Use **Bridge to Ethernet network** when your hotspot clients should join the same LAN as the Ethernet input. For example, plug the Cardputer into your home router and join its hotspot from a phone to discover a printer on the home LAN. The upstream network supplies client addresses, DNS and the default gateway. Its normal access and discovery rules apply to each client.

1. With sharing stopped, connect the Ethernet jack to the LAN you want to extend. Open **Connection options → Network mode** and select **Bridge to Ethernet network**.
2. The confirmation explains that **Home VPN and ad blocking are disabled for bridged clients**. Press **Enter** to use the bridge or **Esc** to cancel. Your private-router VPN and ad-blocking preferences are saved.
3. Check **Input** for the Ethernet adapter and **Output** for the Wi-Fi radio that will host the hotspot. The built-in radio works if it supports the selected band. The app uses Ethernet as the upstream port, and offers the hotspot as the client connection. You can still choose the hotspot name, password and band.
4. Select **Start connection**, review the roles and confirm. Join the hotspot and check the client's network details. On a home LAN with DHCP, the client should receive an address from your home router and list that router as its gateway. The upstream router's lease list can help you find the client address.

The Cardputer forwards Ethernet frames between the cable and hotspot. The upstream LAN controls IPv4 and IPv6 addressing. The bridge has no management IP of its own, so use the Cardputer screen while bridging. SSH over either bridge member becomes available again after stopping if the restored profile supports it.

**Devices & info** shows associated Wi-Fi clients and total Ethernet traffic. Hostnames and client IP addresses may be unavailable because the upstream network owns the leases. If the cable is unplugged after starting, the hotspot stays up. Reconnect the cable to resume access to the LAN.

To switch back, stop sharing and select **Private router** under **Network mode**. Stopping releases both adapters and restores their opening network profiles. The next private session uses your saved Home VPN and ad-blocking choices.

## Share a folder with connected devices

File sharing starts **Off**. In **Private router** mode, devices on either private output can open the selected folder in a browser. Transfers to SD or USB stay on the local network when Home VPN is on. For a folder on a Windows PC, the Cardputer uses encrypted SMB through Tailscale. Transparent bridge mode has no Cardputer IP address on the bridged ports, so the file share is available in private router mode only.

1. Before starting the connection, open **Connection options → File sharing**. During a running session, open **Settings → File sharing**.
2. Open **Choose folder** and select the SD card or a USB volume. On SD, the picker starts in the regular user's home folder, for example `/home/traveler`. Select **Travel Share** or another visible subfolder. For USB, select a volume to mount it if necessary. Press Enter to browse, then choose **Use this folder** when the desired folder is open. On USB you can also choose the top of the volume.
3. Highlight **Access mode** and use Z/C or Left/Right. **Read only** lets connected devices browse and download. **Upload & download** also lets them add files. Select **Apply settings**.
4. With the router running, open **Connection info → File share**. Connect the other device to the hotspot or private Ethernet output. Scan **Show QR code** with its camera or type the displayed address into its browser. Use the address on the screen because Travel Router can choose a different subnet to avoid a conflict.

In the browser, open the destination folder, select one or more files, then press **Upload**. Files transfer one at a time. If a name already exists, rename the incoming file and retry. Uploads reserve 128 MiB of free space on the selected volume. Hidden files, symbolic links and folders on nested mounts stay outside the share.

Each connected private client can use the access mode you choose. The browser address uses local HTTP. **Join Wi-Fi** has a separate QR code for joining the wireless network. To close the file share and keep routing, set its access mode to **Off** and apply.

**If port 8080 is in use**, highlight **Browser port** in **File sharing** and press **C** or **Right** once to select **8081**. You can also press **Enter** to type a port from **1024** to **65535**. Choose **Apply settings** to use the port and save it for future sessions. While routing, the setting is under **Settings → File sharing**. The other service can keep using 8080. After the share starts, open **Connection info → File share** for the new address and QR code. Reopen the new address on devices using the previous one.

Before unplugging the selected USB drive, choose **Eject USB volume** and confirm. This stops file sharing and unmounts that volume. If a drive disconnects during use, reconnect the same volume and check the share status before resuming transfers.

### Share a folder from home

Use the included Windows guide on each PC that will host files. It walks through choosing a folder, setting read or write access, and allowing the Cardputer to reach the encrypted SMB share over Tailscale. The optional PowerShell helper previews changes before applying them. [Windows-Home-Share-Setup.md](Windows-Home-Share-Setup.md)

On the Cardputer, open **File sharing → Choose folder → Home PC (Tailscale)**. Add the PC's profile using its Tailscale IPv4, Windows share name, dedicated account and password. With **Home VPN** running, select the profile, set the access mode and apply. Clients use the same **Connection info → File share** address and QR. A file uploaded to the home share is saved in that ordinary Windows folder, ready to open on the PC. Save a separate profile for each PC or share you want to use.

To forget a PC, open **File sharing → Saved PC shares**, select it, choose **Delete profile**, and confirm. This removes its saved login from the Cardputer. You can delete a failed or offline profile. Deleting the profile currently serving files closes that file share. The router keeps running, and the Windows folder and its contents stay on the PC.

## Ad blocking

Ad blocking is off by default. Set **Connection options → Ad blocking** before sharing, or use **Settings → Ad blocking** on the running Home screen. The router updates the DNS addresses offered by DHCP. A phone or wired client with an existing lease may keep its old resolver until you reconnect it or renew its lease. An app may also keep previously resolved records in its DNS cache.

When enabled, the DHCP server gives clients only the two AdGuard public filtering DNS addresses (`94.140.14.14` and `94.140.15.15`). AdGuard receives domain lookups from clients that use those addresses and filters known ad and tracker domains. Devices with custom DNS, encrypted DNS or a separate VPN can bypass this setting. Ads served from the same domain as the content can still appear. [AdGuard public DNS](https://adguard-dns.io/en/public-dns.html)

In direct mode, these DNS requests travel over the selected uplink as ordinary, unencrypted DNS. With Home VPN enabled, they travel inside the encrypted tunnel to the gaming PC and onward from home to AdGuard. Turning on ad blocking does not automatically enable Home VPN.

If a hotel or airline sign-in page needs the venue's DNS, use **Settings** to turn ad blocking off and confirm direct internet for sign-in. Renew the client's DHCP lease if needed. After sign-in, enable your preferred settings again and check that Home VPN shows **VPN VIA HOME** if you use it.

## Home VPN through a Windows gaming PC

1. Sign Tailscale on the gaming PC and Cardputer into the same tailnet. On the gaming PC open the Tailscale tray menu and select **Exit node → Run exit node**. In the [Tailscale admin console](https://login.tailscale.com/admin/machines), open the PC's menu, choose **Edit exit node**, check **Allow exit node routing**, and save. If your tailnet uses custom access policies, allow the Cardputer to use the approved internet exit.
2. Leave **Allow local network access** off on the gaming PC. That setting lets a device using an exit node reach its own nearby LAN. On the gaming PC enable **Preferences → Run unattended** and keep the PC awake when plugged in. The display can turn off. An ordinary Tailscale connection usually works with your existing home router settings.
3. Before sharing, choose **Connection options → Home VPN → Choose exit node** on the Cardputer. Select your gaming PC by name or enter its Tailscale IPv4 address. Use the T2UB Nano as the internet input and the built-in radio as the hotspot. Start sharing with **R** and confirm. If sharing is already active, open **Settings → Home VPN**, choose the PC, then select **Use selected node** to apply it. Existing internet connections may need to reconnect when their public IP changes.
4. **VPN VIA HOME** means the selected peer is online and the private-side routes point through the tunnel. **VPN BLOCKED** means client internet is paused. The app checks periodically and resumes when the selected exit node and routes are ready. A client needs only the Cardputer Wi-Fi password or an Ethernet cable.
5. To use ordinary internet when the home PC is offline, choose **Settings → Home VPN → Client internet** and confirm the switch to the direct uplink. In Home VPN mode, an unavailable tunnel keeps client internet paused until the home route returns or you explicitly choose direct internet.

**Verify it from a client away from home.** Get the gaming PC's public IPv4 with `curl.exe -4 https://api.ipify.org`. Connect the phone or laptop to the Cardputer, turn off alternate connections (including mobile data for this test), and check the same site. The client should show the home IPv4. For a dropout test, temporarily disconnect Tailscale on the home PC while leaving the travel uplink active. New internet requests from the client should fail. Restore Tailscale on the PC and try again. If both ends already use the same home internet connection, comparing addresses cannot distinguish the paths.

**What is protected.** Home VPN covers IPv4 traffic from private Wi-Fi and Ethernet clients. It blocks forwarded IPv6, direct internet through the physical uplink, and access to other Tailscale peers. With ad blocking off, DHCP supplies Cloudflare DNS (1.1.1.1 and 1.0.0.1) through the tunnel. With ad blocking on, clients receive AdGuard DNS through the same tunnel. Reconnect clients after switching modes so they pick up the new DNS settings. Travel networks can see the encrypted connection, its timing and volume. Internet traffic exits at home, and HTTPS continues to protect page contents beyond the home PC. Tailscale's normal control and tunnel transport still use the travel network.

Home VPN temporarily selects the exit node for the Cardputer itself as well. Stopping the session restores the exit-node setting the app changed. Following a power loss, a boot recovery service retries restoration once Tailscale starts. The app retries on the next launch of a sharing session. Only a recovery task runs at boot. You can check it with `journalctl -b -u travelrouter-vpn-restore.service`.

For a captive portal, a client can sign in using direct internet. After sign-in, enable Home VPN from **Settings**. Access to devices on a particular home subnet is a separate Tailscale routing configuration. Internet exit through the gaming PC works without advertising your home LAN.

[Windows exit node setup](https://tailscale.com/docs/features/exit-nodes/configure?tab=windows) · [Run unattended](https://tailscale.com/docs/how-to/run-unattended) · [Subnet routers](https://tailscale.com/docs/features/subnet-routers)

### First private-router test at home

1. With the TP-Link or other USB radio detected, open **Input → Internet input** and choose the USB radio. Select **Input → Network → Scan & join**, choose a known 5 GHz network and enter its password. **Keep current connection** works if the selected interface is already online. A scan selection takes effect when you start the router.
2. Enable **Output → Wi-Fi hotspot** using the built-in radio. In **Output**, set **Wi-Fi name**, **Wi-Fi password** and **Hotspot band**, or keep their defaults. Use a distinct name. The private password must have 8-63 printable ASCII characters. Press Tab while typing to reveal or hide it.
3. Leave **Output → Ethernet output** off initially. Return to Home and choose **Start connection** or press **R**. Check the confirmation. Press **Enter**. If the upstream needs a browser login, follow the portal instructions below.
4. Press **Q** and scan the actual display with a phone. The preview QR is only a sample. For a manual connection, press Enter on the QR screen to see the password. Verify browsing with mobile data disabled. Press Tab from the map to see the phone appear.
5. Stop with **R**, confirm, and enable **Output → Ethernet output** alongside Wi-Fi. Start again, then plug in your laptop. Turn off its Wi-Fi and use automatic addressing. Both devices should receive addresses on the same private subnet, normally 192.168.73.0/24. Test browsing on both and confirm the interface labels.
6. Stop sharing. Test the reverse direction by choosing Ethernet under **Input** and the Wi-Fi hotspot under **Output**, with the cable attached to your own internet router. Confirm the Ethernet output is off.

## Controls and status

| Key | Action |
| --- | --- |
| Tab / Shift+Tab | Cycle through Home, Map and Devices |
| F / X or arrows | Move between rows or scroll details. Use Z/C or Left/Right to move across Home |
| Enter | Open the selected item, save an entry or confirm an action |
| Sym + a key with a symbol printed on it | Type that symbol in a text field. On the layout with a dot on B, tap Sym then B for `.` and Sym then K for `\`. You can also hold Sym while pressing the marked key. |
| S | Open All settings from Home, Map, Devices, Input, Output or Connection options. On the Wi-Fi scan list, rescan. |
| R | Review start or stop. Enter confirms |
| Q | View private Wi-Fi QR code. Enter reveals the password |
| I / P | Open internet details / captive portal help |
| Esc | Go back one level. Tapping Esc on Home stays there. The exit menu ignores Esc. |
| E / Hold Esc | Press E on Home to open the exit menu, or hold Esc for three seconds and release it. Use F/X or Up/Down to select a row, then press Enter. |

The exit menu opens with no selection. It ignores Esc. Press X or Down to highlight the first row, or F or Up for the last row. When the highlight is on the choice you want, press Enter. To stay in Travel Router, select **Return to app** and press Enter.

- While sharing, **Stop, restore & exit** reconnects the original network before closing. **Leave sharing running** returns to the launcher with the hotspot and wired routing active. Reopening the running session keeps its original restore information.
- While idle, select **Exit to launcher** to close.
- If the previous network still needs to reconnect, select **Retry restore & exit** to retry the saved connection before closing. **Exit and retry later** closes the app and keeps the retry available during this boot.

A graceful close request from the launcher also opens the exit menu for your choice.

### Returning to your original network

When you open Travel Router while sharing is stopped, it records the opening state of the physical Wi-Fi and Ethernet adapters it can identify. For an adapter plugged in later, it captures that state just before starting the session. The service keeps the state of the ports it takes over in a root-only record under `/run/travelrouter` for the current boot. For example, if built-in Wi-Fi was connected to your home network before you made it the private hotspot, stopping sharing releases the hotspot and attempts to reactivate that saved home profile on the built-in radio.

For a previously active port, the app uses the network profile's UUID and adapter identity, then checks that NetworkManager reports that profile as active. Credentials stay with NetworkManager. Previously unmanaged ports retain their original ownership. Previously disconnected ports return to their original automatic-connection policy. Keep the original adapter connected and the network in range for the verification. DHCP may assign a different IP address, and SSH over a port that changes roles may need to reconnect.

If the original connection cannot be restored, open **Details** to see which adapter or profile needs attention.

- **Retry connection** attempts the original profile again. Reconnect the original adapter or Ethernet cable, or move back into Wi-Fi range first. A successful retry returns you to the app after **Stop connection**, or completes the exit after **Stop, restore & exit**.
- **Exit without restoring** closes the app after confirmation and keeps the target for a retry during the same boot.
- **Use current network** is available once sharing has stopped and reconnecting the previous network is the only pending task. If you have left the hotel or retired the original adapter, choose this option and confirm to release that target. You can start sharing again from the current network. Saved Wi-Fi profiles and their credentials stay in NetworkManager.

**Online** means the Cardputer received HTTP 204 from the optional connectivity check. **Portal?** means a common login-page response or redirect was detected. **Unverified** means the result was inconclusive. These checks cannot confirm that every client or website works. In direct mode with checks enabled, the router contacts Google's connectivitycheck.gstatic.com over HTTP at startup and approximately every minute while online, more frequently while unresolved. Home VPN uses an HTTPS check to Cloudflare at 1.1.1.1, bound to the tunnel and independent of DNS. Home VPN → Connection details shows the result. Disable **Connection options → Internet checks** to skip these requests.

For a hotel or plane portal, join the private Wi-Fi and try opening [neverssl.com](http://neverssl.com) in a phone or laptop browser. Follow the provider's sign-in page and terms. Some providers require direct device registration or prohibit sharing. The app does not bypass these restrictions. Only use sharing where permitted.

The device list combines Wi-Fi station data, the bridge forwarding database, neighbor information and DHCP leases. **Linked** indicates Wi-Fi association. **Active** indicates recent neighbor reachability. **Recent** is a learned port that may take a few minutes to age out. **Seen** means recent activity with limited port evidence. **Lease** alone indicates an unexpired address assignment and is excluded from per-port counts. A silent device may not be visible immediately. Hostnames are supplied by clients. Download and upload rates use the WAN interface counters and include the Cardputer's own traffic.

## If the USB internet radio drops

When a separate USB Wi-Fi input disappears during a running session, the app holds the private hotspot and wired LAN open for up to 90 seconds. Internet access pauses. Client devices may switch to mobile data or leave Wi-Fi on their own.

1. On **USB lost**, give the driver 25 seconds to recover automatically. If the dashboard asks, unplug the dongle once for about 10 seconds, reconnect it to the same port, and wait.
2. **Rejoining** means the interface has returned and the router is checking the original connection. The router can request the original NetworkManager profile once per returned interface. It checks the USB path and IDs, radio address, profile, Wi-Fi name, IPv4 route and private subnet before it permits traffic through a new interface. Another adapter, a randomized address or a different active profile can require a fresh session. A matching network name alone is insufficient.
3. If the timer expires, check the USB connection and refresh the hardware list before starting again. For a repeated failure try a separately powered hub, or compare another supported adapter under the same conditions. The router cannot bring back a USB device whose driver never creates a network interface.

The recovery window applies to an established USB Wi-Fi input with independent LAN hardware. Removing the private radio, losing a shared radio, changing networks, or losing the firewall can still end the session. Press **R** and confirm to stop at any time.

## Limits and recovery

- The AX7 must appear as a working Linux wireless interface. Using it for internet requires station mode. Hosting Wi-Fi on it additionally requires AP support. A 5 GHz hotspot needs a permitted non-DFS channel. Check the Wi-Fi country for your real location in system settings. No country override is applied.
- Single-radio Wi-Fi sharing is available only when the driver advertises simultaneous managed and AP interfaces. Both use the upstream channel. Firmware may reject it, drop the link or reduce throughput. Use two radios or a cable for reliable travel. A 5 GHz upstream needs a compatible radio.
- The scan supports open networks, WPA2 Personal and common WPA3 Personal networks. Hidden entries support open and WPA2. Use system settings for enterprise authentication or unusual credentials, then keep the current connection. Private router mode requires working IPv4 and the selected default route. In direct mode with ad blocking off, DNS prefers servers reported for the uplink by NetworkManager and falls back to the system resolver when none are reported. The optional Home VPN mode uses Tailscale. IPv6-only uplinks and competing gateways are outside the tested design.
- In private router mode, wireless and wired clients share one private LAN and can communicate. Use trusted clients. Direct mode sends traffic to the selected uplink. Home VPN mode encrypts internet traffic between the Cardputer and the home exit node. The session firewall blocks unsolicited input on the selected WAN, including new SSH sessions. Private clients can reach router DHCP, DNS, ICMP and the optional local file share. Other unused interfaces and their services remain governed by your existing network settings. The router leaves other firewall tables in place, so another firewall can still prevent sharing.
- Private router mode uses a temporary Linux bridge, hostapd, dnsmasq, a dedicated nftables table and per-interface IPv4 forwarding. It tries a different private subnet on a route conflict. It requests restoration of previous NetworkManager connections on stop or setup failure. Reconnection depends on signal and saved credentials. Unplugging a selected adapter or changing networks may end sharing. If the network changes, review roles and restart. Avoid running another network manager or hotspot app at the same time.
- Network mode, hotspot name, key, band, connectivity-check preference, ad-blocking preference, VPN mode and selected exit address are stored in the root-only file `/var/lib/travelrouter/hotspot.json`. New upstream profiles are created in memory with autoconnect off. Runtime state and ephemeral credentials are held under `/run/travelrouter`. A phone scanning the QR receives the private key. Keep the screen private.

If a session fails, stop it on the Cardputer first. If you still have shell access, these commands stop the session, check capabilities and view recent service messages.

```sh
sudo systemctl stop travelrouter.service
sudo travelrouter-check
sudo journalctl -u travelrouter.service -b -n 40 --no-pager
```

If SSH dropped during restoration, use **Retry connection** on the Cardputer itself. A reboot clears the current boot's network restore record. If you already rebooted, use system settings to rejoin your usual Wi-Fi. Remove with `sudo apt remove travelrouter`, or use `sudo apt purge travelrouter` to remove the saved hotspot settings too.

## Source and verification

The ZIP includes the Debian installer, this guide, preview and source. From the source directory with Python 3.11+, Pillow and qrcode installed, run `python3 -m unittest -v`, `python3 preview.py` or `python3 build.py`. The unit tests simulate adapters and routing commands. The separate Linux packet test uses disposable network namespaces, a wired test client, and simulated travel and tunnel interfaces. Run it on a Linux test system with iproute2, nftables, dnsmasq, util-linux and ping using `sudo python3 linux_vpn_check.py`. It verifies DHCP, DNS, source NAT, return traffic, and protection against IPv4, IPv6 and DNS fallback. The publisher confirmed Home PC file sharing on the Cardputer using an alternate browser port.

Keyboard and framebuffer handling adapted from DualRadio 1.4.2 by Ricardo (RIAL0), MIT. See LICENSE-DualRadio. Inter fonts are included with their license in fonts/LICENSE-Inter.txt.

[Cardputer Zero USB modes](https://docs.m5stack.com/en/compute/cardputerzero/usage) · [NetworkManager in-memory profiles](https://networkmanager.dev/docs/api/latest/gdbus-org.freedesktop.NetworkManager.Settings.html) · [Linux IP forwarding](https://www.kernel.org/doc/html/latest/networking/ip-sysctl.html) · [nftables manual](https://netfilter.org/projects/nftables/manpage.html)

Open **All settings → About** and press Enter to see the app version, Debian version, revision date and creator credit. Tap Esc to return to All settings.

ChatGPT and its logo are trademarks of OpenAI. [Brand resources](https://openai.com/brand/).

In All settings use F/X or Up/Down to choose a row. Left/Right or Z/C cycles the selected adapter, band, internet check or color scheme. Enter opens details, editors and confirmation screens.

Holding Esc on Home shows a gold progress bar. Release before three seconds or press another key to cancel. A short Esc from a child page goes back. About lists the app and Debian versions, revision date, and creator.
