#!/usr/bin/env python3
"""Unit and negative tests for the exact guacd mount contract."""

from __future__ import annotations

import copy
import importlib.util
import unittest
from pathlib import Path


MODULE_PATH = Path(__file__).with_name("validate_guacd_mounts.py")
SPEC = importlib.util.spec_from_file_location("validate_guacd_mounts", MODULE_PATH)
if SPEC is None or SPEC.loader is None:
    raise RuntimeError("cannot load guacd mount validator")
MODULE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(MODULE)

TRANSFER_SOURCE = "/runtime/transfer"
EXPECTED_NETWORKS = (
    "remote-ops-fe012-04-poc-v0-5-5-rc2-guac-backend",
    "remote-ops-fe012-04-poc-v0-5-5-rc2-rdp-egress",
)


def valid_record() -> dict:
    return {
        "State": {"Running": True},
        "HostConfig": {
            "ReadonlyRootfs": True,
            "CapDrop": ["ALL"],
            "SecurityOpt": ["no-new-privileges:true"],
        },
        "Mounts": [
            {"Type": "tmpfs", "Source": "tmpfs", "Destination": "/tmp", "RW": True},
            {
                "Type": "tmpfs",
                "Source": "tmpfs",
                "Destination": "/home/guacd",
                "RW": True,
            },
            {
                "Type": "bind",
                "Source": TRANSFER_SOURCE,
                "Destination": "/transfer",
                "RW": True,
            },
        ],
        "NetworkSettings": {
            "Networks": {
                EXPECTED_NETWORKS[0]: {},
                EXPECTED_NETWORKS[1]: {},
            }
        },
    }


class GuacdMountContractTest(unittest.TestCase):
    def test_exact_hardened_mounts_pass(self) -> None:
        MODULE.validate(
            valid_record(),
            transfer_source=TRANSFER_SOURCE,
            expected_networks=EXPECTED_NETWORKS,
        )

    def assert_rejected(self, mutate) -> None:
        record = valid_record()
        mutate(record)
        with self.assertRaises(MODULE.GuacdMountValidationError):
            MODULE.validate(
                record,
                transfer_source=TRANSFER_SOURCE,
                expected_networks=EXPECTED_NETWORKS,
            )

    def test_missing_or_duplicate_home_fails(self) -> None:
        self.assert_rejected(
            lambda record: record["Mounts"].pop(1)
        )
        self.assert_rejected(
            lambda record: record["Mounts"].append(copy.deepcopy(record["Mounts"][1]))
        )

    def test_broad_or_host_backed_home_fails(self) -> None:
        self.assert_rejected(
            lambda record: record["Mounts"][1].update({"Destination": "/home"})
        )
        self.assert_rejected(
            lambda record: record["Mounts"][1].update(
                {"Type": "bind", "Source": "/host/home"}
            )
        )

    def test_transfer_bind_and_writability_are_preserved(self) -> None:
        self.assert_rejected(
            lambda record: record["Mounts"][2].update({"RW": False})
        )
        self.assert_rejected(
            lambda record: record["Mounts"][2].update({"Type": "volume"})
        )

    def test_transfer_source_and_network_set_are_exact(self) -> None:
        self.assert_rejected(
            lambda record: record["Mounts"][2].update(
                {"Source": "/runtime/other-transfer"}
            )
        )
        self.assert_rejected(
            lambda record: record["NetworkSettings"]["Networks"].pop(
                EXPECTED_NETWORKS[1]
            )
        )
        self.assert_rejected(
            lambda record: record["NetworkSettings"]["Networks"].update(
                {"remote-ops-fe012-04-poc-v0-5-5-rc2-unexpected": {}}
            )
        )

        def replace_network(record: dict) -> None:
            networks = record["NetworkSettings"]["Networks"]
            networks.pop(EXPECTED_NETWORKS[0])
            networks["remote-ops-fe012-04-poc-v0-5-5-rc2-wrong"] = {}

        self.assert_rejected(replace_network)

    def test_docker_desktop_source_spellings_are_canonicalized(self) -> None:
        record = valid_record()
        record["Mounts"][2]["Source"] = (
            "/run/desktop/mnt/host/f/Temp/FE012/transfer"
        )
        MODULE.validate(
            record,
            transfer_source=r"F:\Temp\FE012\transfer",
            expected_networks=EXPECTED_NETWORKS,
        )

        record = valid_record()
        record["Mounts"][2]["Source"] = r"f:\temp\fe012\transfer"
        MODULE.validate(
            record,
            transfer_source=r"F:\Temp\FE012\transfer",
            expected_networks=EXPECTED_NETWORKS,
        )

    def test_container_hardening_mutations_fail(self) -> None:
        self.assert_rejected(
            lambda record: record["HostConfig"].update({"ReadonlyRootfs": False})
        )
        self.assert_rejected(
            lambda record: record["HostConfig"].update({"CapDrop": []})
        )
        self.assert_rejected(
            lambda record: record["HostConfig"].update({"SecurityOpt": []})
        )

    def test_extra_mount_or_stopped_container_fails(self) -> None:
        self.assert_rejected(
            lambda record: record["Mounts"].append(
                {"Type": "tmpfs", "Destination": "/var/run", "RW": True}
            )
        )
        self.assert_rejected(
            lambda record: record["State"].update({"Running": False})
        )


if __name__ == "__main__":
    unittest.main()
