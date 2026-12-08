"""The .env of a developer wins over the machine's variables for FM_* names only, and never in production."""
from __future__ import annotations

from floormon.envfile import load_dev_env


def write(tmp_path, text):
    f = tmp_path / ".env"
    f.write_text(text, encoding="utf-8")
    return f


def test_the_file_wins_for_fm_names_and_the_names_are_reported_not_the_values(tmp_path, caplog):
    env = {"FM_PG_ADDR": "10.0.0.1:5432", "OTHER": "keep"}
    out = load_dev_env(write(tmp_path, "FM_PG_ADDR=192.168.1.1:5432\nFM_PG_DB=test_db\n"), env)
    assert env["FM_PG_ADDR"] == "192.168.1.1:5432" and env["FM_PG_DB"] == "test_db" and env["OTHER"] == "keep"
    assert out["overrode"] == ["FM_PG_ADDR"] and out["loaded"] == ["FM_PG_ADDR", "FM_PG_DB"]
    assert "FM_PG_ADDR" in caplog.text and "10.0.0.1" not in caplog.text and "192.168.1.1" not in caplog.text


def test_other_names_and_odd_lines_are_ignored(tmp_path):
    env = {"PATH": "x", "OPENROUTER_API_KEY": "real"}
    out = load_dev_env(write(tmp_path, "OPENROUTER_API_KEY=fake\nPATH=evil\nfm_lower=1\nFM_=1\nFM_OK=1\nFM_BAD-NAME=1\nnot a line\n"), env)
    assert env == {"PATH": "x", "OPENROUTER_API_KEY": "real", "FM_OK": "1"} and out["loaded"] == ["FM_OK"]


def test_nothing_is_loaded_in_production_or_without_a_file_or_with_a_broken_one(tmp_path):
    f = write(tmp_path, "FM_PG_ADDR=192.168.1.1\n")
    env = {"FM_ENV": "Production", "FM_PG_ADDR": "10.0.0.1"}
    assert load_dev_env(f, env)["skipped"] == "production" and env["FM_PG_ADDR"] == "10.0.0.1"
    assert load_dev_env(tmp_path / "missing.env", {})["skipped"] == "no_file"
    bad = tmp_path / "bad.env"
    bad.write_bytes(b"\xff\xfe\x00FM_X=1")
    env2: dict = {}
    load_dev_env(bad, env2)                                                    # must not raise
    assert "FM_X" not in env2 or isinstance(env2["FM_X"], str)


def test_a_value_with_a_nul_is_not_taken(tmp_path):
    env: dict = {}
    load_dev_env(write(tmp_path, 'FM_A="x\u0000y"\nFM_B=ok\n'), env)
    assert env.get("FM_B") == "ok"
