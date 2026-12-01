"""
tests/floormon/test_google.py
-----------------------------
Sign in with Google: the client file, the redirect, the token exchange, ID token
checks, invite-only binding, and the routes.  Google is a fake with its own RSA
key; nothing leaves the machine.

Run:
    .venv/Scripts/python.exe -m pytest tests/floormon/test_google.py -q
"""
from __future__ import annotations

import base64
import hashlib
import json
import time
from urllib.parse import parse_qs, urlsplit

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi.testclient import TestClient

from floormon.accounts import google as google_module
from floormon.accounts import passwords
from floormon.accounts.cli import run as cli_run
from floormon.accounts.google import GoogleError, GoogleLogin, load_client
from floormon.accounts.repo import MemoryRepo
from floormon.accounts.service import NO_PASSWORD, AccountError, AccountService
from floormon.server import auth
from floormon.server.app import create_app
from floormon.server.run import _LabStore

ORIGIN = "http://127.0.0.1:8765"
CLIENT_ID = "123-test.apps.googleusercontent.com"
CLIENT_SECRET = "test-client-secret-value"      # fake, for this test only
OWNER_PW = "owner-test-pass-71"
GMAIL = "somchai@gmail.com"

KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
OTHER_KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)


def _jwk(key, kid="k1") -> dict:
    data = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(key.public_key()))
    return {**data, "kid": kid, "alg": "RS256", "use": "sig"}


def _claims(nonce: str, **changes) -> dict:
    now = int(time.time())
    claims = {"iss": "https://accounts.google.com", "aud": CLIENT_ID, "azp": CLIENT_ID,
              "sub": "g-1001", "email": GMAIL, "email_verified": True, "nonce": nonce,
              "iat": now, "exp": now + 3600, **changes}
    return {k: v for k, v in claims.items() if v is not None}


def _token(claims: dict, key=KEY, kid="k1", algorithm="RS256") -> str:
    return jwt.encode(claims, key, algorithm=algorithm, headers={"kid": kid})


class _Reply:
    def __init__(self, status: int, body) -> None:
        self.status_code, self._body = status, body

    def json(self):
        if isinstance(self._body, Exception):
            raise self._body
        return self._body

    def raise_for_status(self) -> None:
        if self.status_code >= 400:
            raise RuntimeError(self.status_code)


class _FakeGoogle:
    """Answers the token and key endpoints."""

    def __init__(self) -> None:
        self.claims: dict = {}
        self.posted: list = []
        self.key_fetches = 0
        self.token_reply: _Reply | Exception | None = None
        self.nonce = ""

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def post(self, url, data):
        self.posted.append((url, data))
        if isinstance(self.token_reply, Exception):
            raise self.token_reply
        if self.token_reply is not None:
            return self.token_reply
        return _Reply(200, {"id_token": _token(_claims(self.nonce, **self.claims))})

    def get(self, url):
        self.key_fetches += 1
        return _Reply(200, {"keys": [_jwk(KEY)]})


class _Clock:
    now = 1000.0

    def __call__(self) -> float:
        return self.now


@pytest.fixture(autouse=True)
def _quick_hashes(monkeypatch):
    monkeypatch.setattr(passwords, "SCRYPT_P", 1)
    saved = auth._CURRENT_VERIFIER
    yield
    auth.inject_verifier(saved)


def _client_file(tmp_path, section="web"):
    path = tmp_path / "google_client.json"
    path.write_text(json.dumps({section: {"client_id": CLIENT_ID,
                                          "client_secret": CLIENT_SECRET}}), encoding="utf-8")
    return path


def _google(tmp_path):
    fake, clock = _FakeGoogle(), _Clock()
    return GoogleLogin(_client_file(tmp_path), http=lambda: fake, clock=clock), fake, clock


def _accounts() -> AccountService:
    accounts = AccountService(MemoryRepo())
    accounts.create_first_owner("boss", "Boss", OWNER_PW)
    accounts.create_user(accounts.repo.get_user("boss"), username="somchai", name="สมชาย",
                         role="it_staff", dept="it", password="", email=" SomChai@Gmail.com ")
    return accounts


