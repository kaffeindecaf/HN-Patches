"""TLS 1.3 password admission over the reliable Steam packet channel."""

from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
import hmac
import logging
from pathlib import Path
import ssl
from tempfile import TemporaryDirectory

LOGGER = logging.getLogger("kaffeins.steam_password")
LOGGER.addHandler(logging.NullHandler())


def _log(level: int, severity: str, msg: str, *args) -> None:
    LOGGER.log(level, msg, *args, extra={"severity": severity, "component": "steam_password"})

PREFIX = b"KP-TLS1:"
SERVER_NAME = "kaffeins-lobby.invalid"
MAX_PASSWORD = 128


class PasswordRejected(PermissionError):
    """The host did not accept the lobby password."""


def new_server_context():
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import NameOID

    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, SERVER_NAME)])
    now = datetime.now(timezone.utc)
    cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name)
            .public_key(key.public_key()).serial_number(x509.random_serial_number())
            .not_valid_before(now - timedelta(minutes=5)).not_valid_after(now + timedelta(days=1))
            .add_extension(x509.SubjectAlternativeName([x509.DNSName(SERVER_NAME)]), critical=False)
            .sign(key, hashes.SHA256()))
    pem = cert.public_bytes(serialization.Encoding.PEM)
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.minimum_version = ssl.TLSVersion.TLSv1_3
    with TemporaryDirectory(prefix="kaffeins-tls-") as directory:
        cert_path = Path(directory) / "cert.pem"
        key_path = Path(directory) / "key.pem"
        cert_path.write_bytes(pem)
        key_path.write_bytes(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                               serialization.NoEncryption()))
        context.load_cert_chain(cert_path, key_path)
    return context, pem


def client_context(pem):
    if not pem or len(pem) > 2048:
        _log(logging.ERROR, "ERROR", "Invalid lobby certificate size=%s", len(pem) if pem else 0)
        raise ValueError("Invalid lobby certificate")
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.minimum_version = ssl.TLSVersion.TLSv1_3
    context.load_verify_locations(cadata=pem.decode("ascii"))
    return context


@dataclass
class Channel:
    incoming: ssl.MemoryBIO
    outgoing: ssl.MemoryBIO
    tls: ssl.SSLObject
    deadline: float
    ready: bool = False
    content: bytearray = field(default_factory=bytearray)


class PasswordGate:
    def __init__(self, io, context, password, host=""):
        if not 1 <= len(password) <= MAX_PASSWORD:
            raise ValueError("Invalid lobby password length")
        self.io, self.context, self.password, self.host = io, context, password, host
        self.channels = {}
        self.accepted = set()
        self.attempts = {}
        self.global_attempts = []
        self.started = False

    def authenticated(self, peer):
        return peer in self.accepted

    def drop(self, peer):
        self.accepted.discard(peer)
        self.channels.pop(peer, None)

    def _open(self, now):
        incoming, outgoing = ssl.MemoryBIO(), ssl.MemoryBIO()
        tls = self.context.wrap_bio(incoming, outgoing, server_side=not self.host,
                                    server_hostname=SERVER_NAME if self.host else None)
        return Channel(incoming, outgoing, tls, now + 18)

    def _flush(self, peer, channel):
        while channel.outgoing.pending:
            packet = PREFIX + channel.outgoing.read(12000)
            if not self.io.send(peer, packet, True):
                _log(logging.ERROR, "ERROR", "TLS password packet failed to queue peer=%s", peer)
                raise ConnectionError("Steam password packet did not queue")

    def _advance(self, peer, channel):
        finished = False
        try:
            if not channel.ready:
                channel.tls.do_handshake()
                channel.ready = True
                _log(logging.INFO, "INFO", "TLS password handshake completed peer=%s role=%s",
                     peer, "guest" if self.host else "host")
                if self.host:
                    channel.tls.write(len(self.password).to_bytes(2, "big") + self.password)
            limit = 1 if self.host else MAX_PASSWORD + 2
            channel.content.extend(channel.tls.read(limit + 1 - len(channel.content)))
            if self.host:
                if channel.content != b"\x01":
                    _log(logging.WARNING, "WARN", "Lobby password rejected by host host=%s", peer)
                    raise PasswordRejected("Password rejected")
                self.accepted.add(peer)
                self.password = b""
                _log(logging.INFO, "INFO", "Lobby password accepted by host host=%s", peer)
                finished = True
            elif len(channel.content) >= 2:
                length = int.from_bytes(channel.content[:2], "big")
                if not 1 <= length <= MAX_PASSWORD or len(channel.content) > length + 2:
                    _log(logging.ERROR, "ERROR", "Invalid credential message peer=%s length=%d", peer, length)
                    raise ValueError("Invalid credential message")
                if len(channel.content) == length + 2:
                    valid = hmac.compare_digest(self.password, channel.content[2:])
                    channel.tls.write(b"\x01" if valid else b"\x00")
                    if valid:
                        self.accepted.add(peer)
                        _log(logging.INFO, "INFO", "Authenticated guest peer=%s", peer)
                    else:
                        _log(logging.WARNING, "WARN", "Rejected guest password attempt peer=%s", peer)
                    finished = True
        except ssl.SSLWantReadError:
            pass
        finally:
            self._flush(peer, channel)
        if finished:
            self.channels.pop(peer, None)

    def process(self, peer, data, now):
        if not data.startswith(PREFIX):
            return False
        if peer in self.accepted or len(data) <= len(PREFIX):
            return True
        if self.host and peer != self.host:
            return True
        channel = self.channels.get(peer)
        if not channel:
            if self.host or len(self.channels) >= 15:
                return True
            recent = self.attempts.setdefault(peer, [])
            if len(recent) >= 4 or len(self.global_attempts) >= 40:
                _log(logging.WARNING, "WARN", "Password attempt rate-limited peer=%s peer_attempts=%d global_attempts=%d",
                     peer, len(recent), len(self.global_attempts))
                return True
            recent.append(now)
            self.global_attempts.append(now)
            channel = self.channels[peer] = self._open(now)
        try:
            channel.incoming.write(data[len(PREFIX):])
            self._advance(peer, channel)
        except (ssl.SSLError, ValueError, ConnectionError) as exc:
            _log(logging.ERROR, "ERROR", "TLS password channel error peer=%s type=%s msg=%s",
                 peer, type(exc).__name__, exc)
            self.drop(peer)
            if self.host:
                raise ConnectionError("Could not verify the Steam lobby certificate")
        return True

    def tick(self, now):
        self.global_attempts = [at for at in self.global_attempts if now - at < 60]
        self.attempts = {peer: [at for at in tries if now - at < 60] for peer, tries in self.attempts.items()
                         if any(now - at < 60 for at in tries)}
        for peer, channel in list(self.channels.items()):
            if channel.deadline <= now:
                _log(logging.WARNING, "WARN", "TLS password check timed out peer=%s", peer)
                self.drop(peer)
                if self.host:
                    raise TimeoutError("Steam lobby password check timed out")
        if self.host and not self.started:
            self.started = True
            channel = self.channels[self.host] = self._open(now)
            self._advance(self.host, channel)
