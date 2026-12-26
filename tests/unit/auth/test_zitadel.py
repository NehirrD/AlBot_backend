import json
import time
from io import BytesIO

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from jwt.algorithms import RSAAlgorithm

from core.config import settings
from core.exceptions import UnauthorizedError
from features.auth.zitadel import ROLES_CLAIM, roles_from, verify_token

KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)


@pytest.fixture
def jwks_requests(monkeypatch):
    """Serves our public key as Zitadel's key set and records the requests for it."""
    requests = []
    public_key = json.loads(RSAAlgorithm.to_jwk(KEY.public_key())) | {"kid": "k1", "use": "sig"}

    def fake_open(opener, request, *args, **kwargs):
        requests.append(request)
        return BytesIO(json.dumps({"keys": [public_key]}).encode())

    monkeypatch.setattr("urllib.request.OpenerDirector.open", fake_open)
    return requests


def make_token(**overrides) -> str:
    claims = {
        "sub": "user-1",
        "iss": settings.ZITADEL_ISSUER,
        "aud": [settings.ZITADEL_PROJECT_ID],
        "exp": time.time() + 60,
        **overrides,
    }
    return jwt.encode(claims, KEY, algorithm="RS256", headers={"kid": "k1"})


def test_valid_token_is_accepted_and_keys_are_requested_with_the_issuer_host(jwks_requests):
    assert verify_token(make_token())["sub"] == "user-1"

    assert jwks_requests[0].full_url == settings.ZITADEL_JWKS_URL
    assert jwks_requests[0].get_header("Host") == "zitadel.test"


@pytest.mark.parametrize(
    ("overrides", "reason"),
    [
        ({"iss": "http://zitadel:8080"}, "issuer"),
        ({"aud": ["another-project"]}, "Audience"),
        ({"exp": time.time() - 60}, "expired"),
    ],
)
def test_wrong_issuer_audience_or_expired_token_is_refused(jwks_requests, overrides, reason):
    with pytest.raises(UnauthorizedError, match=reason):
        verify_token(make_token(**overrides))


def test_garbage_token_is_refused():
    with pytest.raises(UnauthorizedError):
        verify_token("garbage")


def test_roles_come_from_the_token_and_default_to_user():
    assert roles_from({ROLES_CLAIM: {"admin": {"org-1": "zitadel.localhost"}}}) == {"admin"}
    assert roles_from({}) == {"user"}
