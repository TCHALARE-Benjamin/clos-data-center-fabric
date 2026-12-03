# Zero-Touch EVPN-VXLAN Clos Data Center Fabric (Containerlab + FRRouting + Ansible + Pytest)

> **Release Evolution:** This `main` branch (`v2.0.0`) runs a full **BGP EVPN + Linux VXLAN L2 Overlay** with a Distributed Anycast Gateway on top of an RFC 7938 eBGP underlay. Looking for the pure Layer-3 eBGP underlay baseline? Browse the [`v1.0.0` tag](../../tree/v1.0.0) or read the archived [Phase 1 Underlay README](docs/v1-underlay.md).

## 1. Goal & Why This Architecture

I built this lab to move beyond manual CLI configuration and demonstrate how modern cloud and hyperscale data centers design, provision, and validate Spine-Leaf fabrics entirely as code.
Using Containerlab and FRRouting, the fabric pairs an **RFC 7938 eBGP underlay** (active-active ECMP + sub-second BFD failover) with a **BGP EVPN control plane and Linux kernel VXLAN data plane** stretching a single tenant Layer-2 domain across racks.
An Ansible and Jinja2 pipeline renders both Linux `iproute2` networking and FRR configs from a YAML Single Source of Truth, while a Pytest suite parses `vtysh` JSON telemetry to verify underlay convergence, EVPN MAC learning, and chaos failover.

### Why Not a Traditional 3-Tier Architecture?

* **Eliminating Blocked Links (STP vs. L3 ECMP):** Traditional Access-Distribution-Core designs rely on Spanning Tree Protocol (STP), which blocks 50% of redundant uplinks to prevent Layer-2 loops. Moving the physical fabric to Layer-3 eBGP activates 100% of Spine-Leaf bandwidth via Equal-Cost Multi-Path (ECMP) routing.
* **Built for East-West Traffic & Workload Mobility:** Legacy VLAN trunks do not scale across large data centers, while pure Layer-3 racks (`v1.0.0`) lock workloads to a single rack's subnet. Adding an **EVPN-VXLAN overlay** decouples logical tenant networks from physical cabling—allowing hosts on separate leaves to share `192.168.100.0/24` with an identical Distributed Anycast Gateway.
* **Control-Plane Learning vs. Flood-and-Learn:** Disabling data-plane learning (`nolearning`) on VXLAN interfaces lets BGP EVPN distribute MAC/IP reachability deterministically through the control plane, curbing ARP/BUM broadcast storms.
* **Infrastructure as Code vs. CLI Drift:** Replacing manual switch-by-switch configuration with idempotent Ansible playbooks and automated Pytest assertions removes human typos and makes full fabric rebuilds reproducible in seconds.

## 2. Topology (Underlay + Overlay)

GitHub natively renders the Mermaid diagram below, showing the physical eBGP underlay links alongside the logical VXLAN `VNI 10100` tunnel bridging all three leaf VTEPs:

```mermaid
graph TD
    subgraph Spine_Tier ["Spine Tier — Underlay & EVPN Transit (AS 65100)"]
        S1["spine1 (FRR)<br/>Lo: 10.0.0.1/32"]
        S2["spine2 (FRR)<br/>Lo: 10.0.0.2/32"]
    end

    subgraph Leaf_Tier ["Leaf VTEP Tier — Unique AS per Rack | VNI 10100 | Anycast GW 192.168.100.1/24"]
        L1["leaf1 (AS 65001)<br/>VTEP: 10.0.1.1/32<br/>br100 + vxlan100"]
        L2["leaf2 (AS 65002)<br/>VTEP: 10.0.1.2/32<br/>br100 + vxlan100"]
        L3["leaf3 (AS 65003)<br/>VTEP: 10.0.1.3/32<br/>br100 + vxlan100"]
    end

    subgraph Compute_Tier ["Tenant Overlay Subnet: 192.168.100.0/24 (Stretched L2 across VNI 10100)"]
        H1["host1<br/>192.168.100.11/24"]
        H2["host2<br/>192.168.100.12/24"]
        H3["host3<br/>192.168.100.13/24"]
    end

    S1 ---|"eth1 : eth1 (10.1.1.0/31)"| L1
    S1 ---|"eth2 : eth1 (10.1.2.0/31)"| L2
    S1 ---|"eth3 : eth1 (10.1.3.0/31)"| L3

    S2 ---|"eth1 : eth2 (10.2.1.0/31)"| L1
    S2 ---|"eth2 : eth2 (10.2.2.0/31)"| L2
    S2 ---|"eth3 : eth2 (10.2.3.0/31)"| L3

    L1 ---|"eth3 (br100) : eth1"| H1
    L2 ---|"eth3 (br100) : eth1"| H2
    L3 ---|"eth3 (br100) : eth1"| H3
```

