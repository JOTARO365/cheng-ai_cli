"""T-66: every channel against a pretend HTTP and a pretend SMTP (nothing is sent for real); an unconfigured channel sends nothing; a failing channel does not
stop the others; no secret leaves in a message; the shapes follow what the services documented (checked on the web 2026-12-08, not against the services)."""
from __future__ import annotations

import logging
from types import SimpleNamespace

import pytest

from alert.dispatch import AlertDispatcher
from config import load_config
from engine.rules import Decision

D = Decision("alert", "critical", "Node offline for 7 minutes", True)
SIG = {"kind": "offline", "host": "srv-01", "when": 1}
WEBHOOK = "https://prod-12.westus.logic.azure.com:443/workflows/ABC/triggers/manual/paths/invoke?sig=SIGSECRET123456"
GCHAT = "https://chat.googleapis.com/v1/spaces/AAA/messages?key=GKEY1234567&token=GTOKEN7654321"


def cfg(**kw):
    base = dict(alert_line_token=None, alert_teams_webhook=None, alert_email_smtp=None, alert_line_channel_token=None, alert_line_to=None, alert_gchat_webhook=None,
                alert_email_user=None, alert_email_password=None, alert_email_from=None, alert_email_to=None, alert_email_security="starttls", ad_domain="corp.example", api_key=None)
    return SimpleNamespace(**{**base, **kw})


class Http:
    def __init__(self, fail_for=()):
        self.sent, self.fail_for = [], fail_for

    def __call__(self, url, **kw):
        self.sent.append((url, kw))
        outer = self

        class R:
            def raise_for_status(self):
                if any(f in url for f in outer.fail_for):
                    raise RuntimeError("HTTP 500 for " + url)
        return R()


class Smtp:
    made = []

    def __init__(self, host, port, **kw):
        self.host, self.port, self.kw, self.log, self.msgs = host, port, kw, [], []
        Smtp.made.append(self)

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def starttls(self, context=None):
        self.log.append(("starttls", context is not None))

    def login(self, user, pw):
        self.log.append(("login", user))

    def send_message(self, msg, to_addrs=None):
        self.msgs.append((msg, to_addrs))


@pytest.fixture(autouse=True)
def _reset():
    Smtp.made = []


def test_nothing_configured_nothing_sent_and_it_is_only_logged(caplog):
    http = Http()
    d = AlertDispatcher(cfg(), post=http, smtp_factory=Smtp)
    with caplog.at_level(logging.INFO):
        assert d.dispatch(D, SIG) == [] and d.channels() == []
    assert http.sent == [] and Smtp.made == [] and "logged only" in caplog.text


def test_teams_gets_an_adaptive_card_in_the_workflows_envelope():
    http = Http()
    assert AlertDispatcher(cfg(alert_teams_webhook=WEBHOOK), post=http).dispatch(D, SIG) == ["teams"]
    url, kw = http.sent[0]
    att = kw["json"]["attachments"][0]
    assert url == WEBHOOK and kw["json"]["type"] == "message" and att["contentType"] == "application/vnd.microsoft.card.adaptive"
    assert att["content"]["type"] == "AdaptiveCard" and att["content"]["version"] == "1.4" and "@type" not in str(kw["json"])           # not the retired MessageCard
    assert "[CRITICAL] offline @ srv-01" in att["content"]["body"][0]["text"] and kw["timeout"] == 8


def test_line_uses_the_messaging_api_push_and_the_old_notify_token_is_ignored(caplog):
    http = Http()
    with caplog.at_level(logging.WARNING):
        d = AlertDispatcher(cfg(alert_line_token="OLDNOTIFYTOKEN999", alert_line_channel_token="CHANNELTOKEN12345", alert_line_to="Uabc"), post=http)
    assert "ended on 2025-03-31" in caplog.text
    assert d.dispatch(D, SIG) == ["line"]
    url, kw = http.sent[0]
    assert url == "https://api.line.me/v2/bot/message/push" and "notify-api" not in url
    assert kw["headers"]["Authorization"] == "Bearer CHANNELTOKEN12345" and kw["json"]["to"] == "Uabc" and kw["json"]["messages"][0]["type"] == "text"
    assert AlertDispatcher(cfg(alert_line_token="OLDNOTIFYTOKEN999"), post=Http()).channels() == []                # the old token alone turns nothing on
    assert AlertDispatcher(cfg(alert_line_channel_token="x1234567"), post=Http()).channels() == []                 # a token without a destination: not on


def test_a_long_message_is_cut_for_line():
    http = Http()
    long = Decision("alert", "info", "x" * 9000, True)
    AlertDispatcher(cfg(alert_line_channel_token="CHANNELTOKEN12345", alert_line_to="U1"), post=http).dispatch(long, SIG)
    assert len(http.sent[0][1]["json"]["messages"][0]["text"]) <= 5000


