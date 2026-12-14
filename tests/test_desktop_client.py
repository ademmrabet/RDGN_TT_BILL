from desktop_app import ApiClient, is_newer_version


class FakeResponse:
    ok = True


def test_api_client_sends_bearer_token(monkeypatch):
    client = ApiClient("https://ttbill.internal/", "per-profile-token")
    seen = {}

    def fake_request(method, url, timeout, **kwargs):
        seen.update(method=method, url=url, timeout=timeout, headers=dict(client.session.headers))
        return FakeResponse()

    monkeypatch.setattr(client.session, "request", fake_request)
    client.request("GET", "/api/v1/years")
    assert seen["url"] == "https://ttbill.internal/api/v1/years"
    assert seen["headers"]["Authorization"] == "Bearer per-profile-token"


def test_release_version_check_ignores_same_version_and_build_suffix():
    assert is_newer_version("v1.2.1", "1.2.0")
    assert not is_newer_version("v1.2.0", "1.2.0")
    assert not is_newer_version("v1.3.0", "0.0.0-local")
