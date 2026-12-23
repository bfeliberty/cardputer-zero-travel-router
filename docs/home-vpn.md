# Route travel traffic through home

Home VPN lets a phone, laptop or console use your home internet connection while it is connected to the Cardputer's private hotspot or Ethernet output. Tailscale runs on the Cardputer and an always-on home computer. Devices connected to the Cardputer can use their ordinary network settings.

## 1. Set up the home PC

1. Install Tailscale on the Windows PC and sign in. Use a PC that can stay powered on, online and awake while you're away. Its display can sleep. [Windows installation guide](https://tailscale.com/docs/install/windows)
2. Open Tailscale on that PC. Under **Exit node**, enable **Run as exit node**. In the Tailscale admin console, open **Machines**, find the PC, and select **… → Edit exit node → Allow exit node routing → Save**. A tailnet using automatic approvals may already show it as approved. If you use a custom access policy, grant the Cardputer permission to use an internet exit. [Exit-node setup and approval](https://tailscale.com/docs/features/exit-nodes/configure?tab=windows)
3. For access after Windows sign-out or a restart, enable **Preferences → Run unattended** on the PC. **Allow local network access** can stay off. That switch is for reaching nearby devices when a computer *uses* an exit node. Hosting the exit node requires no change to that switch. [Unattended mode](https://tailscale.com/docs/how-to/run-unattended) · [Local network access](https://tailscale.com/docs/features/exit-nodes/use)

## 2. Join the Cardputer to the same tailnet

On the Cardputer, run `tailscale status`. If the command is missing, install the Linux client using Tailscale's instructions for Debian or Raspberry Pi OS. If the Cardputer is signed out, run `sudo tailscale up` and open the login link on a device with a browser. Run the following commands on the Cardputer after signing in. [Linux installation guide](https://tailscale.com/docs/install/linux)

```sh
tailscale status
tailscale ip -4
```

Look for the home PC in the status list. The second command gives the **Cardputer's** address, which you will also need if you set up a Windows file share.

## 3. Select the exit node in Travel Router

| Router state | On the Cardputer |
| --- | --- |
| Before starting | Choose **Connection options → Network mode → Private router**. Open **Connection options → Home VPN → Choose exit node** and select the home PC. Return to Home and select **Start connection**. |
| Already running in Private router mode | Open **Settings → Home VPN → Choose exit node**, select the home PC, then select **Use selected node**. |

You can use **Enter node IPv4** to type the home PC's Tailscale IPv4 instead. On the built-in keyboard, **Sym+B** types a period.

When the screen reports **VPN VIA HOME**, join the Cardputer's private network from a client. For an end-to-end check, run `curl.exe -4 https://api.ipify.org` on the home PC and on a Windows laptop connected through the Cardputer **away from home**. The public IPv4 addresses should match. Disable any separate VPN or alternate internet connection on the test laptop for this check.

## Hotels, outages and direct internet

- **Hotel or airline sign-in.** Start in **Direct uplink**. Connect a client to the private network and complete the venue's sign-in page. If venue DNS is required, temporarily turn off **Ad blocking** and reconnect the client. Then enable Home VPN in **Settings** and check for **VPN VIA HOME**.
- **Home PC offline.** Once Home VPN is active, losing the exit node pauses client internet. The hotspot can stay up and **VPN BLOCKED** appears. The router retries when the home path returns. To use the travel uplink in the meantime, choose **Settings → Home VPN → Client internet** and confirm **Use direct uplink**. If a VPN session fails during startup, choose direct mode under **Connection options → Home VPN** before starting again.
- **What travels through home.** The tunnel carries private clients' IPv4 internet traffic. Travel Router blocks forwarded IPv6 in this mode. The travel network can still see the encrypted connection and its traffic volume. Stopping the router restores the exit-node preference it changed on the Cardputer.

For access to files on a home PC, set up a named Windows share. The same computer can host the exit node and the folder. [Share a folder with travel devices](file-sharing.md)