def _code(call, *args, **kwargs) -> str:
    with pytest.raises((AccountError, GoogleError)) as caught:
        call(*args, **kwargs)
    return caught.value.code


# ── the client file ─────────────────────────────────────────────────────────

@pytest.mark.parametrize("section", ["web", "installed"])
def test_client_file(tmp_path, section):
    client = load_client(_client_file(tmp_path, section))
    assert client.client_id == CLIENT_ID
    assert CLIENT_SECRET not in repr(client)


@pytest.mark.parametrize("content", [
    "", "[]", "{broken", "{}", '{"web": 5}', '{"web": {"client_id": "x", "client_secret": "y"}}',
    '{"web": {"client_id": "1.apps.googleusercontent.com"}}',
])
def test_an_unusable_client_file_turns_google_off(tmp_path, content, caplog):
    path = tmp_path / "c.json"
    path.write_text(content, encoding="utf-8")
    assert load_client(path) is None
    assert GoogleLogin(path).available() is False


def test_no_client_file(tmp_path):
    login = GoogleLogin(tmp_path / "missing.json")
    assert login.available() is False
    assert _code(login.begin, f"{ORIGIN}/auth/google/callback") == "google_off"


@pytest.mark.parametrize("secret, code, saved", [
    (f"  {CLIENT_SECRET} ", 0, True), ("", 1, False), ("short", 1, False),
    ("with space inside", 1, False), ("\x16pasted-wrong-value", 1, False),
])
def test_save_the_client_from_the_command_line(tmp_path, monkeypatch, capsys, secret, code, saved):
    path = tmp_path / "auth" / "google_client.json"
    monkeypatch.setenv("FM_GOOGLE_CLIENT_FILE", str(path))
    result = cli_run(["set-google-client"], None, read=lambda _: f" {CLIENT_ID} ",
                     read_secret=lambda _: secret)
    out = capsys.readouterr().out
    assert result == code and path.is_file() is saved
    assert CLIENT_SECRET not in out
    if saved:
        client = load_client(path)
        assert (client.client_id, client.client_secret) == (CLIENT_ID, CLIENT_SECRET)


def test_a_wrong_client_id_keeps_the_old_file(tmp_path, monkeypatch):
    path = _client_file(tmp_path)
    monkeypatch.setenv("FM_GOOGLE_CLIENT_FILE", str(path))
    before = path.read_bytes()
    assert cli_run(["set-google-client"], None, read=lambda _: "not-a-client-id",
                   read_secret=lambda _: CLIENT_SECRET) == 1
    assert path.read_bytes() == before


# ── the round trip ──────────────────────────────────────────────────────────

def _begin(login, fake):
    state, url = login.begin(f"{ORIGIN}/auth/google/callback")
    query = {k: v[0] for k, v in parse_qs(urlsplit(url).query).items()}
    fake.nonce = query["nonce"]
    return state, url, query


def test_the_redirect_asks_only_for_identity_and_uses_pkce(tmp_path):
    login, fake, _ = _google(tmp_path)
    state, url, query = _begin(login, fake)
    assert url.startswith("https://accounts.google.com/o/oauth2/v2/auth?")
    assert query["scope"] == "openid email profile"
    assert query["state"] == state and query["response_type"] == "code"
    assert query["code_challenge_method"] == "S256"
    assert CLIENT_SECRET not in url and "access_type" not in query
    claims = login.finish(state, state, "the-code")
    assert claims["sub"] == "g-1001"
    (sent_url, data), = fake.posted
    assert sent_url == "https://oauth2.googleapis.com/token"
    challenge = base64.urlsafe_b64encode(
        hashlib.sha256(data["code_verifier"].encode()).digest()).rstrip(b"=").decode()
    assert challenge == query["code_challenge"]
    assert data["redirect_uri"] == f"{ORIGIN}/auth/google/callback"


