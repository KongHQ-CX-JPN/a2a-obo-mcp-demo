"""トークン交換の可視化用に、トークンの claim を取り出す。トークン本体 (署名を含む文字列) は返さない。
fingerprint (sha256 の先頭 8 文字) で、同じトークンかどうかを比べられる。署名の検証は、受け取る側が別に行う。"""
import base64
import hashlib
import json


def token_summary(token: str) -> dict:
    fingerprint = hashlib.sha256(token.encode()).hexdigest()[:8]
    try:
        claims = json.loads(base64.urlsafe_b64decode((p := token.split(".")[1]) + "=" * (-len(p) % 4)))
    except (IndexError, ValueError):  # JWT ではない (opaque token など)。fingerprint だけ返す
        return {"fingerprint": fingerprint, "opaque": True}
    return {"fingerprint": fingerprint, "claims": claims}
