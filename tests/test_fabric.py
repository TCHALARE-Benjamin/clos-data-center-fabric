import json
import subprocess
import time
import pytest

SWITCHES = ["spine1", "spine2", "leaf1", "leaf2", "leaf3"]

def run_vtysh_json(node: str, command: str) -> dict:
    """Execute a vtysh JSON command inside a Containerlab FRR container."""
    container = f"clab-clos-fabric-{node}"
    cmd = ["docker", "exec", container, "vtysh", "-c", f"{command} json"]
    result = subprocess.run(cmd, capture_output=True, text=True, check=True)
    return json.loads(result.stdout)

def test_all_bgp_sessions_established():
    """Verify every configured eBGP neighbor across the fabric is Established."""
    for node in SWITCHES:
        bgp_data = run_vtysh_json(node, "show bgp ipv4 unicast summary")
        peers = bgp_data.get("ipv4Unicast", {}).get("peers", {})
        assert len(peers) >= 2, f"{node} has fewer peers than expected"
        for peer_ip, attrs in peers.items():
            state = attrs.get("state")
            assert state == "Established", f"{node} peer {peer_ip} is in state {state}"

def test_leaf_ecmp_multipath_to_remote_hosts():
    """Verify leaf1 installs 2 Equal-Cost Multi-Path (ECMP) routes to host3 subnet."""
    routes = run_vtysh_json("leaf1", "show ip route 192.168.30.0/24")
    prefix_entries = routes.get("192.168.30.0/24", [])
    assert len(prefix_entries) > 0, "Route 192.168.30.0/24 missing on leaf1"
    nexthops = [nh for nh in prefix_entries[0].get("nexthops", []) if nh.get("active")]
    assert len(nexthops) == 2, f"Expected 2 active ECMP next-hops on leaf1, found {len(nexthops)}"

def test_link_failure_and_bfd_failover():
    """Simulate a link failure on spine1:eth1 and verify host1 can still reach host3."""
    # 1. Cut link between spine1 and leaf1
    subprocess.run(
        ["docker", "exec", "clab-clos-fabric-spine1", "ip", "link", "set", "eth1", "down"],
        check=True
    )
    try:
        # Allow BFD / BGP fast convergence
        time.sleep(2)
        # 2. Verify host1 (192.168.10.10) can still ping host3 (192.168.30.10) via spine2
        ping = subprocess.run(
            ["docker", "exec", "clab-clos-fabric-host1", "ping", "-c", "3", "-W", "1", "192.168.30.10"],
            capture_output=True, text=True
        )
        assert ping.returncode == 0, "Host1 lost connectivity to Host3 during spine1 link failure!"
    finally:
        # 3. Restore link and wait for recovery
        subprocess.run(
            ["docker", "exec", "clab-clos-fabric-spine1", "ip", "link", "set", "eth1", "up"],
            check=True
        )
        time.sleep(5)

LEAVES = ["leaf1", "leaf2", "leaf3"]

def test_evpn_vni_and_remote_vteps_discovered():
    """Verify each leaf discovers VNI 10100 and both remote leaf VTEPs via EVPN Type-3 routes."""
    for leaf in LEAVES:
        vni_data = run_vtysh_json(leaf, "show evpn vni 10100")
        assert vni_data.get("vni") == 10100, f"VNI 10100 not active on {leaf}"
        assert vni_data.get("type") == "L2", f"Expected L2 VNI on {leaf}"
        remote_vteps = vni_data.get("remoteVteps", [])
        assert len(remote_vteps) == 2, f"{leaf} expected 2 remote VTEPs, found {remote_vteps}"

def test_overlay_l2_reachability_and_type2_mac_learning():
    """Generate traffic from host1 to host3 and verify EVPN Type-2 MAC learning across leaves."""
    # Trigger ARP and ICMP across VNI 10100 from host1 (.11) to host3 (.13)
    ping = subprocess.run(
        ["docker", "exec", "clab-clos-fabric-host1", "ping", "-c", "3", "-W", "1", "192.168.100.13"],
        capture_output=True, text=True
    )
    assert ping.returncode == 0, "Overlay VXLAN ping from host1 to host3 failed!"

    # Verify leaf1 learned host3's remote MAC over the VXLAN tunnel via BGP EVPN Type-2
    mac_data = run_vtysh_json("leaf1", "show evpn mac vni 10100")
    macs = mac_data.get("macs", {})
    remote_macs = [
        mac for mac, info in macs.items()
        if info.get("type") == "remote" and info.get("remoteVtep") == "10.0.1.3"
    ]
    assert len(remote_macs) >= 1, "leaf1 did not learn a remote MAC from VTEP 10.0.1.3 (leaf3)"