# Verifies Zitadel-issued JWT tokens against its public keys and extracts the user id and roles.

from urllib.parse import urlsplit

import jwt  # jwt imzasını doğrulamak için
from jwt import PyJWKClient  # public keyleri önbelleğe alır

from core.config import settings
from core.exceptions import UnauthorizedError

ROLES_CLAIM = "urn:zitadel:iam:org:project:roles"  # zitadel rolleri tokenin bu isim alanında taşır

# Scopes a client must request at login. The `aud` scope puts our project ID in the token's
# audience, which verify_token checks; the `roles` scope adds the user's roles.
LOGIN_SCOPES = (
    "openid profile email "
    f"urn:zitadel:iam:org:project:id:{settings.ZITADEL_PROJECT_ID}:aud "
    "urn:zitadel:iam:org:projects:roles"
)

# In Docker the keys are fetched from http://zitadel:8080, but Zitadel answers only to its public
# host name (the issuer's host). So we always send that name in the Host header.
_jwks = PyJWKClient(
    settings.ZITADEL_JWKS_URL,
    cache_keys=True,
    headers={"Host": urlsplit(settings.ZITADEL_ISSUER).netloc},
)


def verify_token(token: str) -> dict:
    try:
        key = _jwks.get_signing_key_from_jwt(token).key
        return jwt.decode(
            token,
            key,
            algorithms=["RS256"],
            issuer=settings.ZITADEL_ISSUER,
            audience=settings.ZITADEL_PROJECT_ID,
        )

    except jwt.PyJWTError as e:
        raise UnauthorizedError(f"Invalid token: {e}") from e


# Reads the role names from the token's roles claim and returns them as a set.
def roles_from(claims: dict) -> set[str]:
    roles = set(claims.get(ROLES_CLAIM, {}).keys())
    # yeni kayıt olan herkes user ile başlar, adminlik zitadel de elle girilir.
    return roles or {"user"}
