# Travel Router for Cardputer Zero

Connect your Cardputer Zero to hotel Wi-Fi, then give your phone, laptop, and other devices a familiar hotspot of their own. A device with an Ethernet jack can join by cable. If the room has wired internet, reverse the setup and use Ethernet as the input. The connection map shows which side each device is on.

[Download the latest release](https://github.com/bfeliberty/cardputer-zero-travel-router/releases/latest) · [Home VPN setup](docs/home-vpn.md) · [File sharing setup](docs/file-sharing.md)

| Set up a connection | See where traffic goes |
| --- | --- |
| ![Home screen with Input, Output, Connection options and Start connection](docs/images/home.png) | ![Connection map with a USB Wi-Fi uplink, two hotspot clients and a wired client](docs/images/connection-map.png) |

## Pick your hardware

**Recommended USB radio: TP-Link Archer T2UB Nano (AC600).** The maintainer uses this dual-band adapter for the internet connection and the built-in Wi-Fi for the private hotspot. It has been stable in use once detected. If it doesn't appear, reinsert it and reopen **Input** to rescan. Linux driver support can vary with the OS image and hardware revision. [Adapter specifications](https://www.tp-link.com/us/home-networking/usb-adapter/archer-t2ub-nano/)

| Available internet | Select as input | Connect your devices through |
| --- | --- | --- |
| Hotel Wi-Fi, with the T2UB Nano | USB Wi-Fi | Built-in hotspot, Ethernet, or both |
| Hotel Wi-Fi, without a dongle | Built-in Wi-Fi | Ethernet |
| Hotel Ethernet, without a dongle | Ethernet | Built-in hotspot |

A single radio can also attempt Wi-Fi input and hotspot output together. This is experimental and requires driver support for simultaneous station and AP operation on the same channel. Use the two-radio setup if wireless input and output both matter to you.

## Install

Use a Debian-based Cardputer Zero image with APPLaunch, NetworkManager, systemd, and Python 3.11 or later. Give the Cardputer internet access for package dependencies. Stop any active Travel Router session before upgrading.

- **From Windows:** Download [TravelRouter-v1.3.4-Windows.zip](https://github.com/bfeliberty/cardputer-zero-travel-router/releases/download/v1.3.4/TravelRouter-v1.3.4-Windows.zip), use **Extract All**, then double-click **Install-on-BFCZ.cmd**. Have your Cardputer's SSH username and hostname or IP address handy.
- **On the Cardputer:** Run these commands in a terminal to download and install the same package.

```sh
curl -fLO https://github.com/bfeliberty/cardputer-zero-travel-router/releases/download/v1.3.4/travelrouter_1.3.4-2_all.deb
sudo apt install ./travelrouter_1.3.4-2_all.deb
sudo travelrouter-check
```

## Make your first connection

1. Set the physical USB switch to **Host** for USB radio or Ethernet use. Open **Travel Router** in APPLaunch.
2. Under **Input**, select the internet adapter. For wireless input, keep its current connection or choose **Scan & join**.
3. Under **Output**, enable the hotspot and choose its name and password. Enable **Ethernet output** if you also want a wired client. Connect that output directly to your device after the router starts. Use **Input** for an Ethernet cable from the hotel or another router.
4. Select **Start connection** and confirm. On your phone, scan **Connection info → Join Wi-Fi**. Press **Tab** on the Cardputer for the map and again for connected devices.
5. For a hotel sign-in page, start in **Direct** mode. Join the private hotspot from a phone or laptop and finish the hotel's sign-in there before enabling Home VPN.

Use **Stop connection** to restore the prior network setup. If you exit the app while sharing, you can choose to leave the router running.

## What you can do while connected

| Inspect connected devices | Change settings while the hotspot stays up |
| --- | --- |
| ![Clients by connection type, with aggregate upload and download rates](docs/images/devices.png) | ![Live settings for Home VPN, ad blocking and file sharing](docs/images/settings.png) |

- **Home VPN.** Route private clients' IPv4 internet traffic through an always-on Tailscale exit node at home. Phones and laptops on the hotspot can use it without installing Tailscale. If the exit node drops after activation, client internet pauses until it returns or you choose **Direct**. [Configure a Windows exit node and verify the connection](docs/home-vpn.md)
- **Browser file sharing.** Give hotspot and wired clients read-only or upload/download access to one folder on SD, USB, or a Windows PC over Home VPN. **Connection info → File share** shows its address and QR code. If port 8080 is occupied, select **Browser port**, press **C** for 8081, and choose **Apply settings**. [Set up a local folder or Windows file host](docs/file-sharing.md)
- **DNS ad blocking.** Optionally advertise AdGuard's filtering DNS servers to private clients. Devices using their own DNS or VPN may bypass filtering.
- **Transparent bridge.** Before starting, choose **Bridge to Ethernet network** to put hotspot clients directly on an existing wired LAN. The upstream router assigns their addresses. Home VPN, ad blocking, and browser file sharing are available in **Private router** mode.

| File-sharing address and access mode | File-sharing QR code |
| --- | --- |
| ![Browser share using a writable folder on port 8081](docs/images/file-share.png) | ![Example QR code for the same private file-sharing address](docs/images/file-share-qr.png) |

The screenshots use the app's own renderer and example network data. Scan your Cardputer's screen for your actual connection details.

## Permissions and removal

The local display and router service run as root to assign Wi-Fi and Ethernet roles, start DHCP and the hotspot, configure IPv4 forwarding, and manage the session's firewall. The package adds a sudo rule allowing members of the sudo group to launch the fixed local UI command without arguments. The browser file worker runs unprivileged. Changing interface roles can interrupt SSH, so keep the Cardputer's screen available during setup.

To uninstall, stop sharing on the Cardputer, then run `sudo apt remove travelrouter`. To also clear the saved application configuration, use `sudo apt purge travelrouter`.

## Source and credits

The editable source and Debian packaging are in [source/](source/). To rebuild the package, install Python 3.11+ and Pillow, then run `python3 source/build.py travelrouter_1.3.4-2_all.deb` from the checkout. For a hardware report, run `sudo travelrouter-check`. When [reporting a problem](https://github.com/bfeliberty/cardputer-zero-travel-router/issues), include the app version, adapter model, input/output choices, and exact on-screen message. Leave passwords and personal network details out of reports.

Created by Brian Feliberty. Original Travel Router code is under the [MIT license](LICENSE). Keyboard and framebuffer handling draw on DualRadio by Ricardo (RIAL0). See the [third-party notices](THIRD-PARTY-NOTICES.md) for the DualRadio code, Inter fonts, and artwork.
