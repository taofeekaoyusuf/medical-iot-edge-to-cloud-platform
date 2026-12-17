"""Validate access tokens against fixed issuer keys; token headers cannot choose URLs."""

import threading
import time
from dataclasses import dataclass

import httpx
import jwt

ISSUER = "http://127.0.0.1:18080/realms/medical-iot"
AUDIENCE = "medical-iot-api"
ROLES = {"viewer": 1, "operator": 2, "administrator": 3}


class ApiError(Exception):
    def __init__(self, code, status):
        self.code, self.status = code, status
        super().__init__(code)


@dataclass(frozen=True)
class Principal:
    actor: str
    rank: int


class Verifier:
    def __init__(self, fetch=None):
        self.fetch = fetch or self.download
        self.keys = {}
        self.loaded = -1000.0
        self.attempted = -1000.0
        self.lock = threading.Lock()

    def download(self):
        with httpx.Client(timeout=12, trust_env=False, follow_redirects=False) as client:
            with client.stream("GET", ISSUER + "/protocol/openid-connect/certs") as response:
                response.raise_for_status()
                raw = bytearray()
                for chunk in response.iter_bytes():
                    raw.extend(chunk)
                    if len(raw) > 65536:
                        raise ValueError("Key response too large")
                import json

                return json.loads(raw)

    def warm(self):
        """Readiness and request authentication share validated keys and expiry."""
        self._lookup(None)

    def key(self, kid):
        if not isinstance(kid, str):
            raise ApiError("INVALID_TOKEN", 401)
        return self._lookup(kid)

    def _lookup(self, kid):
        with self.lock:
            now = time.monotonic()
            if now - self.loaded >= 300 or (kid is not None and kid not in self.keys):
                if now - self.attempted < 5:
                    if now - self.loaded >= 300:
                        raise ApiError("IDENTITY_UNAVAILABLE", 503)
                else:
                    self.attempted = now
                    try:
                        keys = {}
                        for raw in self.fetch()["keys"][:32]:
                            if (
                                raw.get("kty") == "RSA"
                                and raw.get("alg") == "RS256"
                                and raw.get("use") == "sig"
                            ):
                                key = jwt.PyJWK.from_dict(raw).key
                                if (
                                    key.key_size >= 2048
                                    and isinstance(raw.get("kid"), str)
                                    and raw["kid"]
                                ):
                                    keys[raw["kid"]] = key
                        if not keys:
                            raise ValueError("No signing keys")
                        self.keys, self.loaded = keys, now
                    except (
                        httpx.HTTPError,
                        ValueError,
                        KeyError,
                        TypeError,
                        AttributeError,
                        jwt.PyJWTError,
                    ) as exc:
                        raise ApiError("IDENTITY_UNAVAILABLE", 503) from exc
            if kid is None:
                return
            if kid not in self.keys:
                raise ApiError("INVALID_TOKEN", 401)
            return self.keys[kid]

    def verify(self, authorization):
        try:
            if not authorization.startswith("Bearer ") or len(authorization) > 8192:
                raise ValueError("Invalid bearer")
            token = authorization[7:]
            header = jwt.get_unverified_header(token)
            if header.get("alg") != "RS256" or not isinstance(header.get("kid"), str):
                raise ValueError("Invalid header")
            claims = jwt.decode(
                token,
                self.key(header["kid"]),
                algorithms=["RS256"],
                issuer=ISSUER,
                audience=AUDIENCE,
                options={"require": ["exp", "iat", "iss", "aud", "sub"]},
            )
            if (
                claims.get("typ") != "Bearer"
                or not 1 <= len(claims["sub"]) <= 80
                or not claims["sub"].isascii()
                or not claims["sub"].isprintable()
                or type(claims["exp"]) is not int
                or type(claims["iat"]) is not int
                or not 0 < claims["exp"] - claims["iat"] <= 600
            ):
                raise ValueError("Invalid claims")
            roles = claims.get("realm_access", {}).get("roles", [])
            if not isinstance(roles, list) or any(not isinstance(r, str) for r in roles):
                raise ValueError("Invalid roles")
            return Principal(
                "oidc:" + claims["sub"], max((ROLES.get(r, 0) for r in roles), default=0)
            )
        except (jwt.PyJWTError, ValueError, TypeError, KeyError, AttributeError) as exc:
            raise ApiError("INVALID_TOKEN", 401) from exc
