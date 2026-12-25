"""The compose file refuses to run with any variable of the stack missing."""

from pathlib import Path

from probes.docker import ROOT, docker

# Every variable of the stack's compose file; invented values. Exactly those:
# ci/check_config.py (i) holds the keys equal to the compose file (DM-342).
STACK_ENV = {
    "POSTGRES_PASSWORD": "probe-password",
    "VELPAY_INVOICE_KEY": "probe-invoice-key-000000000000000001",
    "VELPAY_API_KEY": "probe-api-key-00000000000000000000001",
    "VELPAY_PUBLIC_URL": "https://pay.probe.test/",
    "VELPAY_PRODUCT_ORIGIN": "https://probe.test/",
    "VELPAY_CONNECTION_SECRETS": "{}",
    "VELPAY_PROFILE": "probe",
    "VELPAY_CHANNEL_TARIFFS": "{}",
    "VELPAY_FRAME_ANCESTORS": "[]",
    "VELPAY_SERVER_ROLE": "test",
}


def _config(env_file: Path) -> tuple[int, str]:
    result = docker(
        "compose",
        "-f",
        str(ROOT / "docker-compose.yml"),
        "-p",
        "velpay-probe",
        "--env-file",
        str(env_file),
        "config",
        "-q",
        check=False,
    )
    return result.returncode, result.stderr


def test_compose_needs_every_variable_of_the_stack(
    daemon: None, tmp_path: Path
) -> None:
    full = tmp_path / "full.env"
    full.write_text("".join(f"{k}={v}\n" for k, v in STACK_ENV.items()))
    assert _config(full) == (0, "")
    for missing in STACK_ENV:
        partial = tmp_path / f"without-{missing}.env"
        partial.write_text(
            "".join(f"{k}={v}\n" for k, v in STACK_ENV.items() if k != missing)
        )
        code, err = _config(partial)
        assert code != 0
        assert missing in err
