# Proxmox Home Lab with a Security Focus

A repurposed gaming laptop running Proxmox VE. It hosts a self-hosted media server, a password-protected download service I wrote, and private remote access, with **no ports open to the internet**.

The lab is the base for a SOC practice environment. A Wazuh SIEM, detections and incident write-ups come next (see [Roadmap](#roadmap)).

**Skills shown:** Proxmox virtualization · Linux hardening · least privilege · network segmentation · WireGuard / Tailscale · fail-closed VPN design · secure Python web code · testing my own controls

---

## Architecture

```mermaid
flowchart LR
    subgraph Clients
        phone["Phone<br/>(Tailscale app)"]
        pc["PC<br/>(home LAN)"]
    end

    router["Home router<br/>(no port forwards)"]
    internet(("Internet"))

    subgraph host["Proxmox VE host"]
        ts["Tailscale<br/>subnet router + private HTTPS"]
        jf["Jellyfin media server"]
        subgraph apps["Unprivileged LXC container"]
            vpn["VPN client<br/>kill switch, LAN allowlisted"]
            svc["Media management apps<br/>download client<br/>link-drop page (my code)"]
        end
        data[("Data drive<br/>/mnt/pve/data/media")]
    end

    phone -- "WireGuard tunnel" --> ts
    pc --> router --> host
    ts --> jf
    ts --> svc
    svc --> data
    jf --> data
    vpn -- "all outbound traffic" --> internet
```

- **Remote access** goes through Tailscale (WireGuard) only. Nothing is published on the router.
- **Only the app container** sends its traffic through a VPN. The host, Jellyfin and Tailscale use the normal connection.
- **All media** lives on a separate data drive, shared with the container through a bind mount.

---

## Design principles

1. **Nothing exposed.** No port forwarding, no UPnP, no public domain. Remote access is Tailscale only.
2. **Unprivileged containers.** Root inside a container maps to an unprivileged user on the host.
3. **Services stay off the hypervisor.** Apps run in containers; the host only runs infrastructure.
4. **Least privilege.** Each app runs as its own system user. Shared media access goes through one group with setgid folders.
5. **Fail closed.** The VPN kill switch and interface binding mean a dropped tunnel stops traffic instead of leaking the home IP.
6. **Verify, don't assume.** Every control has a test, and the results are recorded below.
7. **Remove what isn't used.** Unused services were uninstalled rather than left running.

---

## Security verification

| Control | Test | Result |
| --- | --- | --- |
| VPN fails closed | Disconnect the VPN, then `curl ipinfo.io` from the container | Blocked; no traffic on the home IP |
| Download client bound to VPN | Read its network interface setting through the local API | Bound to the VPN interface only |
| Downloader authentication | Request without credentials | `401` |
| Input validation | Submit `notalink`, `file:///etc/passwd` | Rejected |
| Command injection | Submit URLs containing `;`, `$( )`, backticks | No command executed |
| Path traversal | Request `/f/..%2F..%2Fetc%2Fpasswd` (plus encoded variants) | `404` |
| Least privilege | `ps -o user,cmd -C python3` | Runs as the unprivileged service user |
| No exposed ports | Router has no forwards; Tailscale `serve` only, never `funnel` | Reachable from the tailnet only |

### Open findings

| Finding | Risk | Planned fix |
| --- | --- | --- |
| **SSRF:** the downloader can be asked to fetch internal addresses | Low (trusted users only) | Reject URLs whose host resolves to private or loopback ranges |
| **LAN exposure:** the downloader listens on all interfaces, so a device on the home LAN can reach it over plain HTTP | Low (home network) | Proxmox firewall on the container: input policy DROP, allow port 8090 only from the Proxmox host (where `tailscale serve` runs) |

---

## The link-drop downloader

A small Python service ([`configs/ytweb/`](configs/ytweb/)) where trusted users paste a link and get the file back. Standard library only, about 70 lines.

- HTTP Basic auth, with credentials in a root-only environment file, compared in constant time (`hmac.compare_digest`) so response timing doesn't leak the password
- Input allowlist: only `http(s)` URLs, length-capped; malformed requests get a `400`
- `subprocess` with an argument list, so there's no shell and no command injection
- File downloads restricted to the videos folder with a `realpath` check against path traversal
- Runs as a dedicated unprivileged user under systemd

---

## Hardware

| Part | Spec |
| --- | --- |
| CPU | AMD Ryzen 7 4800H (8 cores / 16 threads) |
| RAM | 16 GB (the main limit) |
| System disk | 120 GB NVMe SSD (Proxmox and container disks) |
| Data disk | 931 GB (media storage) |
| Network | Wired Ethernet (Proxmox bridges don't work over Wi-Fi) |

---

## How it was built

Replace placeholders like `<HOST_IP>` with your own values. Read every install script before running it instead of piping it straight into a shell.

### 1. Proxmox VE

- Installed on the SSD with **ext4** (ZFS uses a large RAM cache, and there's no second disk to mirror).
- **Static IP** outside the router's DHCP range.
- Switched to the **no-subscription** repository and updated.
- Laptop only, so it stays on with the lid closed:
  ```bash
  mkdir -p /etc/systemd/logind.conf.d
  printf '[Login]\nHandleLidSwitch=ignore\nHandleLidSwitchExternalPower=ignore\n' > /etc/systemd/logind.conf.d/lid.conf
  systemctl restart systemd-logind
  ```

### 2. Data drive and shared permissions

```bash
pvesh create /nodes/<node>/disks/directory --device /dev/<disk> --name data --filesystem ext4 --add_storage 1
df -h /mnt/pve/data                      # confirm it is the big drive
mkdir -p /mnt/pve/data/media/{movies,shows,downloads,videos}
chown -R :101000 /mnt/pve/data/media     # container gid 1000 + 100000 offset
chmod -R 2775 /mnt/pve/data/media        # setgid: new files inherit the group
```

Unprivileged containers shift IDs by 100,000, so group `media` (gid 1000) inside the container is gid 101000 on the host. That's what lets the container write to the shared folder without being privileged.

### 3. The app container

- Debian 13, **unprivileged**, static IP, 2 cores, about 2.5 GB RAM.
- Media folder bind-mounted in: `pct set <CTID> -mp0 /mnt/pve/data/media,mp=/media`
- Each app installed as **its own system user** in the shared `media` group, run as a systemd service with `UMask=0002`.
- DNS pinned so the host's resolver settings don't leak in:
  ```bash
  touch /etc/.pve-ignore.resolv.conf
  printf 'nameserver 1.1.1.1\n' > /etc/resolv.conf
  ```

### 4. VPN for the container only, failing closed

- TUN device passed to the container in `/etc/pve/lxc/<CTID>.conf`:
  ```
  lxc.cgroup2.devices.allow: c 10:200 rwm
  lxc.mount.entry: /dev/net/tun dev/net/tun none bind,create=file
  ```
- **LAN allowlisted before the kill switch is turned on**, so local access survives:
  ```bash
  nordvpn allowlist add subnet <LAN_CIDR>
  nordvpn set killswitch on
  nordvpn set autoconnect on
  ```
- The download client is bound to the VPN interface, with UPnP disabled.

### 5. Remote access with Tailscale

```bash
echo 'net.ipv4.ip_forward = 1' > /etc/sysctl.d/99-tailscale.conf && sysctl -p /etc/sysctl.d/99-tailscale.conf
tailscale up --advertise-routes=<LAN_CIDR>
tailscale set --accept-dns=false        # keeps MagicDNS from breaking container DNS
tailscale serve --bg --https=443 http://<APP_IP>:<PORT>
```

- In the admin console: approved the route, enabled MagicDNS and HTTPS certificates, and turned on 2FA.
- `serve` keeps apps on the tailnet. `funnel` would publish them to the internet, so it is never used.

---

## Lessons learned

- **Isolate the layer before changing anything.** Client vs host, name lookup vs routing, "can't connect" vs "can't authenticate".
- **Verify storage with `df` / `findmnt`.** A folder created before a drive is mounted silently lands on the system disk.
- **Applications can overwrite their own config on shutdown.** Edit with the service stopped.
- **One change can break another component later.** Tailscale's MagicDNS changed the host's resolver, which containers copied at their next restart.
- **Two VPNs on one client can silently conflict.** Both used `100.64.0.0/10`. I diagnosed it with `nslookup` against each resolver and by checking which interface a route used.
- **Check the prompt.** Running installs on the hypervisor instead of in the container happened more than once.

---

## Known limitations

- **Single physical host.** The future SIEM would run on the machine it monitors.
- **16 GB of RAM** limits how many VMs can run at once.
- **TLS ends at the Proxmox host;** the last hop to containers is plain HTTP on the internal network.
- **Media isn't backed up** (excluded from container backups by design).
- **Jellyfin still runs on the hypervisor** until it moves into its own container.
- **Physical access means full access** (GRUB edit). A BIOS/GRUB password would fix this.

---

## Roadmap

- [ ] **Wazuh SIEM** with agents on the host and containers
- [ ] Detections with incident reports, mapped to MITRE ATT&CK: SSH brute force, file integrity, and a custom rule for downloader logins
- [ ] Proxmox firewall rule limiting the downloader to the host (LAN exposure finding)
- [ ] Fix the downloader SSRF finding
- [ ] SSH key authentication; password login disabled
- [ ] Tailscale ACLs limiting shared users to specific services
- [ ] Move Jellyfin into its own container
- [ ] Isolated attack network (Kali + Linux target) with segmentation proven by test
- [ ] CIS benchmark hardening with before/after scores (Wazuh SCA)
- [ ] Scheduled Proxmox backups with a tested restore

---

## Repository layout

```
README.md                      this file
configs/ytweb/app.py           link-drop downloader (Python standard library)
configs/ytweb/ytd              wrapper that runs the download as the unprivileged user
configs/ytweb/ytweb.service    systemd unit
configs/ytweb/ytweb.env.example  credential file template (the real one is never committed)
```

---

## Disclaimer

This lab is for learning and personal use. Only download content you have the right to keep, and follow the terms of the sites you use.