### Underlay & Overlay Addressing Table

| Node | Role | BGP ASN | Loopback / VTEP IP | Fabric Uplinks (`/31`) | Overlay Interface / Host IP |
| :--- | :--- | :--- | :--- | :--- | :--- |
| **`spine1`** | Spine (Transit) | `65100` | `10.0.0.1/32` | `10.1.{1,2,3}.0/31` | Underlay + EVPN transit only |
| **`spine2`** | Spine (Transit) | `65100` | `10.0.0.2/32` | `10.2.{1,2,3}.0/31` | Underlay + EVPN transit only |
| **`leaf1`** | Leaf VTEP | `65001` | `10.0.1.1/32` | `10.{1,2}.1.1/31` | `br100` (`192.168.100.1/24`) → `host1` (`.11`) |
| **`leaf2`** | Leaf VTEP | `65002` | `10.0.1.2/32` | `10.{1,2}.2.1/31` | `br100` (`192.168.100.1/24`) → `host2` (`.12`) |
| **`leaf3`** | Leaf VTEP | `65003` | `10.0.1.3/32` | `10.{1,2}.3.1/31` | `br100` (`192.168.100.1/24`) → `host3` (`.13`) |

### Overlay Parameters

| Parameter | Value | Purpose |
| :--- | :--- | :--- |
| **L2 VNI** | `10100` (`vxlan100`, UDP `4789`, `nolearning`) | Encapsulates Layer-2 tenant frames between Leaf VTEPs |
| **Linux Bridge** | `br100` (`stp_state 0`) | Bridges local access port (`eth3`) with `vxlan100` |
| **Anycast Gateway** | `192.168.100.1/24` (`00:00:5e:00:01:64`) | Identical IP and virtual MAC on every leaf for optimal local routing |
| **Underlay Advertisements** | `/32` Loopbacks only | Keeps underlay routing table minimal; all tenant MACs live in `l2vpn evpn` |

## 3. Run It

Clone the repository on a Linux host with Docker, Containerlab, Ansible, and Pytest installed:

```bash
# 1. Deploy the 5 FRRouting switches and 3 Linux host containers
make up

# 2. Zero-Touch Provisioning: create Linux VXLAN/bridge interfaces, render FRR configs, and reload
make provision

# 3. Run the automated Pytest suite (underlay BGP, ECMP, EVPN Type-2/Type-3, BFD chaos failover)
make test

# 4. Tear down the lab and clean up container state
make down
```

### Manual Control-Plane & Kernel Inspection Commands

To trace the full stack from BGP EVPN down to the Linux kernel Forwarding Database (FDB) on `leaf1`:

```bash
# Underlay eBGP IPv4 unicast sessions and ECMP routes to remote VTEP (leaf3)
docker exec clab-clos-fabric-leaf1 vtysh -c "show bgp ipv4 unicast summary"
docker exec clab-clos-fabric-leaf1 vtysh -c "show ip route 10.0.1.3/32"

# Overlay BGP L2VPN EVPN table (Type-2 MAC/IP and Type-3 IMET routes)
docker exec clab-clos-fabric-leaf1 vtysh -c "show bgp l2vpn evpn"

# Zebra EVPN VNI status and learned local/remote MAC addresses
docker exec clab-clos-fabric-leaf1 vtysh -c "show evpn vni 10100"
docker exec clab-clos-fabric-leaf1 vtysh -c "show evpn mac vni 10100"

# Linux kernel VXLAN FDB entries programmed by FRR via Netlink
docker exec clab-clos-fabric-leaf1 bridge fdb show dev vxlan100
```

## 4. What I Tested & Quantified Results

### Scenario A: Zero-Touch Underlay Convergence (`v1.0.0` + `v2.0.0`)
Verified that all 5 switches boot from blank defaults and establish all 12 bidirectional eBGP sessions (`Established` state) strictly from YAML inventory and Jinja2 templates, advertising `/32` VTEP Loopbacks across the fabric.

