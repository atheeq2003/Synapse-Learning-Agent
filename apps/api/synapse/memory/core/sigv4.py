"""AWS Signature Version 4, query-string form: a presigned URL for one S3 request.

Pure: the caller passes the time, the keys and the host. The body is not signed
(`UNSIGNED-PAYLOAD`), so the same URL serves any body of the one size the caller sends.
"""

import hashlib
import hmac
from datetime import datetime
from urllib.parse import quote

ALGORITHM = "AWS4-HMAC-SHA256"
_SAFE = "-_.~"


def _sign(key: bytes, message: str) -> bytes:
    return hmac.new(key, message.encode(), hashlib.sha256).digest()


def presign_path(
    *,
    method: str,
    host: str,
    path: str,
    access_key: str,
    secret_key: str,
    region: str,
    expires_seconds: int,
    now: datetime,
    service: str = "s3",
) -> str:
    """The path and query (no scheme or host) of a presigned `method` request to `path`.

    `path` starts with "/" and is the object path: each segment is percent-encoded here.
    """
    amz_date = now.strftime("%Y%m%dT%H%M%SZ")
    date = amz_date[:8]
    scope = f"{date}/{region}/{service}/aws4_request"
    params = {
        "X-Amz-Algorithm": ALGORITHM,
        "X-Amz-Credential": f"{access_key}/{scope}",
        "X-Amz-Date": amz_date,
        "X-Amz-Expires": str(expires_seconds),
        "X-Amz-SignedHeaders": "host",
    }
    query = "&".join(
        f"{quote(name, safe=_SAFE)}={quote(value, safe=_SAFE)}"
        for name, value in sorted(params.items())
    )
    canonical_path = quote(path, safe="/" + _SAFE)
    canonical_request = "\n".join(
        [
            method,
            canonical_path,
            query,
            f"host:{host}\n",
            "host",
            "UNSIGNED-PAYLOAD",
        ]
    )
    string_to_sign = "\n".join(
        [ALGORITHM, amz_date, scope, hashlib.sha256(canonical_request.encode()).hexdigest()]
    )
    key = _sign(("AWS4" + secret_key).encode(), date)
    for part in (region, service, "aws4_request"):
        key = _sign(key, part)
    signature = hmac.new(key, string_to_sign.encode(), hashlib.sha256).hexdigest()
    return f"{canonical_path}?{query}&X-Amz-Signature={signature}"
