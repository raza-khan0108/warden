"""Live check of each configured LLM provider. Run inside the backend container:

    docker compose exec -T backend python scripts/verify_providers.py [--only groq,gemini]

For every provider with a key set (anthropic, groq, gemini; ollama if reachable) it lists the
provider's models, checks that the configured default model id exists, makes ONE tiny completion,
and prints status, latency, model id and the rate-limit headers the provider returned.

It never prints API keys, request bodies or any header except rate-limit/retry ones. It makes at
most one small completion per provider (a few tokens), so it is safe for free tiers.
"""
from __future__ import annotations

import argparse
import re
import sys
import time
from pathlib import Path

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.config import get_settings  # noqa: E402
from app.services.llm_router import GEMINI_BASE_URL, GROQ_BASE_URL  # noqa: E402

RATE_HEADER = re.compile(r"(ratelimit|retry-after)", re.I)
PROMPT = "Reply with exactly the single word: pong"
TIMEOUT = httpx.Timeout(30.0, connect=10.0)


def _rate_headers(resp: httpx.Response) -> dict[str, str]:
    return {k.lower(): v for k, v in resp.headers.items() if RATE_HEADER.search(k)}


def _model_ids(payload: object) -> list[str]:
    """Normalise the three list-models shapes to plain ids (Gemini prefixes ids with 'models/')."""
    ids: list[str] = []
    if isinstance(payload, dict):
        items = payload.get("data") or payload.get("models") or []
        for m in items:
            if isinstance(m, dict):
                mid = m.get("id") or m.get("name") or m.get("model")
                if mid:
                    ids.append(str(mid).removeprefix("models/"))
    return ids


def _report(name: str, out: dict) -> None:
    print(f"\n== {name}")
    for k, v in out.items():
        if isinstance(v, dict):
            print(f"  {k}:")
            for hk, hv in sorted(v.items()):
                print(f"    {hk}: {hv}")
        else:
            print(f"  {k}: {v}")


def _openai_compat(name: str, base: str, key: str, model: str, extra: dict | None = None) -> dict:
    out: dict = {"configured_model": model}
    hdr = {"Authorization": f"Bearer {key}"} if key else {}
    with httpx.Client(timeout=TIMEOUT) as c:
        try:
            r = c.get(f"{base.rstrip('/')}/models", headers=hdr)
            out["list_models_status"] = r.status_code
            ids = _model_ids(r.json()) if r.status_code == 200 else []
            out["models_listed"] = len(ids)
            out["default_model_exists"] = model in ids if ids else "unknown (list failed)"
            if ids and model not in ids:
                near = [i for i in ids if model.split("/")[-1].split("-")[0] in i][:8]
                out["similar_ids"] = ", ".join(near) or "none"
        except (httpx.HTTPError, ValueError) as e:
            out["list_models_error"] = type(e).__name__
        body = {
            "model": model, "max_tokens": 16,
            "messages": [{"role": "user", "content": PROMPT}], **(extra or {}),
        }
        t0 = time.monotonic()
        try:
            r = c.post(f"{base.rstrip('/')}/chat/completions", json=body, headers=hdr)
            out["completion_status"] = r.status_code
            out["latency_ms"] = round((time.monotonic() - t0) * 1000)
            out["rate_limit_headers"] = _rate_headers(r)
            if r.status_code == 200:
                data = r.json()
                out["model_returned"] = data.get("model")
                out["usage"] = data.get("usage")
                msg = ((data.get("choices") or [{}])[0].get("message") or {}).get("content")
                out["reply"] = (msg or "")[:40]
            else:
                out["error_type"] = (r.json().get("error") or {}).get("type") if (
                    r.headers.get("content-type", "").startswith("application/json")
                ) else None
        except (httpx.HTTPError, ValueError) as e:
            out["completion_error"] = type(e).__name__
    return out


def check_anthropic(s) -> dict:
    out: dict = {"configured_model": s.anthropic_model}
    hdr = {"x-api-key": s.anthropic_api_key, "anthropic-version": "2023-06-01"}
    with httpx.Client(timeout=TIMEOUT) as c:
        try:
            r = c.get("https://api.anthropic.com/v1/models", headers=hdr, params={"limit": 100})
            out["list_models_status"] = r.status_code
            ids = _model_ids(r.json()) if r.status_code == 200 else []
            out["models_listed"] = len(ids)
            out["default_model_exists"] = s.anthropic_model in ids if ids else "unknown"
            if ids and s.anthropic_model not in ids:
                out["available_ids"] = ", ".join(ids[:12])
        except (httpx.HTTPError, ValueError) as e:
            out["list_models_error"] = type(e).__name__
        t0 = time.monotonic()
        try:
            r = c.post(
                "https://api.anthropic.com/v1/messages", headers=hdr,
                json={"model": s.anthropic_model, "max_tokens": 16,
                      "messages": [{"role": "user", "content": PROMPT}]},
            )
            out["completion_status"] = r.status_code
            out["latency_ms"] = round((time.monotonic() - t0) * 1000)
            out["rate_limit_headers"] = _rate_headers(r)
            if r.status_code == 200:
                data = r.json()
                out["model_returned"] = data.get("model")
                out["usage"] = data.get("usage")
        except (httpx.HTTPError, ValueError) as e:
            out["completion_error"] = type(e).__name__
    return out


def check_ollama(s) -> dict | None:
    base = s.ollama_base_url.rstrip("/")
    try:
        with httpx.Client(timeout=httpx.Timeout(5.0)) as c:
            r = c.get(f"{base}/api/tags")
    except httpx.HTTPError:
        return None
    models = (r.json().get("models") or []) if r.status_code == 200 else []
    ids = [m.get("name", "") for m in models]
    out: dict = {"configured_model": s.ollama_model, "models_listed": len(ids),
                 "default_model_exists": s.ollama_model in ids}
    if s.ollama_model in ids:
        out |= _openai_compat("ollama", f"{base}/v1", "", s.ollama_model)
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--only", default="", help="comma list: anthropic,groq,gemini,ollama")
    only = {x.strip() for x in ap.parse_args().only.split(",") if x.strip()}
    s = get_settings()
    ran = 0

    def want(n: str) -> bool:
        return not only or n in only

    if want("anthropic") and s.anthropic_api_key:
        _report("anthropic", check_anthropic(s))
        ran += 1
    if want("groq") and s.groq_api_key:
        extra = {"reasoning_effort": s.groq_reasoning_effort} if s.groq_reasoning_effort else None
        _report("groq", _openai_compat("groq", GROQ_BASE_URL, s.groq_api_key, s.groq_model, extra))
        ran += 1
    if want("gemini") and s.gemini_api_key:
        effort = s.gemini_reasoning_effort
        extra = {"reasoning_effort": effort} if effort else None
        _report(
            "gemini",
            _openai_compat("gemini", GEMINI_BASE_URL, s.gemini_api_key, s.gemini_model, extra),
        )
        ran += 1
    if want("ollama"):
        res = check_ollama(s)
        if res is None:
            print(f"\n== ollama\n  not reachable at {s.ollama_base_url} (skipped)")
        else:
            _report("ollama", res)
            ran += 1
    if not ran:
        print("No provider with a key was selected/configured; nothing to check.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
