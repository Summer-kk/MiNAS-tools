"""c02_02_http — 极简 HTTP/1.1 客户端（单请求、Connection: close）。

刻意不用 urllib：需要完全控制 SNI、证书校验与 chunked 解析，
并且要在「服务器发完就关连接」的语义下稳定读完响应。
"""
import socket

CHUNK_LIMIT = 8 * 1024 * 1024   # 单次响应上限，防止异常服务端把内存吃满


def split_response(raw):
    """原始响应 → (状态码, 头块 bytes, 正文 bytes)，正文已解除 chunked。"""
    sep = raw.find(b"\r\n\r\n")
    if sep < 0:
        raise OSError("HTTP 响应不完整（没有找到头部结束标记）")
    head, body = raw[:sep], raw[sep + 4:]
    try:
        code = int(head.split(b"\r\n", 1)[0].split(b" ", 2)[1])
    except (IndexError, ValueError):
        raise OSError("HTTP 状态行无法解析: %r" % head[:60])
    if b"chunked" in head.lower():
        body = dechunk(body)
    return code, head, body


def dechunk(body):
    """按字节解析 chunked：长度行是十六进制字节数，必须在字节层切。"""
    out = bytearray()
    pos = 0
    while True:
        end = body.find(b"\r\n", pos)
        if end < 0:
            break
        try:
            size = int(body[pos:end].split(b";", 1)[0].strip(), 16)
        except ValueError:
            break
        if size == 0:
            break
        start = end + 2
        chunk = body[start:start + size]
        if len(chunk) != size:
            # 截断的正文不能当完整正文用：指纹会算在错的字节上
            raise OSError("chunked 正文被截断（声明 %d 字节，实际 %d）" % (size, len(chunk)))
        out += chunk
        pos = start + size + 2
        if len(out) > CHUNK_LIMIT:
            raise OSError("响应超过 %d 字节上限" % CHUNK_LIMIT)
    return bytes(out)


def read_all(stream, timeout):
    """读到对端关闭或超时：超时重试 1 次（网络慢但仍在发），之后放弃。"""
    stream.settimeout(timeout)
    parts = []
    idle = 0
    total = 0
    while True:
        try:
            data = stream.recv(65536)
        except socket.timeout:
            idle += 1
            if idle >= 1:      # 连续两次超时即放弃：一次请求最多耗两倍 timeout
                break
            continue
        except OSError:
            break
        if not data:
            break
        idle = 0
        total += len(data)
        if total > CHUNK_LIMIT:
            raise OSError("响应超过 %d 字节上限" % CHUNK_LIMIT)
        parts.append(data)
    return b"".join(parts)


def request(context, host, port, method, path, headers=None, body=None, timeout=15,
            server_name=None):
    """发一个请求，返回 (状态码, 正文)。连接层异常以 OSError 抛出。

    host 是「连到哪」，server_name 是「证书上应该出现的名字」（SNI + 主机名校验）。
    设备证书的 CN 与 IP 不同，所以两者必须分开传。
    """
    raw = socket.create_connection((host, port), timeout=timeout)
    try:
        stream = context.wrap_socket(raw, server_hostname=server_name or host)
    except Exception:
        try:
            raw.close()
        except OSError:
            pass
        raise
    try:
        fields = {"Host": "n", "Connection": "close"}
        fields.update(headers or {})
        if body is not None and "Content-Length" not in fields:
            fields["Content-Length"] = str(len(body))
        head = "%s %s HTTP/1.1\r\n" % (method, path)
        head += "".join("%s: %s\r\n" % item for item in fields.items()) + "\r\n"
        stream.sendall(head.encode())
        if body is not None:
            stream.sendall(body)
        code, _head, payload = split_response(read_all(stream, timeout))
        return code, payload
    finally:
        try:
            stream.close()
        except OSError:
            pass
