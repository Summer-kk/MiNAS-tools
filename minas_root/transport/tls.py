"""c02_01_tls — TLS 上下文工厂。

设备证书由小米自己的 CA 签发，链上 CA 的 basicConstraints 没有标 critical。
Python 3.13 起 create_default_context() 默认带上 VERIFY_X509_STRICT，OpenSSL 会因此
把整条链判为不合规（报 "Basic Constraints of CA cert not marked critical"）。
这里只放弃「扩展必须标 critical」这一层一致性要求：信任锚、逐级签名、有效期、
主机名校验（check_hostname）全部保持开启。
"""
import ssl


def make_context(ca_path, cert_path, key_path):
    """构造一个已完成客户端证书装载的 SSLContext（校验链 + 校验主机名）。"""
    context = ssl.create_default_context(cafile=str(ca_path))
    strict = getattr(ssl, "VERIFY_X509_STRICT", 0)
    if strict and hasattr(ssl, "VERIFY_X509_TRUSTED_FIRST"):
        context.verify_flags = ssl.VERIFY_X509_TRUSTED_FIRST
    context.check_hostname = True
    context.verify_mode = ssl.CERT_REQUIRED
    context.load_cert_chain(str(cert_path), str(key_path))
    return context


def describe():
    """一行诊断信息：解释器版本、OpenSSL 版本、当前默认 flags。"""
    flags = ssl.create_default_context().verify_flags
    strict = bool(getattr(ssl, "VERIFY_X509_STRICT", 0) and flags & ssl.VERIFY_X509_STRICT)
    return "python=%s openssl=%s default_flags=%d strict=%s" % (
        getattr(__import__("sys"), "version").split()[0],
        ssl.OPENSSL_VERSION.split()[1] if len(ssl.OPENSSL_VERSION.split()) > 1 else "?",
        int(flags), "on" if strict else "off")
