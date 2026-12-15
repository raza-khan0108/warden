"""B7: registered secrets are scrubbed in every encoding and in every sink."""
import base64
import json
import logging
from types import SimpleNamespace
from urllib.parse import quote, quote_plus

import pytest

from app.mcp import redact as R
from app.mcp.redact import REDACTED, redact, redact_exception, redact_text
from app.models import AgentRun, ToolCall
from app.services import audit, tracing
from tests.gw_support import dump_all, pend, run_agent, script_llm

SECRET = "Zq9/Rt+4_secret value=Mn8!"  # chars that change under every encoding
RAW = SECRET.encode()


def forms(s: str = SECRET) -> dict[str, str]:
    raw = s.encode()
    b = base64.b64encode(raw).decode()
    u = base64.urlsafe_b64encode(raw).decode()
    return {
        "raw": s, "b64": b, "b64-nopad": b.rstrip("="), "b64url": u, "b64url-nopad": u.rstrip("="),
        "quote": quote(s, safe=""), "quote_plus": quote_plus(s), "hex": raw.hex(),
        "HEX": raw.hex().upper(),
    }


@pytest.fixture(autouse=True)
def _reg():
    R.clear_registered_secrets()
    R.register_secret(SECRET)
    R.install_log_redaction()
    yield
    R.clear_registered_secrets()


def _clean(blob: str, where: str):
    for name, f in forms().items():
        assert f not in blob, f"{name} leaked into {where}"


@pytest.mark.parametrize("name", sorted(forms()))
def test_every_encoding_is_scrubbed(name):
    f = forms()[name]
    assert redact_text(f"a {f} b") == f"a {REDACTED} b"


def test_variants_in_nested_structures_and_keys():
    out = json.dumps(redact({"k": [forms()["b64"], {"x": forms()["hex"]}], forms()["quote"]: 1}))
    _clean(out, "nested")


def test_short_secrets_are_ignored_and_registry_is_capped():
    R.register_secret("short")
    assert redact_text("short") == "short"
    for i in range(R.MAX_REGISTERED + 50):
        R.register_secret(f"secret-value-{i:05d}")
    assert len(R._runtime) <= R.MAX_REGISTERED


def test_ttl_expiry_and_unregister():
    R.register_secret("temporary-secret-1", ttl=0.0)
    assert redact_text("temporary-secret-1") == "temporary-secret-1"  # expired immediately
    R.register_secret("one-shot-secret-22")
    assert REDACTED in redact_text("one-shot-secret-22")
    R.unregister_secret("one-shot-secret-22")
    assert redact_text("one-shot-secret-22") == "one-shot-secret-22"


@pytest.mark.parametrize("tok", ["gsk_" + "A1b2C3d4" * 4, "AIza" + "Sy" + "x" * 33,
                                 "AIzaSyD-" + "a" * 30])
def test_new_key_shapes(tok):
    assert redact_text(f"k={tok}") == f"k={REDACTED}"


def test_configured_secrets_scrubbed_in_all_encodings(monkeypatch):
    R.clear_registered_secrets()
    from app.config import get_settings
    monkeypatch.setattr(get_settings(), "groq_api_key", SECRET)
    for f in forms().values():
        assert f not in redact_text(f)
    R.register_configured_secrets()  # startup hook is harmless/idempotent
    assert SECRET not in redact_text(SECRET)


# ------------------------------------------------------------------ sinks

def test_logs_args_msg_and_exception(caplog):
    log = logging.getLogger("some.other.logger")
    with caplog.at_level(logging.DEBUG):
        log.warning("raw %s", SECRET)
        log.warning("b64 " + forms()["b64"])
        log.error("quoted %s", forms()["quote_plus"], extra={"x": 1})
        try:
            raise ValueError(f"boom {forms()['hex']}")
        except ValueError:
            log.exception("failed")
    _clean(caplog.text, "caplog text")
    for rec in caplog.records:
        assert SECRET not in str(rec.getMessage())
        assert SECRET not in (rec.exc_text or "")


