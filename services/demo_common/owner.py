"""Task の所有者。検証済みの claims (tid + oid) を、SDK の認証済み User に結び付ける。

SDK の既定 (DefaultServerCallContextBuilder) は、Starlette の scope に user がないと UnauthenticatedUser (user_name は空文字) を設定する。
TaskStore と PushNotificationConfigStore の所有者の既定の解決は context.user.user_name なので、そのままだと、全利用者の所有者キーが空文字になり、
別の利用者が Task を取得できる。ここで、tid:oid を user_name にし、owner_resolver にも同じ値を使う。
"""
from a2a.auth.user import User
from a2a.server.context import ServerCallContext


class VerifiedUser(User):
    def __init__(self, tenant_id: str, oid: str):
        self._name = f"{tenant_id}:{oid}"

    @property
    def is_authenticated(self) -> bool:
        return True

    @property
    def user_name(self) -> str:
        return self._name


def resolve_owner(context: ServerCallContext) -> str:
    """認証済みでなければ例外にする。空文字の所有者に、Task を保存・取得させない。"""
    user = context.user
    if not user.is_authenticated or not user.user_name:
        raise PermissionError("認証済みの利用者がいない")
    return user.user_name
