"""
Serviço KDE Connect (protocolo v7 sobre rede local): recebe bateria exata (1% + carregando) de celulares Android/iOS
na mesma rede (Wi-Fi ou cabo no mesmo roteador), 100% local e sem conta/nuvem.

- Só abre portas de rede (UDP 1716 + TCP 1716..1764) quando o usuário liga explicitamente a opção no Hub.
- Usa `QUdpSocket`, `QTcpServer` e `QSslSocket` do Qt (o mesmo modelo assíncrono do KDE Connect oficial):
  - Quem inicia a conexão TCP envia `kdeconnect.identity` em texto claro e chama `startServerEncryption()`.
  - Quem aceita a conexão TCP lê `kdeconnect.identity` em texto claro e chama `startClientEncryption()`.
  - Pareamento TOFU: salva o SHA-256 do certificado do celular pareado; nas próximas conexões valida o certificado
    antes de aceitar qualquer pacote `kdeconnect.battery`.
- Expõe `read_devices()` thread-safe (cópia de snapshot sob lock) para o `BatteryService`.
"""

from __future__ import annotations

import json
import logging
import socket
import struct
import sys
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Optional

from PySide6.QtCore import QObject, QTimer, Signal
from PySide6.QtNetwork import (
    QAbstractSocket,
    QHostAddress,
    QSsl,
    QSslCertificate,
    QSslConfiguration,
    QSslError,
    QSslKey,
    QSslSocket,
    QTcpServer,
    QUdpSocket,
)

from app.core.config_manager import config_manager
from app.core.paths import get_app_data_dir
from app.services.battery import kdeconnect_cert
from app.services.battery.models import KIND_PHONE, BatteryDevice

log = logging.getLogger(__name__)

SOURCE = "kdeconnect"
PROTOCOL_VERSION = 7
UDP_PORT = 1716
TCP_PORT_MIN = 1716
TCP_PORT_MAX = 1764
BROADCAST_INTERVAL_MS = 10_000

CAP_BATTERY = "kdeconnect.battery"
CAP_BATTERY_REQUEST = "kdeconnect.battery.request"
TYPE_IDENTITY = "kdeconnect.identity"
TYPE_PAIR = "kdeconnect.pair"

_IGNORED_SSL_ERRORS = frozenset({
    QSslError.SslError.SelfSignedCertificate,
    QSslError.SslError.SelfSignedCertificateInChain,
    QSslError.SslError.CertificateUntrusted,
    QSslError.SslError.HostNameMismatch,
})


# --- Pacotes puros (testáveis sem socket) ---

def _now_ms() -> int:
    return int(time.time() * 1000)


def build_identity_packet(device_id: str, device_name: str, tcp_port: int) -> bytes:
    pkt = {
        "id": _now_ms(),
        "type": TYPE_IDENTITY,
        "body": {
            "deviceId": str(device_id),
            "deviceName": str(device_name),
            "protocolVersion": PROTOCOL_VERSION,
            "deviceType": "desktop",
            "tcpPort": int(tcp_port),
            "incomingCapabilities": [CAP_BATTERY],
            "outgoingCapabilities": [CAP_BATTERY_REQUEST],
        },
    }
    return (json.dumps(pkt, separators=(",", ":"), ensure_ascii=False) + "\n").encode("utf-8")


def build_pair_packet(pair: bool) -> bytes:
    pkt = {"id": _now_ms(), "type": TYPE_PAIR, "body": {"pair": bool(pair)}}
    return (json.dumps(pkt, separators=(",", ":")) + "\n").encode("utf-8")


def build_battery_request_packet() -> bytes:
    pkt = {"id": _now_ms(), "type": CAP_BATTERY_REQUEST, "body": {"request": True}}
    return (json.dumps(pkt, separators=(",", ":")) + "\n").encode("utf-8")


def parse_packet(raw: bytes) -> Optional[dict]:
    if not raw:
        return None
    try:
        data = json.loads(raw.decode("utf-8", errors="strict").strip())
    except (UnicodeDecodeError, json.JSONDecodeError):
        return None
    if not isinstance(data, dict) or not isinstance(data.get("type"), str) or not isinstance(data.get("body"), dict):
        return None
    return data


