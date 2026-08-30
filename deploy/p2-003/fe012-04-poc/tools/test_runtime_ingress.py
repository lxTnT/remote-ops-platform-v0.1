#!/usr/bin/env python3
"""Unit and negative tests for exact runtime ingress ownership."""

from __future__ import annotations

import copy
import importlib.util
import unittest
from pathlib import Path


MODULE_PATH = Path(__file__).with_name("validate_runtime_ingress.py")
SPEC = importlib.util.spec_from_file_location("validate_runtime_ingress", MODULE_PATH)
if SPEC is None or SPEC.loader is None:
    raise RuntimeError("cannot load runtime ingress validator")
MODULE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(MODULE)

COMPANION_ID = "a" * 64
GUACAMOLE_ID = "b" * 64


def container(service: str, container_id: str, networks: set[str], port: int) -> dict:
    return {
        "Id": container_id,
        "State": {"Running": True},
        "Config": {
            "Labels": {
                "com.docker.compose.project": MODULE.PROJECT,
                "com.docker.compose.service": service,
            }
        },
        "NetworkSettings": {
            "Networks": {name: {} for name in networks},
            "Ports": {"8443/tcp": [{"HostIp": "127.0.0.1", "HostPort": str(port)}]},
        },
    }


def ingress(service: str, container_id: str) -> dict:
    return {
        "Name": MODULE.INGRESSES[service],
        "Internal": False,
        "Options": {
            "com.docker.network.bridge.enable_ip_masquerade": "false",
            "com.docker.network.bridge.enable_icc": "false",
        },
        "Containers": {container_id: {}},
    }


class RuntimeIngressTest(unittest.TestCase):
    def setUp(self) -> None:
        self.companion = container(
            "companion", COMPANION_ID, MODULE.EXPECTED_NETWORKS["companion"], 8443
        )
        self.guacamole = container(
            "guacamole", GUACAMOLE_ID, MODULE.EXPECTED_NETWORKS["guacamole"], 8184
        )
        self.companion_ingress = ingress("companion", COMPANION_ID)
        self.guacamole_ingress = ingress("guacamole", GUACAMOLE_ID)

    def validate(self) -> None:
        MODULE.validate(
            self.companion,
            self.guacamole,
            self.companion_ingress,
            self.guacamole_ingress,
            companion_id=COMPANION_ID,
            guacamole_id=GUACAMOLE_ID,
            companion_port=8443,
            guacamole_port=8184,
        )

    def test_exact_current_containers_pass(self) -> None:
        self.validate()

    def test_internal_only_or_missing_publication_fails(self) -> None:
        self.companion["NetworkSettings"]["Ports"] = {"8443/tcp": []}
        with self.assertRaises(MODULE.IngressValidationError):
            self.validate()

    def test_host_proxy_cannot_replace_container_port_ownership(self) -> None:
        self.guacamole["NetworkSettings"]["Ports"] = None
        with self.assertRaises(MODULE.IngressValidationError):
            self.validate()

    def test_wrong_project_or_service_label_fails(self) -> None:
        self.companion["Config"]["Labels"]["com.docker.compose.project"] = "stale-project"
        with self.assertRaises(MODULE.IngressValidationError):
            self.validate()

    def test_non_loopback_binding_fails(self) -> None:
        self.companion["NetworkSettings"]["Ports"]["8443/tcp"][0]["HostIp"] = "0.0.0.0"
        with self.assertRaises(MODULE.IngressValidationError):
            self.validate()

    def test_internal_ingress_fails(self) -> None:
        self.companion_ingress["Internal"] = True
        with self.assertRaises(MODULE.IngressValidationError):
            self.validate()

    def test_extra_network_or_ingress_member_fails(self) -> None:
        extra_container = copy.deepcopy(self.companion)
        extra_container["NetworkSettings"]["Networks"]["unexpected"] = {}
        with self.assertRaises(MODULE.IngressValidationError):
            MODULE.validate(
                extra_container,
                self.guacamole,
                self.companion_ingress,
                self.guacamole_ingress,
                companion_id=COMPANION_ID,
                guacamole_id=GUACAMOLE_ID,
                companion_port=8443,
                guacamole_port=8184,
            )
        self.guacamole_ingress["Containers"]["c" * 64] = {}
        with self.assertRaises(MODULE.IngressValidationError):
            self.validate()

    def test_shared_browser_ingress_fails(self) -> None:
        self.companion_ingress["Containers"][GUACAMOLE_ID] = {}
        with self.assertRaises(MODULE.IngressValidationError):
            self.validate()


if __name__ == "__main__":
    unittest.main()
