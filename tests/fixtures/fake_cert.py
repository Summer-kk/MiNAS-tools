"""生成「形状对、内容假」的证书三元组，用于离线测试证书定位与 CN 解析。

真实证书是 X.509；这里只需要 DER 里出现 `nas.<uid>.<did>.<role>` 这段字节，
解析逻辑用的是字符串搜索而不是证书解析器，因此假数据足以覆盖该路径。
"""
import base64
from pathlib import Path

UID = "1234567"
DID = "a1b2c3d4e5f60718"
ROLE = "2"


def make(directory, uid=UID, did=DID, role=ROLE, with_key=True, with_ca=True):
    """在 directory 下写一套 `<uid>_<did>_cert.pem` + 私钥 + ca_chain.pem。"""
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    payload = b"\x30\x82\x01\x00" + ("nas.%s.%s.%s" % (uid, did, role)).encode() + b"\x00\x01"
    body = base64.encodebytes(payload).decode("ascii")
    cert = directory / ("%s_%s_cert.pem" % (uid, did))
    cert.write_text("-----BEGIN CERTIFICATE-----\n%s-----END CERTIFICATE-----\n" % body,
                    encoding="ascii")
    key = directory / ("%s_%s_private_key.pem" % (uid, did))
    if with_key:
        key.write_text("-----BEGIN PRIVATE KEY-----\nAAAA\n-----END PRIVATE KEY-----\n",
                       encoding="ascii")
    ca = directory / "ca_chain.pem"
    if with_ca:
        ca.write_text("-----BEGIN CERTIFICATE-----\nAAAA\n-----END CERTIFICATE-----\n",
                      encoding="ascii")
    return cert, key, ca