def test_a_state_works_once_and_only_in_the_browser_that_started(tmp_path):
    login, fake, clock = _google(tmp_path)
    state, _, _ = _begin(login, fake)
    assert _code(login.finish, state, "other-cookie", "c") == "google_expired"
    assert _code(login.finish, state, "", "c") == "google_expired"
    assert _code(login.finish, "unknown", "unknown", "c") == "google_expired"
    login.finish(state, state, "c")
    assert _code(login.finish, state, state, "c") == "google_expired"
    late, _, _ = _begin(login, fake)
    clock.now += google_module.PENDING_SEC + 1
    assert _code(login.finish, late, late, "c") == "google_expired"


def test_pending_sign_ins_are_bounded(tmp_path):
    login, _, _ = _google(tmp_path)
    for _ in range(google_module.PENDING_MAX + 20):
        login.begin(f"{ORIGIN}/auth/google/callback")
    assert len(login._pending) == google_module.PENDING_MAX


@pytest.mark.parametrize("reply, why", [
    (OSError("no network"), "google_unreachable"),
    (_Reply(400, {"error": "invalid_grant"}), "google_failed"),
    (_Reply(200, {}), "google_failed"),
    (_Reply(200, ValueError("html")), "google_failed"),
    (_Reply(500, {"id_token": "x.y.z"}), "google_failed"),
])
def test_a_refused_code(tmp_path, reply, why, caplog):
    login, fake, _ = _google(tmp_path)
    state, _, _ = _begin(login, fake)
    fake.token_reply = reply
    assert _code(login.finish, state, state, "secret-code") == why
    assert CLIENT_SECRET not in caplog.text and "secret-code" not in caplog.text


def test_empty_code(tmp_path):
    login, fake, _ = _google(tmp_path)
    state, _, _ = _begin(login, fake)
    assert _code(login.finish, state, state, "") == "google_failed"
    assert fake.posted == []


# ── the ID token ────────────────────────────────────────────────────────────

@pytest.mark.parametrize("changes", [
    {"iss": "https://evil.example"}, {"aud": "other.apps.googleusercontent.com"},
    {"aud": [CLIENT_ID, "other"]}, {"azp": "other"}, {"exp": int(time.time()) - 3600},
    {"nonce": "wrong"}, {"nonce": None}, {"sub": None}, {"sub": ""}, {"exp": None},
])
def test_wrong_claims_are_refused(tmp_path, changes):
    login, _, _ = _google(tmp_path)
    claims = _claims("n-1")
    claims.update({k: v for k, v in changes.items() if v is not None})
    for key, value in changes.items():
        if value is None:
            claims.pop(key, None)
    assert _code(login.verify, _token(claims), CLIENT_ID, "n-1") == "google_failed"


def test_the_short_issuer_form_is_accepted(tmp_path):
    login, _, _ = _google(tmp_path)
    token = _token(_claims("n", iss="accounts.google.com"))
    assert login.verify(token, CLIENT_ID, "n")["sub"] == "g-1001"


def test_forged_signatures_are_refused(tmp_path):
    login, _, _ = _google(tmp_path)
    claims = _claims("n")
    assert _code(login.verify, _token(claims, key=OTHER_KEY), CLIENT_ID, "n") == "google_failed"
    hmac_token = jwt.encode(claims, "k" * 40, algorithm="HS256", headers={"kid": "k1"})
    assert _code(login.verify, hmac_token, CLIENT_ID, "n") == "google_failed"
    unsigned = jwt.encode(claims, None, algorithm="none", headers={"kid": "k1"})
    assert _code(login.verify, unsigned, CLIENT_ID, "n") == "google_failed"
    assert _code(login.verify, "not-a-token", CLIENT_ID, "n") == "google_failed"
    tampered = _token(claims).split(".")
    tampered[1] = base64.urlsafe_b64encode(json.dumps(
        {**claims, "sub": "g-9999"}).encode()).rstrip(b"=").decode()
    assert _code(login.verify, ".".join(tampered), CLIENT_ID, "n") == "google_failed"