### Scenario B: Active-Active ECMP Multipathing Across Spines
Verified that every Leaf VTEP installs two active equal-cost paths in the Linux kernel FIB (via both `spine1` and `spine2`) to reach remote Leaf VTEPs (`10.0.1.x/32`), utilizing 100% of fabric uplink capacity for encapsulated VXLAN flows.

### Scenario C: Chaos Engineering & Sub-Second BFD Failover
Simulated a physical fiber cut by shutting down `spine1:eth1` mid-traffic while `host1` (`192.168.100.11`) pings `host3` (`192.168.100.13`) across the VXLAN tunnel. BFD immediately detects the dead underlay link, withdraws the `spine1` next-hop, shifts VXLAN encapsulation onto `spine2` without dropping the overlay session, and restores full ECMP symmetry upon link recovery.

### Scenario D: EVPN Type-3 VTEP Auto-Discovery & Type-2 MAC Learning (`v2.0.0`)
Confirmed that `leaf1`, `leaf2`, and `leaf3` automatically discover VNI `10100` and both peer VTEPs via EVPN **Type-3 (Inclusive Multicast)** routes, and that pinging across racks triggers **Type-2 (MAC/IP)** route advertisement into BGP EVPN and automatic FDB installation in the Linux kernel (`vxlan100`).

### Verified Capabilities vs. Legacy Design

| Dimension | Traditional Manual 3-Tier / STP | This Lab (`v2.0.0`) | How It Is Verified |
| :--- | :--- | :--- | :--- |
| **Provisioning Method** | Manual per-switch CLI | Declarative YAML + Ansible/Jinja2 | Single `make provision` run across all 5 FRR nodes |
| **Active Leaf Uplinks** | 1 of 2 (STP blocks redundant link) | **2 of 2 active** (L3 eBGP ECMP) | `pytest` asserts 2 active kernel FIB next-hops per remote VTEP |
| **Failure Detection** | BGP hold timer (default 90–180s) | **BFD bound to eBGP** (300 ms × 3 multiplier) | `show bfd peers` + live `spine1:eth1` link-down chaos test |
| **L2 MAC Learning** | Data-plane flood-and-learn | **Control-plane BGP EVPN** (`nolearning`) | `show evpn mac vni 10100` + `bridge fdb show dev vxlan100` |

## 5. What I Learned

* **Control Plane vs. Data Plane Split on Linux:** FRRouting does not create VXLAN interfaces itself. `iproute2` creates the Linux bridge (`br100`) and VXLAN device (`vxlan100`), `zebra` detects them over Netlink, and `bgpd` originates the EVPN routes automatically once `advertise-all-vni` is enabled.
* **Why `nolearning` Matters on VXLAN Interfaces:** Disabling kernel flood-and-learn on `vxlan100` ensures BGP EVPN is the sole authority populating remote MAC entries in the Linux FDB.
* **RFC 7938 AS-Path Loop Prevention & `multipath-relax`:** Sharing AS `65100` on spines with unique leaf ASNs prevents valley routing natively via AS-path loop detection, while `bgp bestpath as-path multipath-relax` is required so leaves install dual-spine ECMP routes into the kernel FIB.
* **Why BFD Is Non-Negotiable:** Without BFD, silent underlay link drops black-hole VXLAN packets until BGP hold timers expire; binding BFD to every eBGP neighbor drops failover into the sub-second range.
* **Structured JSON Telemetry Beats Regex Parsing:** Using `vtysh -c "... json"` turned my Pytest suite into deterministic dictionary assertions covering both IPv4 underlay routes and EVPN MAC/VTEP tables.

## 6. Limitations and Next Steps

* **Single Tenant Subnet (L2VNI Only):** All hosts currently sit in one bridged subnet (`192.168.100.0/24`). **Next step (`v3.0.0`):** Add Linux VRFs and an **L3VNI** to implement **Symmetric IRB (EVPN Type-5)** inter-subnet routing across tenants.
* **Static `/31` Underlay IP Allocation:** Tracking point-to-point IPv4 subnets for every spine-leaf cable does not scale well to dozens of racks. **Next step:** Migrate the underlay to **BGP Unnumbered (RFC 5549 / RFC 8950)** using IPv6 link-local neighbor discovery.
* **Continuous Integration & Streaming Telemetry:** Add a GitHub Actions workflow to run `make up && make provision && make test` on every Pull Request, and export FRR metrics to Prometheus/Grafana.
