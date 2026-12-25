from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest


def _load_generator(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[2] / "tools"))
    from runtime_release.asset_store import AssetStore
    store = AssetStore("example", parent=tmp_path / "store")
    store.initialize()
    path = (
        Path(__file__).resolve().parents[2]
        / "deploy"
        / "p2-003"
        / "scripts"
        / "p2-003e-generate-catalog.py"
    )
    spec = importlib.util.spec_from_file_location("p2_003e_catalog_generator", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    monkeypatch.setattr(module, "_open_store", lambda project: store)
    return module


def test_generator_escapes_company_values_without_printing_them(
    monkeypatch, tmp_path, capsys
) -> None:
    generator = _load_generator(tmp_path, monkeypatch)
    output = tmp_path / "catalog.properties"
    answers = iter(
        [
            "conn-test-01",
            "rdp.example.invalid",
            "",
            " leading=user:ops\\name",
            "domain=controlled:unit",
            "no",
        ]
    )
    password = "S3cret:=\\value!"
    monkeypatch.setattr("builtins.input", lambda _prompt="": next(answers))
    monkeypatch.setattr(generator.getpass, "getpass", lambda _prompt="": password)
    monkeypatch.setattr(generator.sys, "argv", ["generator", str(output), "--project", "example"])

    assert generator.main() == 0
    assert b"S3cret" not in output.read_bytes()
    assert b"leading" not in output.read_bytes()
    rendered = generator._open_store("example").base_record(
        output.read_bytes(), "conn-test-01", sealed=True
    ).decode("iso-8859-1")
    captured = capsys.readouterr().out
    assert "RESULT: PASS" in captured
    assert password not in captured
    assert "host=name" not in captured
    assert generator.properties_escape("host=name:rdp\\target") == "host\\=name\\:rdp\\\\target"
    assert "parameter.hostname=rdp.example.invalid" in rendered
    assert "parameter.username=\\ leading\\=user\\:ops\\\\name" in rendered
    assert "parameter.password=S3cret\\:\\=\\\\value!" in rendered
    assert "parameter.domain=domain\\=controlled\\:unit" in rendered
    assert "parameter.security=nla" in rendered
    assert "parameter.ignore-cert" not in rendered


def test_generator_can_add_the_controlled_test_certificate_exception(monkeypatch, tmp_path) -> None:
    generator = _load_generator(tmp_path, monkeypatch)
    output = tmp_path / "catalog.properties"
    answers = iter(["conn-test-01", "rdp-target", "3389", "operator", "", "yes"])
    monkeypatch.setattr("builtins.input", lambda _prompt="": next(answers))
    monkeypatch.setattr(generator.getpass, "getpass", lambda _prompt="": "SafeSecret1!")
    monkeypatch.setattr(generator.sys, "argv", ["generator", str(output), "--project", "example"])

    assert generator.main() == 0
    rendered = output.read_text(encoding="iso-8859-1")
    assert "parameter.security=nla\n" in rendered
    assert "parameter.ignore-cert=true\n" in rendered


@pytest.mark.parametrize("connection_id", ["conn:unsafe", "conn unsafe", "conn=unsafe"])
def test_generator_rejects_connection_id_that_is_not_properties_key_safe(
    monkeypatch, tmp_path, capsys, connection_id
) -> None:
    generator = _load_generator(tmp_path, monkeypatch)
    output = tmp_path / "catalog.properties"
    monkeypatch.setattr("builtins.input", lambda _prompt="": connection_id)
    monkeypatch.setattr(generator.sys, "argv", ["generator", str(output), "--project", "example"])

    with pytest.raises(SystemExit) as raised:
        generator.main()

    assert raised.value.code == 1
    assert not output.exists()
    captured = capsys.readouterr().out
    assert "RESULT: FAIL" in captured
    assert connection_id not in captured


def test_generator_accepts_full_opaque_identifier_alphabet(monkeypatch, tmp_path) -> None:
    generator = _load_generator(tmp_path, monkeypatch)
    output = tmp_path / "catalog.properties"
    answers = iter(["AZaz09._-", "rdp-target", "3389", "operator", "", "no"])
    monkeypatch.setattr("builtins.input", lambda _prompt="": next(answers))
    monkeypatch.setattr(generator.getpass, "getpass", lambda _prompt="": "SafeSecret1!")
    monkeypatch.setattr(generator.sys, "argv", ["generator", str(output), "--project", "example"])

    assert generator.main() == 0
    rendered = output.read_text(encoding="iso-8859-1")
    assert "connection.AZaz09._-.protocol=rdp" in rendered


def test_generator_rejects_ambiguous_certificate_exception_choice(
    monkeypatch, tmp_path, capsys
) -> None:
    generator = _load_generator(tmp_path, monkeypatch)
    output = tmp_path / "catalog.properties"
    answers = iter(["conn-test-01", "rdp-target", "3389", "operator", "", "true"])
    monkeypatch.setattr("builtins.input", lambda _prompt="": next(answers))
    monkeypatch.setattr(generator.getpass, "getpass", lambda _prompt="": "SafeSecret1!")
    monkeypatch.setattr(generator.sys, "argv", ["generator", str(output), "--project", "example"])

    with pytest.raises(SystemExit) as raised:
        generator.main()

    assert raised.value.code == 1
    assert not output.exists()
    assert "choice must be yes or no" in capsys.readouterr().out
