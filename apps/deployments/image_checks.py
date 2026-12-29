"""Optional worker-side gates for immutable Swarm image references."""

import json
import os
import re
import subprocess
from tempfile import TemporaryDirectory

from django.conf import settings

from .scheduling import PolicyError


def validate(policy, spec):
    if not (policy.get("signed") or policy.get("scan")):
        return
    if (spec.get("workload", {}).get("steps")
            or not re.fullmatch(r"[a-zA-Z0-9][\w.:/-]*@sha256:[a-f0-9]{64}", spec.get("image") or "")):
        raise PolicyError("Image checks require a single container with an immutable SHA-256 image digest.")
    if policy.get("signed") and not settings.COSIGN_PUBLIC_KEY:
        raise PolicyError("Configure a trusted Cosign public key on the control plane and worker.")


def check(policy, spec, image):
    if not (policy.get("signed") or policy.get("scan")):
        return
    validate(policy, spec)
    if image != spec["image"]:
        raise PolicyError("The deployment image differs from the reviewed digest.")

    def execute(argv, label):
        try:
            subprocess.run(argv, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                           stderr=subprocess.DEVNULL, check=True, timeout=240)
        except (OSError, subprocess.SubprocessError) as exc:
            raise PolicyError(f"{label} failed or was unavailable. Deployment blocked.") from exc

    if policy.get("signed"):
        execute(["cosign", "verify", "--key", settings.COSIGN_PUBLIC_KEY, image], "Signature verification")
    if policy.get("scan"):
        folder = settings.DATA_DIR / "sboms"
        folder.mkdir(mode=0o700, parents=True, exist_ok=True)
        digest = image.split(":")[-1]
        with TemporaryDirectory(dir=folder) as tmp:
            path = folder / tmp / "sbom.json"
            execute(["trivy", "image", "--image-src", "remote", "--scanners", "vuln",
                     "--severity", "CRITICAL", "--exit-code", "1", "--format", "cyclonedx",
                     "--output", str(path), image], "Critical vulnerability check")
            try:
                with path.open(encoding="utf-8") as file:
                    if json.load(file).get("bomFormat") != "CycloneDX":
                        raise ValueError
                path.chmod(0o600)
                os.replace(path, folder / f"{digest}.cdx.json")
            except (OSError, ValueError, AttributeError) as exc:
                raise PolicyError("No valid CycloneDX report was generated.") from exc