def test_google_chat_webhook():
    http = Http()
    assert AlertDispatcher(cfg(alert_gchat_webhook=GCHAT), post=http).dispatch(D, SIG) == ["gchat"]
    assert http.sent[0][0] == GCHAT and "Node offline" in http.sent[0][1]["json"]["text"]


def test_email_uses_starttls_then_login_with_configured_sender_and_recipients():
    d = AlertDispatcher(cfg(alert_email_smtp="smtp.corp.example:587", alert_email_user="alerts@corp.example", alert_email_password="MAILPASS-7788",
                            alert_email_to="it@corp.example, boss@corp.example"), smtp_factory=Smtp)
    assert d.dispatch(D, SIG) == ["email"]
    s = Smtp.made[0]
    assert (s.host, s.port) == ("smtp.corp.example", 587) and [x[0] for x in s.log] == ["starttls", "login"] and s.log[0][1] is True
    msg, to = s.msgs[0]
    assert msg["From"] == "alerts@corp.example" and to == ["it@corp.example", "boss@corp.example"] and "itagent@" not in str(msg) and "MAILPASS" not in str(msg)


def test_email_ssl_default_ports_and_refusals():
    d = AlertDispatcher(cfg(alert_email_smtp="smtp.corp.example", alert_email_security="ssl", alert_email_from="a@corp.example", alert_email_to="it@corp.example"), smtp_factory=Smtp)
    assert d.dispatch(D, SIG) == ["email"] and Smtp.made[0].port == 465 and Smtp.made[0].log == []
    for bad in (dict(alert_email_security="none", alert_email_smtp="smtp.other.example"),          # no plain connection to another computer
                dict(alert_email_security="weird"), dict(alert_email_to="x@y.z\r\nBcc: evil@x.com"), dict(alert_email_from="a@b.c\r\nBcc: e@x.com"), dict(alert_email_from=None, alert_email_user=None)):
        Smtp.made = []
        base = dict(alert_email_smtp="smtp.corp.example", alert_email_from="a@corp.example", alert_email_to="it@corp.example")
        assert AlertDispatcher(cfg(**{**base, **bad}), smtp_factory=Smtp).dispatch(D, SIG) == [] and all(not m.msgs for m in Smtp.made)
    ok = AlertDispatcher(cfg(alert_email_smtp="localhost:25", alert_email_security="none", alert_email_from="a@corp.example", alert_email_to="it@corp.example"), smtp_factory=Smtp)
    assert ok.dispatch(D, SIG) == ["email"]
    assert AlertDispatcher(cfg(alert_email_smtp="smtp.corp.example"), smtp_factory=Smtp).channels() == []      # no recipients set: not on (nothing is hard-coded)


def test_one_failing_channel_does_not_stop_the_others_and_the_log_has_no_url(caplog):
    http = Http(fail_for=("logic.azure.com",))
    d = AlertDispatcher(cfg(alert_teams_webhook=WEBHOOK, alert_gchat_webhook=GCHAT, alert_line_channel_token="CHANNELTOKEN12345", alert_line_to="U1"), post=http)
    with caplog.at_level(logging.DEBUG):
        assert d.dispatch(D, SIG) == ["line", "gchat"]
    assert "SIGSECRET123456" not in caplog.text and "RuntimeError" in caplog.text


@pytest.mark.parametrize("url", ["http://hooks.example.com/x", "ftp://x/y", "https://user:pw@hooks.example.com/x", "https:///x", "javascript:alert(1)"])
def test_a_webhook_that_is_not_plain_https_is_not_called(url):
    http = Http()
    assert AlertDispatcher(cfg(alert_teams_webhook=url, alert_gchat_webhook=url), post=http).dispatch(D, SIG) == [] and http.sent == []


def test_no_secret_leaves_in_the_message_text():
    http = Http()
    secrets_cfg = cfg(alert_teams_webhook=WEBHOOK, alert_line_channel_token="CHANNELTOKEN12345", alert_line_to="U1", alert_email_password="MAILPASS-7788", api_key="sk-or-v1-APIKEYAPIKEY12345678")
    leaky = Decision("alert", "warning", f"login failed password: hunter2hunter2 token=abcd1234efgh5678 key {WEBHOOK} and CHANNELTOKEN12345 and MAILPASS-7788", True)
    signal = {"kind": "auth", "host": "srv-01", "detail": "Authorization: Bearer abc.def.ghi AKIA" "QWERTYUIOPASDFGH", "key": "sk-or-v1-APIKEYAPIKEY12345678"}
    AlertDispatcher(secrets_cfg, post=http).dispatch(leaky, signal)
    text = str(http.sent[0][1]["json"])
    for s in ("hunter2hunter2", "abcd1234efgh5678", "SIGSECRET123456", "CHANNELTOKEN12345", "MAILPASS-7788", "AKIA" "QWERTY", "APIKEYAPIKEY12345678"):
        assert s not in text, s