def test_keys_are_cached_and_unknown_ids_do_not_hammer_google(tmp_path):
    login, fake, clock = _google(tmp_path)
    for _ in range(3):
        login.verify(_token(_claims("n")), CLIENT_ID, "n")
    assert fake.key_fetches == 1
    for _ in range(5):
        assert _code(login.verify, _token(_claims("n"), kid="zz"), CLIENT_ID, "n") == "google_failed"
    assert fake.key_fetches == 1
    clock.now += google_module.KEYS_TTL_SEC + 1
    login.verify(_token(_claims("n")), CLIENT_ID, "n")
    assert fake.key_fetches == 2


# ── invite only ─────────────────────────────────────────────────────────────

def test_an_invited_address_signs_in_and_is_bound():
    accounts = _accounts()
    stored = accounts.repo.get_user("somchai")
    assert stored["email"] == GMAIL and stored["password_hash"] == NO_PASSWORD
    assert stored["must_change"] is False
    token, user = accounts.login_google(_claims("n"))
    assert user["username"] == "somchai" and user["google_linked"] is True
    assert accounts.session(token)["role"] == "it_staff"
    # later sign-ins go by the Google account id, even if the address changed there
    accounts.login_google(_claims("n", email="renamed@gmail.com"))


def test_the_same_address_with_another_google_account_is_refused():
    accounts = _accounts()
    accounts.login_google(_claims("n"))
    assert _code(accounts.login_google, _claims("n", sub="g-2002")) == "google_not_invited"


@pytest.mark.parametrize("changes, why", [
    ({"email": "stranger@gmail.com"}, "google_not_invited"),
    ({"email_verified": False}, "google_not_verified"),
    ({"email_verified": None}, "google_not_verified"),
    ({"email": None}, "google_not_verified"),
    ({"email": "somchai@example.com"}, "google_not_verified"),     # not Google's domain
    ({"email": "somchai@gmail.com.evil.example"}, "google_not_verified"),
])
def test_strangers_and_unverified_addresses(changes, why):
    accounts = _accounts()
    claims = _claims("n")
    for key, value in changes.items():
        claims.pop(key, None) if value is None else claims.__setitem__(key, value)
    assert _code(accounts.login_google, claims) == why
    assert accounts.repo.get_user("somchai")["google_sub"] is None


def test_a_workspace_address_is_accepted():
    accounts = _accounts()
    accounts.update_user(accounts.repo.get_user("boss"), "somchai", {"email": "s@factory.co.th"})
    accounts.login_google(_claims("n", email="s@factory.co.th", hd="factory.co.th"))


def test_a_disabled_user_cannot_use_google():
    accounts = _accounts()
    token, _ = accounts.login_google(_claims("n"))
    accounts.update_user(accounts.repo.get_user("boss"), "somchai", {"status": "disabled"})
    assert accounts.session(token) is None
    assert _code(accounts.login_google, _claims("n")) == "google_not_invited"


def test_changing_the_address_unlinks_and_signs_out():
    accounts = _accounts()
    boss = accounts.repo.get_user("boss")
    token, _ = accounts.login_google(_claims("n"))
    user, changed = accounts.update_user(boss, "somchai", {"email": "new@gmail.com"})
    assert user["google_linked"] is False and changed == {"email": "new@gmail.com"}
    assert accounts.session(token) is None
    assert _code(accounts.login_google, _claims("n")) == "google_not_invited"
    accounts.login_google(_claims("n", sub="g-3", email="new@gmail.com"))


def test_linking_your_own_address_keeps_you_signed_in():
    accounts = _accounts()
    token, _ = accounts.login("boss", OWNER_PW)
    accounts.update_user(accounts.repo.get_user("boss"), "boss", {"email": "boss@gmail.com"})
    assert accounts.session(token)
    accounts.login_google(_claims("n", sub="g-boss", email="boss@gmail.com"))
    accounts.login("boss", OWNER_PW)                      # the password still works


