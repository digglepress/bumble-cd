"""Dedicated provider-tagged worker pools, reconciled one machine at a time."""
import re
import secrets
from pathlib import Path

import requests

from .scheduling import PolicyError

ENDPOINTS = {
    "digitalocean": "https://api.digitalocean.com/v2/droplets",
    "hetzner": "https://api.hetzner.cloud/v1/servers",
}


class CloudPool:
    def __init__(self, config):
        self.cfg = config
        self.name = config["group"]
        self.do = config["provider"] == "digitalocean"
        self.url = ENDPOINTS[config["provider"]]
        if not re.fullmatch("[a-z][a-z0-9-]{0,28}", self.name) or not re.fullmatch("[a-z0-9]{10,40}", config["cluster"]):
            raise PolicyError("Use a short pool name and the exact Swarm ID.")
        self.labels = {"bumblecd-pool": self.name, "bumblecd-cluster": config["cluster"]}
        self.tags = [f"{k}:{v}" for k, v in self.labels.items()]

    def call(self, verb, **kwargs):
        suffix = kwargs.pop("suffix", "")
        token = Path(self.cfg["token_file"]).read_text().strip()
        if not token:
            raise PolicyError("Missing provider token.")
        with requests.Session() as session:
            session.trust_env = False
            response = session.request(verb, self.url + suffix, headers={"Authorization": "Bearer " + token},
                                       timeout=(5, 15), allow_redirects=False, **kwargs)
            response.raise_for_status()
            if response.status_code not in (200, 201, 202, 204):
                raise PolicyError("Unexpected provider response.")
            return response.json() if response.content else {}

    def inspect(self):
        query = dict(tag_name=self.tags[0]) if self.do else dict(label_selector="bumblecd-pool=" + self.name)
        body = self.call("GET", params={**query, "per_page": 50})
        machines = body["droplets" if self.do else "servers"]
        total = body["meta"]["total"] if self.do else body["meta"]["pagination"]["total_entries"]
        if total != len(machines) or len(machines) >= 50:
            raise PolicyError("Dedicated pool inventory incomplete or too large.")
        inventory = {}
        for vm in machines:
            if self.do:
                owned = set(self.tags) <= set(vm["tags"])
                size = vm["size_slug"]
                region = vm["region"]["slug"]
                ips = [net["ip_address"] for net in vm["networks"]["v4"] if net["type"] == "private"]
                ready = vm["status"] == "active" and not vm["locked"]
            else:
                owned = self.labels.items() <= vm["labels"].items() and not vm["protection"]["delete"]
                size = vm["server_type"]["name"]
                region = (vm.get("location") or vm["datacenter"]["location"])["name"]
                ips = [net["ip"] for net in vm["private_net"]]
                ready = vm["status"] == "running"
            if (not owned or size != self.cfg["size"] or region != self.cfg["region"]
                    or not re.fullmatch(self.name + "-[a-f0-9]{12}", vm["name"])):
                raise PolicyError("Pool ownership or instance configuration changed.")
            inventory[str(int(vm["id"]))] = (ready and bool(ips), ips)
        return inventory

    def group(self):
        inventory = self.inspect()
        instances = [dict(InstanceId=key, LifecycleState="InService" if ready else "Pending", HealthStatus="Healthy")
                     for key, (ready, _) in inventory.items()]
        return dict(AutoScalingGroupName=self.name, Instances=instances, DesiredCapacity=len(instances),
                    MinSize=self.cfg["minimum"], MaxSize=min(self.cfg["maximum"], 49),
                    Tags=[dict(Key="bumblecd-pool", Value=self.cfg["cluster"])])

    def grow(self, desired):
        if len(self.inspect()) != desired - 1:
            raise PolicyError("Pool changed during review.")
        args = dict(name=self.name + "-" + secrets.token_hex(6), image=self.cfg["image"],
                    user_data=Path(self.cfg["bootstrap_file"]).read_text())
        if not args["user_data"].strip():
            raise PolicyError("Supply a worker bootstrap script.")
        if self.do:
            args.update(region=self.cfg["region"], size=self.cfg["size"], tags=self.tags,
                        vpc_uuid=self.cfg["network"])
        else:
            args.update(location=self.cfg["region"], server_type=self.cfg["size"], labels=self.labels,
                        networks=[int(self.cfg["network"])])
        self.call("POST", json=args)

    def verify(self, node, target):
        ready, ips = self.inspect().get(target, (False, []))
        if not ready or node.address not in ips:
            raise PolicyError("Verify the worker's private address and provider identity.")

    def retire(self, node, target):
        self.verify(node, target)
        if len(self.inspect()) <= self.cfg["minimum"]:
            raise PolicyError("Cannot retire below the pool minimum.")
        self.call("DELETE", suffix="/" + str(int(target)))
