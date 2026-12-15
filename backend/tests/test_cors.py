"""The browser calls the API cross-origin with cookies; curl/TestClient don't enforce CORS."""


def test_preflight_allows_frontend_origin_with_credentials(client, settings):
    r = client.options(
        "/orgs",
        headers={
            "Origin": settings.frontend_url,
            "Access-Control-Request-Method": "GET",
        },
    )
    assert r.status_code == 200
    assert r.headers["access-control-allow-origin"] == settings.frontend_url
    assert r.headers["access-control-allow-credentials"] == "true"


def test_actual_response_carries_cors_headers(client, settings):
    r = client.get("/orgs", headers={"Origin": settings.frontend_url})
    assert r.status_code == 401  # unauthenticated, but still readable by the page
    assert r.headers["access-control-allow-origin"] == settings.frontend_url
    assert r.headers["access-control-allow-credentials"] == "true"


def test_other_origins_are_not_allowed(client):
    r = client.get("/orgs", headers={"Origin": "http://evil.example"})
    assert "access-control-allow-origin" not in r.headers