def test_google_discards_an_unused_temporary_password():
    accounts = _accounts()
    boss = accounts.repo.get_user("boss")
    accounts.create_user(boss, username="nok", name="Nok", role="guest", dept="",
                         password="temporary-pass-55", email="nok@gmail.com")
    token, user = accounts.login_google(_claims("n", sub="g-nok", email="nok@gmail.com"))
    assert user["must_change"] is False and accounts.session(token)
    assert _code(accounts.login, "nok", "temporary-pass-55") == "invalid_login"


@pytest.mark.parametrize("password", ["!", "", "anything-long-1"])
def test_a_google_only_account_has_no_password(password):
    accounts = _accounts()
    assert _code(accounts.login, "somchai", password) == "invalid_login"


def test_an_address_belongs_to_one_user():
    accounts = _accounts()
    boss = accounts.repo.get_user("boss")
    assert _code(accounts.update_user, boss, "boss", {"email": GMAIL}) == "email_taken"
    assert _code(accounts.create_user, boss, username="dup", name="D", role="guest", dept="",
                 password="", email=GMAIL.upper()) == "email_taken"


@pytest.mark.parametrize("email", ["x", "a@b", "a b@gmail.com", "a@gmail.com\r\nx", 5,
                                   "ก@gmail.com", "a" * 300 + "@gmail.com"])
def test_bad_addresses(email):
    accounts = _accounts()
    assert _code(accounts.update_user, accounts.repo.get_user("boss"), "somchai",
                 {"email": email}) == "bad_email"


def test_without_the_columns_google_is_off():
    accounts = _accounts()
    accounts.repo.google_ready = False
    boss = accounts.repo.get_user("boss")
    assert _code(accounts.login_google, _claims("n")) == "google_off"
    assert _code(accounts.update_user, boss, "somchai", {"email": "z@gmail.com"}) == "google_off"
    accounts.create_user(boss, username="plain", name="P", role="guest", dept="",
                         password="temporary-pass-55", email="")


def test_set_email_from_the_command_line(capsys):
    accounts = _accounts()
    answers = iter(["Boss@Gmail.com"])
    assert cli_run(["set-email", "boss"], accounts, read=lambda _: next(answers)) == 0
    assert accounts.repo.get_user("boss")["email"] == "boss@gmail.com"
    assert cli_run(["set-email", "ghost"], accounts, read=lambda _: "x") == 1
    assert cli_run(["set-email", "boss"], accounts, read=lambda _: GMAIL) == 1
    assert "already" in capsys.readouterr().out


# ── routes ──────────────────────────────────────────────────────────────────

def _app(tmp_path):
    login, fake, _ = _google(tmp_path)
    accounts, store = _accounts(), _LabStore()
    app = create_app(store=store, floor_data={}, accounts=accounts, google=login, monitoring=True,
                     public_base_url=ORIGIN, allowed_origins=frozenset({ORIGIN}))
    client = TestClient(app, base_url=ORIGIN, client=("127.0.0.1", 50000),
                        follow_redirects=False)
    return client, fake, accounts, store, login


def _start(client, fake):
    reply = client.get("/auth/google/start")
    assert reply.status_code == 303, reply.text
    query = {k: v[0] for k, v in parse_qs(urlsplit(reply.headers["location"]).query).items()}
    fake.nonce = query["nonce"]
    return reply, query


def test_mode_says_whether_google_is_offered(tmp_path):
    client, _, accounts, _, login = _app(tmp_path)
    assert client.get("/api/v1/auth/mode").json()["data"] == {"mode": "password", "google": True}
    accounts.repo.google_ready = False
    assert client.get("/api/v1/auth/mode").json()["data"]["google"] is False
    accounts.repo.google_ready = True
    login.path.unlink()
    assert client.get("/api/v1/auth/mode").json()["data"]["google"] is False
    assert client.get("/auth/google/start").headers["location"].endswith("error=google_off")


