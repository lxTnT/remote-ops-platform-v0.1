"""The two reviewed SIMPLE/StartTLS distributions; not a general installer."""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import tomllib

PACKAGES = (
    (
        "ldap3",
        "2.9.1",
        "ldap3-2.9.1-py2.py3-none-any.whl",
        432192,
        "5869596fc4948797020d3f03b7939da938778a0f9e2009f7a072ccf92b8e8d70",
    ),
    (
        "pyasn1",
        "0.6.5",
        "pyasn1-0.6.5-py3-none-any.whl",
        84807,
        "4017b0fce125096b8573b39c989fdb1a4b19cf761e683398184550fea0e66587",
    ),
)
LOCK = "".join(
    name + "==" + version + " --hash=sha256:" + digest + "\r\n"
    for name, version, _file, _size, digest in PACKAGES
).encode()


def validate_ldap_inputs(backend: Path) -> bool:
    if not (backend / "app/auth/directory.py").is_file():
        return False  # A historical source without this feature has no new input requirement.
    config = tomllib.loads((backend / "pyproject.toml").read_text(encoding="utf-8"))
    if not {name + "==" + version for name, version, *_ in PACKAGES} <= set(
        config["project"]["dependencies"]
    ):
        raise ValueError("LDAP_DEPENDENCY_DECLARATION_INVALID")
    lock = backend / "ldap-dependencies.lock"
    wheelhouse = backend / "ldap-wheelhouse"
    if lock.is_symlink() or lock.read_bytes() != LOCK or wheelhouse.is_symlink():
        raise ValueError("LDAP_DEPENDENCY_LOCK_INVALID")
    expected = {row[2] for row in PACKAGES} | {"ldap3.LICENSE", "pyasn1.LICENSE"}
    if {p.name for p in wheelhouse.iterdir()} != expected:
        raise ValueError("LDAP_DEPENDENCY_SET_INVALID")
    import zipfile

    for name, _version, filename, size, digest in PACKAGES:
        path = wheelhouse / filename
        if path.is_symlink() or not path.is_file() or path.stat().st_nlink != 1:
            raise ValueError("LDAP_DEPENDENCY_FILE_INVALID")
        raw = path.read_bytes()
        if len(raw) != size or hashlib.sha256(raw).hexdigest() != digest:
            raise ValueError("LDAP_DEPENDENCY_HASH_INVALID")
        with zipfile.ZipFile(path) as archive:
            licenses = [
                n
                for n in archive.namelist()
                if "license" in n.lower() and not n.endswith("/")
            ]
            if len(licenses) != 1 or (
                wheelhouse / (name + ".LICENSE")
            ).read_bytes() != archive.read(licenses[0]):
                raise ValueError("LDAP_DEPENDENCY_LICENSE_INVALID")
    return True


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--backend", type=Path, required=True)
    args = parser.parse_args()
    print(
        json.dumps({"ldap_dependencies_required": validate_ldap_inputs(args.backend)})
    )
