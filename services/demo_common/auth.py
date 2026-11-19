"""Entra の token の検証 (署名、issuer、audience、期限、tenant)。

Kong (認証ストラテジー openid-connect) でも検証するが、多層防御として、各サービスも、自分宛の token を改めて検証する。
これは token が正しいことの確認で、要求が Kong を通ったことの証明ではない (Kong の迂回は、ネットワークの到達制御で防ぐ)。
Kong が OBO で交換した token (X-Exchanged-Token) は、そのサービス宛ではないので、検証せず、そのまま次へ渡す。
"""
import asyncio

import jwt
from jwt import PyJWKClient


class AuthError(Exception):
    def __init__(self, status: int, code: str, message: str):
        super().__init__(message)
        self.status, self.code, self.message = status, code, message


def issuer_of(tenant_id: str) -> str:
    return f"https://login.microsoftonline.com/{tenant_id}/v2.0"


def jwks_url_of(tenant_id: str) -> str:
    return f"https://login.microsoftonline.com/{tenant_id}/discovery/v2.0/keys"


class TokenValidator:
    """利用者の委任 token (scp を持つ) の検証。audience と scope は、サービスごとに決める。"""

    def __init__(self, tenant_id: str, audience: str, required_scope: str = "", group_required: bool = False, group_id: str = ""):
        self.tenant_id, self.audience, self.required_scope = tenant_id, audience, required_scope
        # group_required のとき、claims の groups に group_id が必要 (IPO)。group_id が空なら、全員を拒否する
        self.group_required, self.group_id = group_required, group_id
        self._jwks = PyJWKClient(jwks_url_of(tenant_id), cache_keys=True, lifespan=3600)

    def _decode(self, token: str) -> dict:
        key = self._jwks.get_signing_key_from_jwt(token)
        return jwt.decode(token, key.key, algorithms=["RS256"], audience=self.audience, issuer=issuer_of(self.tenant_id),
                          options={"require": ["exp", "iat", "iss", "aud"]}, leeway=30)

    async def validate(self, token: str) -> dict:
        """署名、issuer、audience、期限、tenant、scope、利用者 (oid) を確認する。group_required のときは groups も確認する。"""
        try:
            claims = await asyncio.to_thread(self._decode, token)
        except jwt.ExpiredSignatureError:
            raise AuthError(401, "token_expired", "token の期限が切れている") from None
        except jwt.PyJWTError as e:
            raise AuthError(401, "invalid_token", f"token を検証できない: {type(e).__name__}") from None
        if claims.get("tid") != self.tenant_id:
            raise AuthError(401, "invalid_tenant", "tenant が一致しない")
        if self.required_scope and self.required_scope not in str(claims.get("scp", "")).split():
            raise AuthError(403, "insufficient_scope", f"scope {self.required_scope} がない")
        if not claims.get("oid"):
            raise AuthError(401, "no_user", "利用者 (oid) を特定できない")
        if self.group_required and (not self.group_id or self.group_id not in (claims.get("groups") or [])):
            raise AuthError(403, "IPO_ACCESS_DENIED", "IPO の閲覧権限がない")
        return claims


class ServiceTokenValidator:
    """Webhook の送信元 (ドメイン Agent) の token の検証。利用者の token ではなく、アプリの token (client credentials)。
    audience は通知専用 API、アプリロール (roles) に notify.send が必要。"""

    def __init__(self, tenant_id: str, audience: str, role: str = "notify.send"):
        self.tenant_id, self.audience, self.role = tenant_id, audience, role
        self._jwks = PyJWKClient(jwks_url_of(tenant_id), cache_keys=True, lifespan=3600)

    def _decode(self, token: str) -> dict:
        key = self._jwks.get_signing_key_from_jwt(token)
        return jwt.decode(token, key.key, algorithms=["RS256"], audience=self.audience, issuer=issuer_of(self.tenant_id),
                          options={"require": ["exp", "iat", "iss", "aud"]}, leeway=30)

    async def validate(self, token: str) -> dict:
        if not self.audience:
            raise AuthError(503, "not_configured", "通知の受信が設定されていない")
        try:
            claims = await asyncio.to_thread(self._decode, token)
        except jwt.ExpiredSignatureError:
            raise AuthError(401, "token_expired", "token の期限が切れている") from None
        except jwt.PyJWTError as e:
            raise AuthError(401, "invalid_token", f"token を検証できない: {type(e).__name__}") from None
        if claims.get("tid") != self.tenant_id:
            raise AuthError(401, "invalid_tenant", "tenant が一致しない")
        if self.role not in (claims.get("roles") or []):
            raise AuthError(403, "insufficient_role", f"アプリロール {self.role} がない")
        if claims.get("scp"):   # 利用者の委任 token は受け付けない (サービスのアプリ token だけ)
            raise AuthError(403, "delegated_token_not_allowed", "利用者の委任 token は、通知の送信に使えない")
        return claims