def parse_identity_body(body: dict) -> Optional[dict]:
    dev_id = str(body.get("deviceId") or "").strip()
    name = str(body.get("deviceName") or "").strip() or "Phone"
    if not dev_id:
        return None
    try:
        tcp_port = int(body.get("tcpPort") or UDP_PORT)
    except (TypeError, ValueError):
        tcp_port = UDP_PORT
    if not (1 <= tcp_port <= 65535):
        return None
    return {
        "device_id": dev_id,
        "name": name,
        "tcp_port": tcp_port,
        "device_type": str(body.get("deviceType") or "phone").lower(),
    }


def parse_battery_body(body: dict) -> Optional[tuple[float, bool]]:
    """(porcentagem 0..100, carregando) ou None quando o celular ainda manda -1 (desconhecido)."""
    charge = body.get("currentCharge")
    if isinstance(charge, bool) or not isinstance(charge, (int, float)):
        return None
    level = int(round(charge))
    if not (0 <= level <= 100):
        return None
    return float(level), bool(body.get("isCharging", False))


# --- Modelo de estado para a UI do Hub ---

@dataclass(frozen=True)
class PhonePeer:
    device_id: str
    name: str
    paired: bool = False
    connected: bool = False
    pairing_state: str = "none"         # "none", "outgoing", "incoming"
    verification_code: str = ""
    percent: Optional[float] = None
    charging: bool = False
    device_type: str = "phone"


class _TlsTcpServer(QTcpServer):
    """QTcpServer que cria QSslSocket em vez de QTcpSocket para conexões entrantes."""

    def __init__(self, on_socket: Callable[[QSslSocket], None], parent=None):
        super().__init__(parent)
        self._on_socket = on_socket

    def incomingConnection(self, handle: int):
        sock = QSslSocket(self)
        if sock.setSocketDescriptor(handle):
            self._on_socket(sock)
        else:
            sock.deleteLater()


class _PeerSession:
    """Sessão TCP/TLS ativa com um celular na rede local."""

    def __init__(self, sock: QSslSocket, incoming: bool, device_id: str = "", name: str = "", device_type: str = "phone"):
        self.sock = sock
        self.incoming = incoming
        self.device_id = device_id
        self.name = name
        self.device_type = device_type
        self.encrypted = False
        self.cert_sha256 = ""
        self.verification_code = ""
        self.pairing_state = "none"
        self.percent: Optional[float] = None
        self.charging = False
        self.buf = bytearray()
        self.last_rx_at: float = time.monotonic()
        self.last_req_at: float = 0.0


# --- Registro do serviço ativo (para BatteryService.read_all_sources) ---

_active_service: Optional[KdeConnectService] = None


def register_active_service(svc: Optional[KdeConnectService]) -> None:
    global _active_service
    _active_service = svc


def read_devices() -> list[BatteryDevice]:
    svc = _active_service
    return svc.snapshot_devices() if svc is not None else []