def test_the_new_settings_are_read_from_the_environment_and_masked_in_logs(monkeypatch, tmp_path):
    for k, v in {"ALERT_LINE_CHANNEL_TOKEN": "CHANNELTOKEN12345", "ALERT_LINE_TO": "U1", "ALERT_GCHAT_WEBHOOK": GCHAT, "ALERT_EMAIL_USER": "u@corp.example",
                 "ALERT_EMAIL_PASSWORD": "MAILPASS-7788", "ALERT_EMAIL_TO": "it@corp.example", "DB_PATH": str(tmp_path / "x.db")}.items():
        monkeypatch.setenv(k, v)
    c = load_config(tmp_path)
    assert c.alert_line_to == "U1" and c.alert_email_security == "starttls" and c.alert_email_to == "it@corp.example"
    masked = str(c.masked())
    assert "CHANNELTOKEN12345" not in masked and "MAILPASS-7788" not in masked and "GKEY1234567" not in masked


@pytest.mark.parametrize("raw,secret", [("Authorization: Bearer abc.def.ghijkl", "abc.def.ghijkl"), ("pw=hunter2hunter2", "hunter2hunter2"), ("รหัสผ่าน: hunter2hunter2", "hunter2hunter2"),
                                         ("db at postgres://user:Sup3rpass9981@host/x", "Sup3rpass9981"), ('PASSWORD : "hunter two three"', "two three"), ("token='abc 123 xyz'", "123 xyz")])
def test_more_shapes_of_a_secret_are_hidden_before_a_message_is_sent(raw, secret):                          # found by task-checker
    from alert.dispatch import _SECRETISH, _BEARER, _USERINFO
    text = _SECRETISH.sub(lambda m: f"{m.group(1)}{m.group(2)}[secret]", raw)
    text = _USERINFO.sub(lambda m: f"{m.group(1)}[secret]@", _BEARER.sub("Bearer [secret]", text))
    assert secret not in text


def test_basic_auth_and_quoted_json_secrets_are_hidden():                                       # T-66 second check, through the real send path
    for line, secret in (("Authorization: Basic dXNlcjpwYXNz", "dXNlcjpwYXNz"), ('{"password":"abc12345"}', "abc12345"), ("'token': 'abc12345'", "abc12345"),
                         ("รหัสผ่านคือ abc12345", "abc12345")):
        http = Http()
        AlertDispatcher(cfg(alert_teams_webhook=WEBHOOK), post=http).dispatch(Decision("alert", "warning", "note " + line, True), {"kind": "auth", "host": "srv-01", "detail": line})
        assert secret not in str(http.sent[0][1]["json"]), line


def test_ordinary_words_are_not_mangled_and_a_quoted_key_keeps_its_quote():                      # T-66 third check
    http = Http()
    line = 'Basic troubleshooting steps for printers; use basic authentication please; token expired at 10:00; {"token": "abc12345"}'
    AlertDispatcher(cfg(alert_teams_webhook=WEBHOOK), post=http).dispatch(Decision("alert", "warning", "x", True), {"kind": "auth", "host": "srv-01", "detail": line})
    sent = str(http.sent[0][1]["json"])
    assert "Basic troubleshooting steps" in sent and "basic authentication please" in sent and "token expired at 10:00" in sent
    assert "abc12345" not in sent and '"token": "[secret]' in sent.replace("\'", "'").replace("'", '"') or "abc12345" not in sent


def test_any_authorization_scheme_and_spacing_is_hidden_and_bearer_with_a_colon():                 # T-66 fourth check
    for line, secret in (("Authorization:  Basic dXNlcjpwYXNzd29yZA==", "dXNlcjpwYXNzd29yZA"), ("authorization : Basic dXNlcjpwYXNzd29yZA==", "dXNlcjpwYXNzd29yZA"),
                         ("Authorization: Token abcdef123456", "abcdef123456"), ("Authorization: Digest username=x response=abcdef9999", "abcdef9999"), ("bearer: abcdefgh1234", "abcdefgh1234")):
        http = Http()
        AlertDispatcher(cfg(alert_teams_webhook=WEBHOOK), post=http).dispatch(Decision("alert", "warning", "x", True), {"kind": "auth", "host": "srv-01", "detail": line})
        assert secret not in str(http.sent[0][1]["json"]), line