def test_full_sign_in(tmp_path):
    client, fake, _, store, _ = _app(tmp_path)
    reply, query = _start(client, fake)
    assert query["redirect_uri"] == f"{ORIGIN}/auth/google/callback"
    cookie = reply.headers["set-cookie"].lower()
    assert "httponly" in cookie and "samesite=lax" in cookie and "path=/auth/google" in cookie
    done = client.get(f"/auth/google/callback?state={query['state']}&code=abc")
    assert done.status_code == 303
    assert done.headers["location"] == "/viewer/app.html?building=rpd"
    cookies = ", ".join(done.headers.get_list("set-cookie")).lower()
    assert "fm_session=" in cookies and "samesite=strict" in cookies
    assert client.get("/api/v1/status").status_code == 200
    assert [(e.action, e.actor) for e in store.list_audit()] == [("login_google", "somchai")]


def test_a_stranger_is_sent_back_and_recorded_without_the_address(tmp_path):
    client, fake, _, store, _ = _app(tmp_path)
    fake.claims = {"email": "stranger@gmail.com", "sub": "g-x"}
    _, query = _start(client, fake)
    done = client.get(f"/auth/google/callback?state={query['state']}&code=abc")
    assert done.headers["location"] == "/viewer/login.html?error=google_not_invited"
    assert "fm_session=" not in ", ".join(done.headers.get_list("set-cookie"))
    assert client.get("/api/v1/status").status_code == 401
    (row,) = store.list_audit()
    assert row.action == "login_google_failed" and row.actor == "(unknown)"
    assert "stranger" not in json.dumps(row.detail)


def test_a_callback_from_another_browser_is_refused(tmp_path):
    client, fake, _, _, _ = _app(tmp_path)
    _, query = _start(client, fake)
    client.cookies.clear()
    done = client.get(f"/auth/google/callback?state={query['state']}&code=abc")
    assert done.headers["location"].endswith("error=google_expired")
    assert fake.posted == []


@pytest.mark.parametrize("query, why", [
    ("error=access_denied", "google_cancelled"), ("", "google_expired"),
    ("state=%3Cscript%3E&code=1", "google_expired"),
])
def test_odd_callbacks(tmp_path, query, why):
    client, *_ = _app(tmp_path)
    done = client.get(f"/auth/google/callback?{query}")
    assert done.headers["location"] == f"/viewer/login.html?error={why}"


@pytest.mark.parametrize("headers", [{"x-forwarded-for": "1.2.3.4"}, {"host": "evil.example"}])
def test_google_sign_in_is_local_only(tmp_path, headers):
    client, *_ = _app(tmp_path)
    for path in ("/auth/google/start", "/auth/google/callback?state=a&code=b"):
        assert client.get(path, headers=headers).status_code == 403


def test_another_local_name_is_moved_to_the_registered_one(tmp_path):
    client, *_ = _app(tmp_path)
    reply = client.get("/auth/google/start", headers={"host": "localhost:8765"})
    assert reply.headers["location"] == f"{ORIGIN}/auth/google/start"
    assert "set-cookie" not in reply.headers


def test_the_users_api_manages_addresses(tmp_path):
    client, _, accounts, store, _ = _app(tmp_path)
    headers = {"origin": ORIGIN}
    client.post("/api/v1/auth/login", json={"username": "boss", "password": OWNER_PW},
                headers=headers)
    listed = client.get("/api/v1/users").json()["data"]
    assert listed["google"] is True
    assert {u["username"]: u["email"] for u in listed["users"]}["somchai"] == GMAIL
    assert "g-1001" not in json.dumps(listed)
    reply = client.patch("/api/v1/users/somchai", json={"email": "two@gmail.com"}, headers=headers)
    assert reply.status_code == 200
    new = {"username": "nok", "name": "N", "role": "guest", "dept": "", "email": "nok@gmail.com"}
    assert client.post("/api/v1/users", json=new, headers=headers).status_code == 201
    assert "gmail.com" not in json.dumps([e.detail for e in store.list_audit()])
    assert store.list_audit()[1].detail["email"] == "set"