class KdeConnectService(QObject):
    """Gerencia descoberta LAN, pareamento TLS e leitura em tempo real de bateria via KDE Connect."""

    peers_changed = Signal(list)        # list[PhonePeer]
    battery_changed = Signal()          # emitido sempre que a lista/nível de celulares pareados muda

    def __init__(self, parent=None, storage_dir: Optional[Path] = None,
                 get_paired: Optional[Callable[[], dict]] = None,
                 set_paired: Optional[Callable[[dict], None]] = None,
                 get_ignored: Optional[Callable[[], list[str]]] = None,
                 set_ignored: Optional[Callable[[list[str]], None]] = None):
        super().__init__(parent)
        self._storage_dir = storage_dir or (Path(get_app_data_dir()) / "kdeconnect")
        self._get_paired = get_paired or (lambda: dict(config_manager.get_battery("paired_phones", {}) or {}))
        self._set_paired = set_paired or (lambda d: config_manager.set_battery("paired_phones", dict(d)))
        self._get_ignored = get_ignored or (lambda: list(config_manager.get_battery("ignored_phones", []) or []))
        self._set_ignored = set_ignored or (lambda ids: config_manager.set_battery("ignored_phones", sorted(set(ids))))

        self._device_id = ""
        self._device_name = socket.gethostname() or "Aimedget PC"
        self._ssl_cert: Optional[QSslCertificate] = None
        self._ssl_key: Optional[QSslKey] = None

        self._running = False
        self._udp: Optional[QUdpSocket] = None
        self._tcp: Optional[_TlsTcpServer] = None
        self._tcp_port = 0
        self._pending_sockets: set[_PeerSession] = set()
        self._sessions: dict[str, _PeerSession] = {}      # device_id -> sessão TLS ativa
        self._connecting: set[str] = set()                # device_ids com tentativa TCP em curso
        self._lock = threading.Lock()
        self._snapshot: list[BatteryDevice] = []

        self._bcast_timer = QTimer(self)
        self._bcast_timer.setInterval(BROADCAST_INTERVAL_MS)
        self._bcast_timer.timeout.connect(self.broadcast_if_needed)

    # --- Ciclo de vida (só abre portas com consentimento) ---

    def is_running(self) -> bool:
        return self._running

    def tcp_port(self) -> int:
        return self._tcp_port

    def device_id(self) -> str:
        self._ensure_identity()
        return self._device_id

    def _ensure_identity(self):
        if self._ssl_cert is not None and self._ssl_key is not None:
            return
        dev_id, key_pem, cert_pem = kdeconnect_cert.load_or_create_identity(self._storage_dir)
        self._device_id = dev_id
        self._ssl_key = QSslKey(key_pem, QSsl.KeyAlgorithm.Ec, QSsl.EncodingFormat.Pem)
        self._ssl_cert = QSslCertificate(cert_pem, QSsl.EncodingFormat.Pem)

    def start(self) -> bool:
        if self._running:
            return True
        if not QSslSocket.supportsSsl():
            log.warning("kdeconnect: QSslSocket sem suporte a SSL")
            return False
        self._ensure_identity()

        self._tcp = _TlsTcpServer(self._on_incoming_tcp, self)
        bound_port = 0
        for port in range(TCP_PORT_MIN, TCP_PORT_MAX + 1):
            if self._tcp.listen(QHostAddress.SpecialAddress.AnyIPv4, port):
                bound_port = port
                break
        if bound_port == 0:
            log.warning("kdeconnect: nenhuma porta TCP livre em %d..%d", TCP_PORT_MIN, TCP_PORT_MAX)
            self._tcp.deleteLater()
            self._tcp = None
            return False
        self._tcp_port = bound_port

        self._udp = QUdpSocket(self)
        flags = QUdpSocket.BindFlag.ShareAddress | QUdpSocket.BindFlag.ReuseAddressHint
        if not self._udp.bind(QHostAddress.SpecialAddress.AnyIPv4, UDP_PORT, flags):
            log.warning("kdeconnect: não abriu UDP %d (%s)", UDP_PORT, self._udp.errorString())
        self._udp.readyRead.connect(self._on_udp_ready)

        self._running = True
        self._bcast_timer.start()
        self.broadcast_now()
        self._refresh_outputs(emit_battery=True)
        log.info("kdeconnect: ativo (TCP %d, id %s)", self._tcp_port, self._device_id[:8])
        return True

    def stop(self):
        if not self._running:
            return
        self._running = False
        self._bcast_timer.stop()
        if self._udp is not None:
            self._udp.close()
            self._udp.deleteLater()
            self._udp = None
        if self._tcp is not None:
            self._tcp.close()
            self._tcp.deleteLater()
            self._tcp = None
        self._tcp_port = 0
        for sess in list(self._pending_sockets) + list(self._sessions.values()):
            self._close_session(sess, notify=False)
        self._pending_sockets.clear()
        self._sessions.clear()
        self._connecting.clear()
        self._refresh_outputs(emit_battery=True)

    def _send_battery_request(self, sess: _PeerSession) -> bool:
        """Envia `kdeconnect.battery.request` em uma sessão criptografada ativa."""
        if not self._running or not sess.encrypted:
            return False
        try:
            sess.sock.write(build_battery_request_packet())
            sess.sock.flush()
            sess.last_req_at = time.monotonic()
            return True
        except RuntimeError:
            return False

    def request_battery_all(self):
        """Pede leitura imediata de bateria a todos os celulares pareados conectados (e anuncia se algum está ausente)."""
        if not self._running:
            return
        paired = self._get_paired()
        missing = False
        for did in paired:
            sess = self._sessions.get(did)
            if sess is not None and sess.encrypted:
                self._send_battery_request(sess)
            else:
                missing = True
        if missing or not paired:
            self.broadcast_now()

    def broadcast_if_needed(self):
        """Só anuncia em UDP quando falta algum celular pareado se conectar (ou nenhum foi pareado ainda).
        Evita que o KDE Connect Android abra uma nova conexão TCP a cada 10 s enquanto já está conectado.
        Se algum celular pareado conectou mas ainda está sem carga (`percent is None`), envia `battery.request`
        como pedido suave (clientes antigos/iOS respondem), mas NUNCA derruba a sessão por silêncio — o Android
        moderno ignora `battery.request` e só envia `kdeconnect.battery` quando a porcentagem muda; sockets
        mortos são detectados no nível TCP pelo keepalive do sistema (`_enable_tcp_keepalive`)."""
        if not self._running:
            return
        paired = self._get_paired()
        for did in paired:
            sess = self._sessions.get(did)
            if sess is not None and sess.encrypted and sess.percent is None:
                self._send_battery_request(sess)
        if paired and all(did in self._sessions and self._sessions[did].encrypted for did in paired):
            return
        self.broadcast_now()

    @staticmethod
    def _enable_tcp_keepalive(sock: QSslSocket, idle_ms: int = 30_000, interval_ms: int = 5_000) -> None:
        """Ativa keepalive TCP rápido no Windows (30 s ocioso / 5 s entre sondas) para detectar celular que saiu
        da rede sem depender de resposta de aplicação (o Android moderno não responde a `battery.request`)."""
        sock.setSocketOption(QAbstractSocket.SocketOption.KeepAliveOption, 1)
        if sys.platform != "win32":
            return
        try:
            fd = int(sock.socketDescriptor())
            if fd <= 0:
                return
            import ctypes
            ws2 = ctypes.WinDLL("ws2_32")
            SIO_KEEPALIVE_VALS = 0x98000004
            in_buf = struct.pack("III", 1, int(idle_ms), int(interval_ms))
            out_bytes = ctypes.c_ulong(0)
            ws2.WSAIoctl(
                ctypes.c_void_p(fd),
                ctypes.c_ulong(SIO_KEEPALIVE_VALS),
                ctypes.c_char_p(in_buf),
                ctypes.c_ulong(len(in_buf)),
                None,
                ctypes.c_ulong(0),
                ctypes.byref(out_bytes),
                None,
                None,
            )
        except Exception:
            pass

    def broadcast_now(self):
        if not self._running or self._udp is None or not self._tcp_port:
            return
        pkt = build_identity_packet(self._device_id, self._device_name, self._tcp_port)
        self._udp.writeDatagram(pkt, QHostAddress.SpecialAddress.Broadcast, UDP_PORT)

    # --- Descoberta UDP e estabelecimento TCP/TLS ---

    def _configure_ssl(self, sock: QSslSocket):
        sock.setSocketOption(QAbstractSocket.SocketOption.KeepAliveOption, 1)
        cfg = QSslConfiguration.defaultConfiguration()
        cfg.setLocalCertificate(self._ssl_cert)
        cfg.setPrivateKey(self._ssl_key)
        cfg.setPeerVerifyMode(QSslSocket.PeerVerifyMode.QueryPeer)
        sock.setSslConfiguration(cfg)

    def _on_udp_ready(self):
        if self._udp is None:
            return
        while self._udp.hasPendingDatagrams():
            size = self._udp.pendingDatagramSize()
            raw, sender, _port = self._udp.readDatagram(size)
            pkt = parse_packet(bytes(raw))
            if not pkt or pkt["type"] != TYPE_IDENTITY:
                continue
            ident = parse_identity_body(pkt["body"])
            if not ident or ident["device_id"] == self._device_id:
                continue
            if ident["device_id"] in set(self._get_ignored()):
                continue
            self._connect_to_peer(ident, sender)

    def _connect_to_peer(self, ident: dict, host: QHostAddress):
        dev_id = ident["device_id"]
        if dev_id in self._sessions or dev_id in self._connecting:
            return
        self._connecting.add(dev_id)
        sock = QSslSocket(self)
        sess = _PeerSession(sock, incoming=False, device_id=dev_id, name=ident["name"],
                            device_type=ident["device_type"])
        self._pending_sockets.add(sess)
        self._configure_ssl(sock)
        sock.sslErrors.connect(lambda errs, s=sess: self._on_ssl_errors(s, errs))
        sock.encrypted.connect(lambda s=sess: self._on_encrypted(s))
        sock.readyRead.connect(lambda s=sess: self._on_ready_read(s))
        sock.disconnected.connect(lambda s=sess: self._on_disconnected(s))
        sock.errorOccurred.connect(lambda _err, s=sess: self._on_socket_error(s))
        sock.connected.connect(lambda s=sess: self._on_outgoing_connected(s))
        sock.connectToHost(host, ident["tcp_port"])

    def _on_outgoing_connected(self, sess: _PeerSession):
        if not self._running:
            self._close_session(sess, notify=False)
            return
        # Protocolo KDE Connect: quem abriu a conexão TCP manda identity em claro e sobe como TLS server
        sess.sock.write(build_identity_packet(self._device_id, self._device_name, self._tcp_port))
        sess.sock.flush()
        sess.sock.startServerEncryption()

    def _on_incoming_tcp(self, sock: QSslSocket):
        if not self._running:
            sock.disconnectFromHost()
            sock.deleteLater()
            return
        sess = _PeerSession(sock, incoming=True)
        self._pending_sockets.add(sess)
        self._configure_ssl(sock)
        sock.sslErrors.connect(lambda errs, s=sess: self._on_ssl_errors(s, errs))
        sock.encrypted.connect(lambda s=sess: self._on_encrypted(s))
        sock.readyRead.connect(lambda s=sess: self._on_ready_read(s))
        sock.disconnected.connect(lambda s=sess: self._on_disconnected(s))
        sock.errorOccurred.connect(lambda _err, s=sess: self._on_socket_error(s))

    def _on_ssl_errors(self, sess: _PeerSession, errors: list[QSslError]):
        if all(e.error() in _IGNORED_SSL_ERRORS for e in errors):
            sess.sock.ignoreSslErrors()

    def _on_encrypted(self, sess: _PeerSession):
        sess.encrypted = True
        self._enable_tcp_keepalive(sess.sock)
        cert = sess.sock.peerCertificate()
        if cert.isNull():
            self._close_session(sess, notify=False)
            return
        der = bytes(cert.toDer())
        sess.cert_sha256 = kdeconnect_cert.cert_sha256(der)
        sess.verification_code = kdeconnect_cert.fingerprint_code(der)

        paired = self._get_paired()
        if sess.device_id in paired:
            expected_sha = str(paired[sess.device_id].get("cert_sha256") or "").lower()
            if expected_sha and expected_sha != sess.cert_sha256:
                log.warning("kdeconnect: certificado divergente para %s; conexão rejeitada", sess.device_id)
                self._close_session(sess, notify=False)
                return

        self._pending_sockets.discard(sess)
        self._connecting.discard(sess.device_id)
        old = self._sessions.get(sess.device_id)
        if old is not None and old is not sess:
            # Preserva a última carga conhecida na troca de sessão TCP para não piscar nem voltar para "—"
            if sess.percent is None and old.percent is not None:
                sess.percent = old.percent
                sess.charging = old.charging
            # O Android abre uma conexão nova a cada anúncio UDP (10 s). Um pedido de pareamento em curso precisa
            # passar para a sessão nova; senão o "sim" do celular chega numa sessão "none", vira um pedido entrante e
            # a primeira bateria (enviada uma vez só, logo após parear) é descartada.
            if sess.pairing_state == "none" and old.pairing_state != "none":
                sess.pairing_state = old.pairing_state
            self._close_session(old, notify=False)
        sess.last_rx_at = time.monotonic()
        self._sessions[sess.device_id] = sess

        if sess.device_id in paired:
            # Atualiza o nome salvo se mudou e pede o nível atual imediatamente (+ retry curto caso o Android
            # ainda esteja carregando o BatteryPlugin logo após a conexão/pareamento)
            if sess.name and paired[sess.device_id].get("name") != sess.name:
                paired[sess.device_id]["name"] = sess.name
                self._set_paired(paired)
            self._request_battery_with_retry(sess)
        self._refresh_outputs(emit_battery=sess.percent is not None)

    def _request_battery_with_retry(self, sess: _PeerSession):
        """Pede a bateria agora e tenta de novo em 600 ms e 1.8 s se o celular ainda não respondeu (janela em que o
        KDE Connect Android termina de carregar o BatteryPlugin após parear ou reconectar)."""
        def _send_if_needed(s: _PeerSession = sess):
            if not self._running or s.percent is not None or self._sessions.get(s.device_id) is not s or not s.encrypted:
                return
            self._send_battery_request(s)

        _send_if_needed()
        QTimer.singleShot(600, self, _send_if_needed)
        QTimer.singleShot(1800, self, _send_if_needed)

    def _on_ready_read(self, sess: _PeerSession):
        chunk = bytes(sess.sock.readAll())
        if not chunk:
            return
        sess.last_rx_at = time.monotonic()
        sess.buf.extend(chunk)
        while b"\n" in sess.buf:
            idx = sess.buf.index(b"\n")
            line = bytes(sess.buf[:idx])
            del sess.buf[:idx + 1]
            if not sess.encrypted:
                # Conexão entrante: primeiro pacote em claro é o `kdeconnect.identity`
                pkt = parse_packet(line)
                ident = parse_identity_body(pkt["body"]) if pkt and pkt["type"] == TYPE_IDENTITY else None
                if not ident or ident["device_id"] == self._device_id:
                    self._close_session(sess, notify=False)
                    return
                sess.device_id = ident["device_id"]
                sess.name = ident["name"]
                sess.device_type = ident["device_type"]
                sess.sock.startClientEncryption()
                return
            self._handle_packet(sess, line)

    def _handle_packet(self, sess: _PeerSession, line: bytes):
        pkt = parse_packet(line)
        if pkt is None:
            return
        ptype = pkt["type"]
        body = pkt["body"]
        paired = self._get_paired()

        if ptype == TYPE_PAIR:
            wants_pair = bool(body.get("pair", False))
            if not wants_pair:
                sess.pairing_state = "none"
                if sess.device_id in paired:
                    paired.pop(sess.device_id, None)
                    self._set_paired(paired)
                sess.percent = None
                self._refresh_outputs(emit_battery=True)
                return
            if sess.pairing_state == "outgoing":
                # Celular aceitou nosso pedido de pareamento
                self._mark_paired(sess)
                self._request_battery_with_retry(sess)
                self._refresh_outputs(emit_battery=True)
            elif sess.device_id in paired:
                # Reafirmação de pareamento de dispositivo já confiado
                sess.sock.write(build_pair_packet(True))
                sess.sock.flush()
                self._request_battery_with_retry(sess)
            else:
                # Celular iniciou o pedido: mostra na UI para o usuário confirmar
                sess.pairing_state = "incoming"
                self._refresh_outputs(emit_battery=False)
            return

        if sess.device_id not in paired:
            return  # ignora qualquer outro pacote antes do pareamento

        if ptype == CAP_BATTERY:
            parsed = parse_battery_body(body)
            if parsed is None:
                return
            pct, charging = parsed
            changed = (sess.percent != pct or sess.charging != charging)
            sess.percent, sess.charging = pct, charging
            if changed:
                self._refresh_outputs(emit_battery=True)

    def _mark_paired(self, sess: _PeerSession):
        sess.pairing_state = "none"
        paired = self._get_paired()
        paired[sess.device_id] = {"name": sess.name or "Phone", "cert_sha256": sess.cert_sha256}
        self._set_paired(paired)

    def _on_socket_error(self, sess: _PeerSession):
        if sess.sock.error() != QAbstractSocket.SocketError.RemoteHostClosedError:
            log.debug("kdeconnect: socket %s erro %s", sess.device_id or "?", sess.sock.errorString())
        self._close_session(sess, notify=True)

    def _on_disconnected(self, sess: _PeerSession):
        self._close_session(sess, notify=True)

    def _close_session(self, sess: _PeerSession, notify: bool):
        self._pending_sockets.discard(sess)
        if sess.device_id:
            self._connecting.discard(sess.device_id)
            if self._sessions.get(sess.device_id) is sess:
                del self._sessions[sess.device_id]
        try:
            sess.sock.blockSignals(True)
            if sess.sock.state() != QAbstractSocket.SocketState.UnconnectedState:
                sess.sock.abort()
            sess.sock.deleteLater()
        except RuntimeError:
            pass
        if notify:
            self._refresh_outputs(emit_battery=True)

    # --- Ações da UI do Hub ---

    def request_pair(self, device_id: str) -> bool:
        sess = self._sessions.get(device_id)
        if sess is None or not sess.encrypted:
            return False
        sess.pairing_state = "outgoing"
        sess.sock.write(build_pair_packet(True))
        sess.sock.flush()
        self._refresh_outputs(emit_battery=False)
        return True

    def accept_pair(self, device_id: str) -> bool:
        sess = self._sessions.get(device_id)
        if sess is None or not sess.encrypted:
            return False
        self._mark_paired(sess)
        sess.sock.write(build_pair_packet(True))
        sess.sock.flush()
        self._request_battery_with_retry(sess)
        self._refresh_outputs(emit_battery=True)
        return True

    def cancel_pair(self, device_id: str):
        sess = self._sessions.get(device_id)
        if sess is None:
            return
        sess.pairing_state = "none"
        if sess.encrypted:
            sess.sock.write(build_pair_packet(False))
            sess.sock.flush()
        self._refresh_outputs(emit_battery=False)

    def unpair(self, device_id: str):
        paired = self._get_paired()
        paired.pop(device_id, None)
        self._set_paired(paired)
        sess = self._sessions.get(device_id)
        if sess is not None:
            sess.pairing_state = "none"
            sess.percent = None
            if sess.encrypted:
                sess.sock.write(build_pair_packet(False))
                sess.sock.flush()
        self._refresh_outputs(emit_battery=True)

    def remove_device(self, device_id: str):
        """Remove o celular do app: despareia (se pareado), fecha a sessão ativa e ignora até nova busca."""
        paired = self._get_paired()
        if device_id in paired:
            paired.pop(device_id, None)
            self._set_paired(paired)
        ignored = set(self._get_ignored())
        ignored.add(device_id)
        self._set_ignored(sorted(ignored))
        sess = self._sessions.get(device_id)
        if sess is not None:
            sess.pairing_state = "none"
            sess.percent = None
            if sess.encrypted:
                sess.sock.write(build_pair_packet(False))
                sess.sock.flush()
            self._close_session(sess, notify=False)
        self._refresh_outputs(emit_battery=True)

    def clear_ignored(self):
        """Permite redescobrir celulares removidos quando o usuário clica em '+ Adicionar celular'."""
        if self._get_ignored():
            self._set_ignored([])

    # --- Consultas de estado ---

    def peers(self) -> list[PhonePeer]:
        paired = self._get_paired()
        ignored = set(self._get_ignored())
        out: list[PhonePeer] = []
        seen: set[str] = set()
        for dev_id, meta in sorted(paired.items(), key=lambda kv: str(kv[1].get("name", "")).casefold()):
            sess = self._sessions.get(dev_id)
            seen.add(dev_id)
            out.append(PhonePeer(
                device_id=dev_id,
                name=(sess.name if sess and sess.name else str(meta.get("name") or "Phone")),
                paired=True,
                connected=bool(sess and sess.encrypted),
                pairing_state=sess.pairing_state if sess else "none",
                verification_code=sess.verification_code if sess else "",
                percent=sess.percent if (sess and sess.encrypted) else None,
                charging=bool(sess.charging) if (sess and sess.encrypted) else False,
                device_type=sess.device_type if sess else "phone",
            ))
        for dev_id, sess in sorted(self._sessions.items(), key=lambda kv: kv[1].name.casefold()):
            if dev_id in seen or dev_id in ignored or not sess.encrypted:
                continue
            out.append(PhonePeer(
                device_id=dev_id,
                name=sess.name or "Phone",
                paired=False,
                connected=True,
                pairing_state=sess.pairing_state,
                verification_code=sess.verification_code,
                device_type=sess.device_type,
            ))
        return out

    def snapshot_devices(self) -> list[BatteryDevice]:
        with self._lock:
            return list(self._snapshot)

    def _refresh_outputs(self, emit_battery: bool):
        peer_list = self.peers()
        devices = [
            BatteryDevice(
                id=f"{SOURCE}:{p.device_id}",
                name=p.name,
                kind=KIND_PHONE,
                percent=p.percent,
                charging=p.charging,
                approximate=False,
                source=SOURCE,
            )
            for p in peer_list
            if p.paired and p.connected and p.percent is not None
        ]
        with self._lock:
            self._snapshot = devices
        self.peers_changed.emit(peer_list)
        if emit_battery:
            self.battery_changed.emit()
