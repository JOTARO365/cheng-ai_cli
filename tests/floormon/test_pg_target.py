"""The database address: host:port is checked as text, a remote database needs TLS, and no typed text can add connection settings."""
from __future__ import annotations

import pytest

from floormon.store.target import Target, TargetError, from_env, parse


def test_the_normal_forms():
    assert parse("192.168.1.1:5432") == Target("192.168.1.1", 5432, "require")
    assert parse("192.168.1.1") == Target("192.168.1.1", 5432, "require")
    assert parse("db.example.com:6543").port == 6543 and parse("[2001:db8::1]:5433") == Target("2001:db8::1", 5433, "require")
    assert parse("127.0.0.1:5432") == Target("127.0.0.1", 5432, "prefer") and parse("localhost").local and parse("[::1]").local
    assert parse("192.168.1.1:5432").addr() == "192.168.1.1:5432" and parse("[2001:db8::1]:5433").addr() == "[2001:db8::1]:5433"


@pytest.mark.parametrize("text", ["", " ", "a b", "host:5432 ", "192.168.1.1:5432 sslmode=disable", "x@192.168.1.1", "u:p@10.0.0.1:5432", "10.0.0.1/db", "10.0.0.1?x=1",
                                  "10.0.0.1:5432;drop", "300.1.1.1", "1.2.3", "10.0.0.1:0", "10.0.0.1:65536", "10.0.0.1:-1", "10.0.0.1:abc", "10.0.0.1:", "10.0.0.1:٥٤٣٢",
                                  "::1", "2001:db8::1:5432", "[::1", "[::1]x", "[10.0.0.1]:5432", "-bad.example.com", "bad_name", "a" * 300, "host\n", "ho\x00st", "dbé.example.com",
                                  "10.0.0.1:5432:1", "%0d%0a", "'; --", "host,host2", "host&x=1", None, 5432, b"10.0.0.1"])
def test_bad_text_is_refused(text):
    with pytest.raises(TargetError):
        parse(text)


def test_a_remote_database_needs_tls_and_a_local_one_may_not():
    for mode in ("disable", "allow", "prefer"):
        with pytest.raises(TargetError, match="remote_needs_tls"):
            parse("192.168.1.1:5432", sslmode=mode)
    assert parse("192.168.1.1", sslmode="verify-full").sslmode == "verify-full" and parse("127.0.0.1", sslmode="disable").sslmode == "disable"
    with pytest.raises(TargetError, match="bad_sslmode"):
        parse("192.168.1.1", sslmode="sslmode=disable")


def test_env_prefers_the_single_address_and_keeps_the_old_pair():
    assert from_env({"FM_PG_ADDR": "10.1.2.3:5440"}).addr() == "10.1.2.3:5440"
    assert from_env({"FM_PG_ADDR": "10.1.2.3:5440", "FM_PG_HOST": "10.9.9.9", "FM_PG_PORT": "1"}).host == "10.1.2.3"
    assert from_env({"FM_PG_HOST": "10.1.2.3", "FM_PG_PORT": "5441"}).addr() == "10.1.2.3:5441"
    assert from_env({}) == Target("127.0.0.1", 5432, "prefer") and from_env({"FM_PG_HOST": "::1"}).local
    with pytest.raises(TargetError):
        from_env({"FM_PG_ADDR": "10.1.2.3:5440 extra"})


def test_the_old_database_name_in_the_first_role_migration_is_replaced_when_it_runs():
    import pathlib

    from floormon.store.migration_runner import for_database
    root = pathlib.Path(__file__).resolve().parents[2] / "floormon" / "store" / "migrations"
    text = (root / "202411260001_t65_roles_grants.sql").read_text(encoding="utf-8")
    out = for_database(text, 'vissanix"_uat')
    assert "ON DATABASE cheng" not in out and out.count('ON DATABASE "vissanix""_uat"') == 2                      # quoted, a quote inside is doubled
    assert for_database("select 'cheng' as n; GRANT x ON DATABASE chengdu TO y", "d") == "select 'cheng' as n; GRANT x ON DATABASE chengdu TO y"