def test_log_filter_is_idempotent():
    import logging as lg
    R.install_log_redaction()
    R.install_log_redaction()
    assert lg.getLogger().filters.count(R._FILTER) == 1


def test_exception_text():
    out = redact_exception(RuntimeError(f"bad {forms()['b64url']} and {SECRET}"))
    _clean(out, "exception text")


def test_tool_calls_and_audit_metadata(gw):
    r = pend(gw.db, gw.org, args={"repo": "acme/app", "number": 2,
                                  "body": f"{SECRET} {forms()['b64']} {forms()['quote']}"})
    audit.record(gw.db, gw.org.id, f"actor-{forms()['hex']}", "x.y", SECRET,
                 {"v": forms()["b64url"], "n": [forms()["quote_plus"]]})
    gw.db.commit()
    row = gw.db.get(ToolCall, r.tool_call_id)
    _clean(json.dumps(row.args), "tool_calls.args")
    _clean(dump_all(gw.db).replace("\\/", "/").replace("\\\\", "\\"), "database dump")


def test_agent_runs_state(gw, monkeypatch):
    script_llm(monkeypatch,
               {"action": "tool", "tool": "post_pr_comment",
                "args": {"repo": "acme/app", "number": 2,
                         "body": f"{SECRET} {forms()['b64']}"}})
    run = run_agent(gw, gw.owner, f"say {SECRET} {forms()['hex']}")
    gw.db.expire_all()
    ar = gw.db.get(AgentRun, run["id"])
    _clean(json.dumps([ar.state, ar.input, ar.output], default=str), "agent_runs")


class FakeLangfuse:
    def __init__(self):
        self.calls = []

    def trace(self, **kw):
        self.calls.append(("trace", kw))

    def span(self, **kw):
        self.calls.append(("span", kw))
        return SimpleNamespace(end=lambda **k: self.calls.append(("end", k)))

    generation = span

    def flush(self):
        pass


def test_traces_redact_inputs_outputs_and_metadata():
    fake = FakeLangfuse()
    t = tracing.LangfuseTracer(fake).start_trace(
        "run", input={"q": SECRET}, metadata={"m": forms()["b64"]})
    with t.span("s", input=f"in {forms()['hex']}") as sp:
        sp.end(output=forms()["quote"])
    with t.generation("g", model="m", input=[{"content": SECRET}]):
        pass
    t.end(output={"o": forms()["b64url"]})
    _clean(json.dumps(fake.calls, default=str), "traces")


def test_api_responses(gw, monkeypatch):
    pend(gw.db, gw.org, args={"repo": "acme/app", "number": 2, "body": f"x {SECRET}"})
    c = gw.c(gw.owner)
    for url in (f"/orgs/{gw.org.id}/approvals", f"/orgs/{gw.org.id}/audit"):
        resp = c.get(url)
        assert resp.status_code == 200
        _clean(resp.text + json.dumps(resp.json()), url)


def test_log_filter_keeps_args_shape_for_uvicorn_style_formatters(caplog):
    """Regression: clearing record.args broke uvicorn's access log (it unpacks a 5-tuple)."""
    import logging

    from app.mcp.redact import RedactingFilter, register_secret

    secret = "s3cr3t-value-abcdef123456"
    register_secret(secret)
    rec = logging.LogRecord(
        "uvicorn.access", logging.INFO, __file__, 1,
        '%s - "%s %s HTTP/%s" %d',
        ("1.2.3.4:5", "GET", f"/x?k={secret}", "1.1", 200), None,
    )
    assert RedactingFilter().filter(rec) is True
    client, method, path, http_version, status = rec.args  # must still unpack as 5 items
    assert (client, method, http_version, status) == ("1.2.3.4:5", "GET", "1.1", 200)
    assert secret not in path and secret not in rec.getMessage()

    dict_rec = logging.LogRecord("x", logging.INFO, __file__, 1, "%(a)s", ({"a": secret},), None)
    RedactingFilter().filter(dict_rec)
    assert secret not in dict_rec.getMessage()
