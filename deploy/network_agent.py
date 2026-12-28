"""Optional per-node Linux agent. Applies only numeric IPv4 rules in task namespaces."""

import ipaddress
import json
import os
import re
import subprocess
import time
import urllib.request
from pathlib import Path
from urllib.parse import urlsplit


def render(rules):
    # One nft transaction per namespace. Never flush a host or Docker table.
    lines = [
        "add table ip bumblecd",
        "flush table ip bumblecd",
        "add chain ip bumblecd outbound { type filter hook output priority -150; policy accept; }",
    ]
    prefix = "add rule ip bumblecd outbound"
    lines.append(prefix + " ct direction reply accept")
    for rule in rules:
        addresses = ", ".join(str(ipaddress.IPv4Address(ip)) for ip in rule["addresses"])
        ports = rule["ports"]
        if (
            not addresses
            or rule["mode"] not in ("allow", "deny")
            or any(type(value) is not int or not 1 <= value <= 65535 for value in ports)
        ):
            raise ValueError("invalid network rule")
        block = prefix + " ip daddr { " + addresses + " } "
        if ports:
            values = ", ".join(map(str, ports))
            verdict = "accept" if rule["mode"] == "allow" else "drop"
            lines.append(block + "meta l4proto { tcp, udp } th dport { " + values + " } " + verdict)
        if rule["mode"] == "allow":
            lines.append(block + "drop")
    return "\n".join(lines) + "\n"


def docker(*args):
    return subprocess.check_output(["docker", *args], text=True, timeout=10).strip()


def install(container, rules):
    if not re.fullmatch("[a-f0-9]{64}", container):
        raise ValueError("invalid container ID")
    info = json.loads(docker("inspect", "--type", "container", container))[0]
    pid = info["State"]["Pid"]
    labels = info["Config"]["Labels"]
    managed = labels.get("bumblecd.managed", labels.get("waggle.managed")) == "true" or any(
        labels.get("bumblecd." + key) for key in ("step", "companion", "job-run")
    )
    if not pid or not labels.get("com.docker.swarm.task.id") or not managed:
        raise ValueError("expected a running managed Swarm task")
    with open(f"/proc/{pid}/ns/net", "rb", buffering=0) as ns:
        if os.path.samefile(ns.fileno(), "/proc/self/ns/net") or docker(
            "inspect", "--format", "{{.State.Pid}}", container
        ) != str(pid):
            raise ValueError("unexpected network namespace")
        subprocess.run(
            ["nsenter", f"--net=/proc/self/fd/{ns.fileno()}", "nft", "-f", "-"],
            input=render(rules),
            text=True,
            check=True,
            timeout=10,
            pass_fds=(ns.fileno(),),
        )


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def main():
    origin = os.environ["BUMBLECD_URL"].rstrip("/")
    if urlsplit(origin).scheme != "https":
        raise ValueError("Set BUMBLECD_URL to the HTTPS dashboard origin")
    token = Path(os.environ["BUMBLECD_TOKEN_FILE"]).read_text().strip()
    node = docker("info", "--format", "{{.Swarm.NodeID}}")
    url = origin + "/api/ui/v1/networks/agent/" + node + "/"
    client = urllib.request.build_opener(NoRedirect)
    applied, failed, last = "", False, 0
    while True:
        try:
            request = urllib.request.Request(
                url,
                json.dumps({"applied": applied, "failed": failed}).encode(),
                {"Authorization": "Bearer " + token, "Content-Type": "application/json"},
            )
            with client.open(request, timeout=10) as response:
                plan = json.load(response)
            if plan["digest"] != applied or failed or time.monotonic() - last >= 60:
                failed = False
                for container, rules in plan["tasks"].items():
                    try:
                        install(container, rules)
                    except Exception as exc:
                        print(
                            "Firewall update failed", container[:12], type(exc).__name__, flush=True
                        )
                        failed = True
                if not failed:
                    applied, last = plan["digest"], time.monotonic()
        except Exception as exc:
            print("Firewall synchronization failed", type(exc).__name__, flush=True)
        time.sleep(5)


if __name__ == "__main__":
    main()
