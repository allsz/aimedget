"""Testes de bateria do celular via KDE Connect: cert ECDSA, protocolo TLS em loopback, QR ISO e PhoneBatteryCard."""

from __future__ import annotations

import json
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from PySide6.QtCore import QCoreApplication, QPoint
from PySide6.QtNetwork import QHostAddress, QSsl, QSslCertificate, QSslConfiguration, QSslKey, QSslSocket
from PySide6.QtWidgets import QApplication

from app.core.i18n import i18n, t
from app.hub.components.expandable_button import ExpandableIconButton, draw_plus_icon, draw_unlink_icon
from app.hub.components.phone_battery_card import ANDROID_STORE_URL, IOS_STORE_URL, PhoneBatteryCard
from app.hub.components.qr_code import QrCodeWidget, encode_qr
from app.hub.components.qr_poster_overlay import POSTER_H, POSTER_W, QrPosterOverlay
from app.hub.theme import THEME_DARK, THEME_LIGHT, THEME_TRUE_DARK
from app.services.battery import kdeconnect, kdeconnect_cert
from app.services.battery.kdeconnect import KdeConnectService, PhonePeer
from app.services.battery.models import KIND_PHONE


def _app():
    return QApplication.instance() or QApplication([])


def _spin(predicate, timeout_s: float = 2.0):
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        QCoreApplication.processEvents()
        if predicate():
            return True
        time.sleep(0.01)
    return bool(predicate())


class CertAndQrTests(unittest.TestCase):
    def test_generated_ec_cert_loads_in_qt_ssl(self):
        key_pem, cert_pem = kdeconnect_cert.generate_self_signed_ec_pem("aimedget_unit_id")
        qkey = QSslKey(key_pem, QSsl.KeyAlgorithm.Ec, QSsl.EncodingFormat.Pem)
        qcert = QSslCertificate(cert_pem, QSsl.EncodingFormat.Pem)
        self.assertFalse(qkey.isNull())
        self.assertEqual(qkey.length(), 256)
        self.assertFalse(qcert.isNull())
        self.assertTrue(qcert.isSelfSigned())
        self.assertEqual(qcert.subjectInfo(QSslCertificate.SubjectInfo.CommonName), ["aimedget_unit_id"])
        code = kdeconnect_cert.fingerprint_code(bytes(qcert.toDer()))
        self.assertRegex(code, r"^[0-9A-F]{4}-[0-9A-F]{4}$")

    def test_qr_encoder_generates_valid_matrices_for_both_store_urls(self):
        for url in (ANDROID_STORE_URL, IOS_STORE_URL):
            mat = encode_qr(url)
            n = len(mat)
            self.assertGreaterEqual(n, 29)
            self.assertEqual(len(mat[0]), n)
            # Padrão localizador 7x7 no canto superior esquerdo e módulo escuro fixo
            self.assertTrue(all(mat[0][c] for c in range(7)))
            self.assertTrue(all(mat[6][c] for c in range(7)))
            self.assertTrue(mat[3][3])
            self.assertTrue(mat[n - 8][8])

    def test_qr_widget_paints_cleanly(self):
        _app()
        w = QrCodeWidget(ANDROID_STORE_URL, size_px=84)
        pix = w.grab()
        self.assertEqual((pix.width(), pix.height()), (84, 84))


class ProtocolAndLoopbackTlsTests(unittest.TestCase):
    def test_battery_packet_parser_bounds(self):
        self.assertEqual(kdeconnect.parse_battery_body({"currentCharge": 69, "isCharging": False}), (69.0, False))
        self.assertEqual(kdeconnect.parse_battery_body({"currentCharge": 100, "isCharging": True}), (100.0, True))
        self.assertIsNone(kdeconnect.parse_battery_body({"currentCharge": -1, "isCharging": False}))
        self.assertIsNone(kdeconnect.parse_battery_body({"currentCharge": 101, "isCharging": False}))
        self.assertIsNone(kdeconnect.parse_battery_body({"currentCharge": True}))

    def test_real_tls_loopback_discovery_pair_battery_and_disconnect(self):
        """Handshake TLS real em 127.0.0.1: bateria antes de parear é ignorada; após parear chega com 1% exato;
        desconectando some na hora sem cache antigo."""
        _app()
        store: dict = {}
        with tempfile.TemporaryDirectory() as td:
            svc = KdeConnectService(
                storage_dir=Path(td) / "pc",
                get_paired=lambda: dict(store),
                set_paired=lambda d: (store.clear(), store.update(d)),
            )
            self.assertTrue(svc.start())
            port = svc.tcp_port()
            self.assertGreaterEqual(port, kdeconnect.TCP_PORT_MIN)

            # Simula o celular (cliente TCP -> envia identity em claro -> sobe como TLS server)
            p_key_pem, p_cert_pem = kdeconnect_cert.generate_self_signed_ec_pem("phone_real_01")
            p_key = QSslKey(p_key_pem, QSsl.KeyAlgorithm.Ec, QSsl.EncodingFormat.Pem)
            p_cert = QSslCertificate(p_cert_pem, QSsl.EncodingFormat.Pem)

            phone = QSslSocket()
            cfg = QSslConfiguration.defaultConfiguration()
            cfg.setLocalCertificate(p_cert)
            cfg.setPrivateKey(p_key)
            cfg.setPeerVerifyMode(QSslSocket.PeerVerifyMode.QueryPeer)
            phone.setSslConfiguration(cfg)
            phone.sslErrors.connect(lambda _errs: phone.ignoreSslErrors())

            phone_rx = bytearray()
            received_packets: list[dict] = []

            def on_phone_read():
                phone_rx.extend(bytes(phone.readAll()))
                while b"\n" in phone_rx:
                    i = phone_rx.index(b"\n")
                    line = bytes(phone_rx[:i])
                    del phone_rx[:i + 1]
                    pkt = kdeconnect.parse_packet(line)
                    if pkt:
                        received_packets.append(pkt)

            phone.readyRead.connect(on_phone_read)
            try:
                phone.connectToHost(QHostAddress.SpecialAddress.LocalHost, port)
                self.assertTrue(_spin(lambda: phone.state() == QSslSocket.SocketState.ConnectedState))
                ident = {
                    "id": 1, "type": "kdeconnect.identity",
                    "body": {"deviceId": "phone_real_01", "deviceName": "Matthew's Phone",
                             "protocolVersion": 7, "deviceType": "phone", "tcpPort": 1716},
                }
                phone.write((json.dumps(ident) + "\n").encode("utf-8"))
                phone.flush()
                phone.startServerEncryption()

                self.assertTrue(_spin(lambda: phone.isEncrypted() and any(p.device_id == "phone_real_01" for p in svc.peers())))

                # Antes de parear: pacote de bateria DEVE ser ignorado
                batt_pkt = (json.dumps({"id": 2, "type": "kdeconnect.battery",
                                        "body": {"currentCharge": 80, "isCharging": False}}) + "\n").encode("utf-8")
                phone.write(batt_pkt)
                phone.flush()
                _spin(lambda: False, timeout_s=0.1)
                self.assertEqual(svc.snapshot_devices(), [])

                # Pareamento: PC pede -> celular recebe kdeconnect.pair -> celular aceita
                self.assertTrue(svc.request_pair("phone_real_01"))
                self.assertTrue(_spin(lambda: any(p["type"] == "kdeconnect.pair" for p in received_packets)))
                phone.write(kdeconnect.build_pair_packet(True))
                phone.flush()
                self.assertTrue(_spin(lambda: any(p["type"] == "kdeconnect.battery.request" for p in received_packets)))
                self.assertIn("phone_real_01", store)

                # Agora a bateria de 69% carregando entra no snapshot imediatamente
                live_pkt = (json.dumps({"id": 3, "type": "kdeconnect.battery",
                                        "body": {"currentCharge": 69, "isCharging": True}}) + "\n").encode("utf-8")
                phone.write(live_pkt)
                phone.flush()
                self.assertTrue(_spin(lambda: len(svc.snapshot_devices()) == 1))
                dev = svc.snapshot_devices()[0]
                self.assertEqual((dev.id, dev.name, dev.kind, dev.percent, dev.charging, dev.source),
                                 ("kdeconnect:phone_real_01", "Matthew's Phone", KIND_PHONE, 69.0, True, "kdeconnect"))

                # Desconectou da rede -> some imediatamente (zero cache velho)
                phone.disconnectFromHost()
                self.assertTrue(_spin(lambda: len(svc.snapshot_devices()) == 0))
            finally:
                phone.abort()
                phone.deleteLater()
                svc.stop()
                svc.deleteLater()
                QCoreApplication.processEvents()

    def test_periodic_broadcast_skips_when_all_paired_phones_connected(self):
        _app()
        with tempfile.TemporaryDirectory() as td:
            svc = KdeConnectService(
                storage_dir=Path(td) / "pc",
                get_paired=lambda: {"p1": {"name": "Phone", "cert_sha256": "abc"}},
                set_paired=lambda _d: None,
            )
            svc._running = True
            sent = []
            svc.broadcast_now = lambda: sent.append(1)

            # Desconectado -> anuncia em UDP para reconectar
            svc.broadcast_if_needed()
            self.assertEqual(len(sent), 1)

            # Conectado e criptografado com leitura (mesmo sem mudar por >90 s) -> NÃO anuncia e NÃO derruba!
            now = time.monotonic()
            fake_sock = mock.Mock()
            fake_sess = mock.Mock(device_id="p1", encrypted=True, percent=80.0, sock=fake_sock,
                                  last_rx_at=now - 300.0, last_req_at=now - 120.0)
            svc._sessions["p1"] = fake_sess
            svc.broadcast_if_needed()
            self.assertEqual(len(sent), 1)
            self.assertIn("p1", svc._sessions)
            fake_sock.write.assert_not_called()

            # Conectado mas ainda sem carga (`percent=None`) -> envia `kdeconnect.battery.request` suave sem derrubar
            fake_sess.percent = None
            svc.broadcast_if_needed()
            self.assertEqual(len(sent), 1)
            self.assertIn("p1", svc._sessions)
            fake_sock.write.assert_called_once()

    def test_pair_request_survives_android_reconnect(self):
        """O Android abre uma conexão nova a cada anúncio UDP. Se isso acontece entre clicar Parear e aceitar no
        celular, o "sim" chega na sessão nova: ela tem de lembrar o pedido, parear na primeira e aceitar a bateria."""
        _app()
        store: dict = {}

        def fake_sock():
            sock = mock.Mock()
            sock.peerCertificate.return_value.isNull.return_value = False
            sock.peerCertificate.return_value.toDer.return_value = b"phone-cert"
            sock.socketDescriptor.return_value = -1
            sock.state.return_value = kdeconnect.QAbstractSocket.SocketState.UnconnectedState
            return sock

        def packet(ptype, body):
            return json.dumps({"id": 1, "type": ptype, "body": body}).encode("utf-8")

        with tempfile.TemporaryDirectory() as td:
            svc = KdeConnectService(
                storage_dir=Path(td) / "pc",
                get_paired=lambda: dict(store),
                set_paired=lambda d: (store.clear(), store.update(d)),
                get_ignored=lambda: [],
                set_ignored=lambda _ids: None,
            )
            svc._running = True
            try:
                first = kdeconnect._PeerSession(fake_sock(), incoming=True, device_id="p1", name="Galaxy")
                svc._on_encrypted(first)
                self.assertTrue(svc.request_pair("p1"))

                second = kdeconnect._PeerSession(fake_sock(), incoming=True, device_id="p1", name="Galaxy")
                svc._on_encrypted(second)
                self.assertIs(svc._sessions["p1"], second)
                self.assertEqual(svc.peers()[0].pairing_state, "outgoing")

                svc._handle_packet(second, packet("kdeconnect.pair", {"pair": True}))
                svc._handle_packet(second, packet("kdeconnect.battery", {"currentCharge": 89, "isCharging": False}))
                peer = svc.peers()[0]
                self.assertTrue(peer.paired)
                self.assertEqual(peer.pairing_state, "none")
                self.assertEqual(peer.percent, 89.0)
                self.assertIn("p1", store)
            finally:
                svc._running = False
                svc.deleteLater()

    def test_reconnect_without_pending_request_stays_unpaired(self):
        """Sem pedido em curso, a sessão nova continua "none" (nada é inventado na troca)."""
        _app()
        with tempfile.TemporaryDirectory() as td:
            svc = KdeConnectService(storage_dir=Path(td) / "pc", get_paired=lambda: {}, set_paired=lambda _d: None,
                                    get_ignored=lambda: [], set_ignored=lambda _ids: None)
            svc._running = True
            try:
                for _ in range(2):
                    sock = mock.Mock()
                    sock.peerCertificate.return_value.isNull.return_value = False
                    sock.peerCertificate.return_value.toDer.return_value = b"phone-cert"
                    sock.socketDescriptor.return_value = -1
                    svc._on_encrypted(kdeconnect._PeerSession(sock, incoming=True, device_id="p1", name="Galaxy"))
                self.assertEqual(svc.peers()[0].pairing_state, "none")
            finally:
                svc._running = False
                svc.deleteLater()


class _FakePhoneService(KdeConnectService):
    def __init__(self):
        super().__init__(get_paired=lambda: {}, set_paired=lambda _d: None)
        self._fake_peers: list[PhonePeer] = []
        self.started = False
        self.broadcasts = 0
        self.unpaired_ids: list[str] = []
        self.removed_ids: list[str] = []
        self.cleared_ignored = 0

    def start(self) -> bool:
        self.started = True
        self._running = True
        return True

    def stop(self):
        self.started = False
        self._running = False

    def broadcast_now(self):
        self.broadcasts += 1

    def peers(self) -> list[PhonePeer]:
        return list(self._fake_peers)

    def unpair(self, device_id: str):
        self.unpaired_ids.append(device_id)
        updated = []
        for p in self._fake_peers:
            if p.device_id == device_id:
                updated.append(PhonePeer(device_id=p.device_id, name=p.name, paired=False, connected=True))
            else:
                updated.append(p)
        self.push_peers(updated)

    def remove_device(self, device_id: str):
        self.removed_ids.append(device_id)
        self.push_peers([p for p in self._fake_peers if p.device_id != device_id])

    def clear_ignored(self):
        self.cleared_ignored += 1

    def push_peers(self, peers: list[PhonePeer]):
        self._fake_peers = list(peers)
        self.peers_changed.emit(list(peers))


class _FakeController:
    def __init__(self):
        from PySide6.QtCore import QObject, Signal

        class _Sig(QObject):
            changed = Signal(bool)

        self._sig = _Sig()
        self.phone_enabled_changed = self._sig.changed
        self.phone_service = _FakePhoneService()
        self._enabled = False

    def is_phone_battery_enabled(self) -> bool:
        return self._enabled

    def set_phone_battery_enabled(self, enabled: bool):
        self._enabled = bool(enabled)
        if enabled:
            self.phone_service.start()
        else:
            self.phone_service.stop()
        self.phone_enabled_changed.emit(self._enabled)


class PhoneBatteryCardTests(unittest.TestCase):
    def test_off_omits_plus_and_on_with_no_phone_shows_pulsing_cta_without_below_card(self):
        _app()
        ctrl = _FakeController()
        card = PhoneBatteryCard(ctrl, THEME_DARK)
        card.resize(560, 400)
        card.show()
        QCoreApplication.processEvents()

        # Desligado: sem botão + e sem cartão abaixo
        self.assertFalse(card.sw_enabled.isChecked())
        self.assertFalse(card.btn_add_phone.isVisible())
        self.assertFalse(card.body_fold.is_open())
        self.assertFalse(ctrl.phone_service.started)

        # Ligou sem celular: botão + expandido e pulsando; ZERO cartão abaixo!
        with mock.patch("app.hub.components.expandable_button.animations_enabled", return_value=False), \
                mock.patch("app.hub.components.fold.animations_enabled", return_value=False):
            card.sw_enabled.setChecked(True)
            self.assertTrue(ctrl.phone_service.started)
            self.assertTrue(card.btn_add_phone.isVisible())
            self.assertTrue(card.btn_add_phone.is_expanded())
            self.assertTrue(card.btn_add_phone.is_pulsing())
            self.assertFalse(card.body_fold.is_open())

            # Desligou novamente: some o + e para o serviço
            card.sw_enabled.setChecked(False)
            self.assertFalse(card.btn_add_phone.isVisible())
            self.assertFalse(ctrl.phone_service.started)

        card.close()
        card.deleteLater()
        QCoreApplication.processEvents()

    def test_expandable_button_spring_hover_and_no_animations(self):
        _app()
        btn = ExpandableIconButton(draw_plus_icon, "Adicione o telefone", THEME_DARK, height_px=30)
        btn.show()
        QCoreApplication.processEvents()
        self.assertEqual(btn.width(), 30)

        with mock.patch("app.hub.components.expandable_button.animations_enabled", return_value=True):
            btn.set_expanded(True)
            self.assertTrue(btn.is_animating())
            self.assertTrue(_spin(lambda: not btn.is_animating(), timeout_s=2.0))
            self.assertGreater(btn.width(), 100)

        with mock.patch("app.hub.components.expandable_button.animations_enabled", return_value=False):
            btn.set_expanded(False)
            self.assertFalse(btn.is_animating())
            self.assertEqual(btn.width(), 30)

        unlink_btn = ExpandableIconButton(draw_unlink_icon, "Desparear", THEME_DARK, height_px=30, danger=True)
        unlink_btn.show()
        with mock.patch("app.hub.components.expandable_button.animations_enabled", return_value=False):
            unlink_btn.set_expanded(True)
            self.assertGreater(unlink_btn.width(), 80)

        # Contraste segue exatamente a bolinha do PillSwitch: branco no azul (#1482DF) e no laranja (#FF9F2E), ink só quando pill=True
        from dataclasses import replace as _replace
        for hex_acc in ("#1482DF", "#FF9F2E"):
            accent_theme = _replace(THEME_DARK, accent=hex_acc, pill=False)
            btn.set_theme(accent_theme)
            self.assertEqual(btn._accent_fg().name().lower(), "#ffffff")
        blue_theme = _replace(THEME_LIGHT, accent="#1482DF", pill=False)
        btn.set_theme(blue_theme)
        self.assertEqual(btn._accent_fg().name().lower(), "#ffffff")

        pastel_theme = _replace(THEME_LIGHT, accent="#E8D8A0", pill=True)
        btn.set_theme(pastel_theme)
        self.assertEqual(btn._accent_fg().name().lower(), pastel_theme.ink.lower())

        # Escala proporcional (Ctrl+): dobrar height_px escala pad_x, icon_s e gap na mesma razão
        btn_big = ExpandableIconButton(draw_plus_icon, "Adicione o telefone", blue_theme, height_px=45)
        h1, p1, i1, g1, _ = btn._metrics()
        h2, p2, i2, g2, _ = btn_big._metrics()
        self.assertAlmostEqual(h2 / h1, 1.5, places=4)
        self.assertAlmostEqual(p2 / p1, 1.5, places=4)
        self.assertAlmostEqual(i2 / i1, 1.5, places=4)
        self.assertAlmostEqual(g2 / g1, 1.5, places=4)

        btn.close()
        btn_big.close()
        unlink_btn.close()
        btn.deleteLater()
        btn_big.deleteLater()
        unlink_btn.deleteLater()
        QCoreApplication.processEvents()

    def test_qr_3d_flip_and_auto_close_on_phone_detected(self):
        _app()
        ctrl = _FakeController()
        card = PhoneBatteryCard(ctrl, THEME_LIGHT)
        card.resize(640, 420)
        card.show()
        with mock.patch("app.hub.components.fold.animations_enabled", return_value=False), \
                mock.patch("app.hub.components.qr_poster_overlay.animations_enabled", return_value=False), \
                mock.patch("app.hub.components.expandable_button.animations_enabled", return_value=False):
            card.sw_enabled.setChecked(True)
            overlay = card.open_qr_overlay("android")
            self.assertIsInstance(overlay, QrPosterOverlay)
            self.assertTrue(overlay.isVisible())
            self.assertEqual(overlay.poster.height(), POSTER_H)
            self.assertLessEqual(overlay.poster.width(), POSTER_W)
            self.assertEqual(overlay.qr_card.platform(), "android")

            # Troca pelo seletor e pelo clique no QR (sincronizados)
            overlay.set_platform("ios")
            self.assertEqual(overlay.qr_card.platform(), "ios")
            self.assertEqual(overlay.qr_card.flip_angle(), 180.0)
            overlay.qr_card.set_platform("android", animated=False)
            overlay._on_qr_clicked_flip("android")
            self.assertEqual(overlay.seg_platform.selected(), "android")

            # Celular detectado com o modal aberto -> modal fecha sozinho e entra em Found!
            ctrl.phone_service.push_peers([
                PhonePeer(device_id="p1", name="Galaxy S21 Ultra 5G", paired=False, connected=True)
            ])
            self.assertFalse(overlay.isVisible())
            self.assertIsNone(card._qr_overlay)
            self.assertTrue(card.body_fold.is_open())
            self.assertFalse(card.btn_add_phone.is_pulsing())
            self.assertIn("p1", card._rows)
            self.assertEqual(card._rows["p1"].badge.mode(), "found")

            # Com celular já adicionado, abrir o QR novamente NÃO pode fechar sozinho por updates do p1!
            overlay2 = card.open_qr_overlay("android")
            self.assertTrue(overlay2.isVisible())
            ctrl.phone_service.push_peers([
                PhonePeer(device_id="p1", name="Galaxy S21 Ultra 5G", paired=True, connected=True, percent=80, charging=True)
            ])
            self.assertTrue(overlay2.isVisible())
            self.assertIs(card._qr_overlay, overlay2)

            # Só fecha sozinho quando um NOVO celular (p2) aparece na rede
            ctrl.phone_service.push_peers([
                PhonePeer(device_id="p1", name="Galaxy S21 Ultra 5G", paired=True, connected=True, percent=80, charging=True),
                PhonePeer(device_id="p2", name="iPhone 15", paired=False, connected=True),
            ])
            self.assertFalse(overlay2.isVisible())
            self.assertIsNone(card._qr_overlay)
        card.close()
        card.deleteLater()
        QCoreApplication.processEvents()

    def test_closed_modal_starts_search_timeout_morphs_to_not_found_and_passive_detect_works(self):
        _app()
        prev_lang = i18n.current_language
        i18n.set_language("pt")
        try:
            ctrl = _FakeController()
            card = PhoneBatteryCard(ctrl, THEME_DARK, search_timeout_ms=60)
            card.resize(600, 400)
            card.show()
            with mock.patch("app.hub.components.fold.animations_enabled", return_value=False), \
                    mock.patch("app.hub.components.qr_poster_overlay.animations_enabled", return_value=False), \
                    mock.patch("app.hub.components.expandable_button.animations_enabled", return_value=False):
                card.sw_enabled.setChecked(True)
                overlay = card.open_qr_overlay("android")
                # Usuário fechou o modal sem parear -> linha abaixo mostra "Procurando..." + spinner
                overlay.dismiss(auto=False)
                self.assertEqual(card.search_phase(), "searching")
                self.assertTrue(card.body_fold.is_open())
                self.assertEqual(card._lbl_sub.text(), t("battery_phone_sub"))   # subtítulo original intocado!
                self.assertEqual(card._lbl_search.text(), "Procurando…")
                self.assertFalse(card.search_morph_btn.is_retry_mode())

                # Timeout -> "Não encontrei!" + ícone de atualizar
                self.assertTrue(_spin(lambda: card.search_phase() == "not_found", timeout_s=1.0))
                self.assertEqual(card._lbl_search.text(), "Não encontrei!")
                self.assertTrue(card.search_morph_btn.is_retry_mode())

                # Clique no atualizar volta para "Procurando…" e faz broadcast
                before_bc = ctrl.phone_service.broadcasts
                card.retry_search()
                self.assertEqual(card.search_phase(), "searching")
                self.assertGreater(ctrl.phone_service.broadcasts, before_bc)

                # Mesmo após timeout, detecção passiva ainda pega o celular imediatamente
                self.assertTrue(_spin(lambda: card.search_phase() == "not_found", timeout_s=1.0))
                ctrl.phone_service.push_peers([
                    PhonePeer(device_id="p1", name="Galaxy S21 Ultra 5G", paired=False, connected=True)
                ])
                self.assertEqual(card.search_phase(), "idle")
                self.assertIn("p1", card._rows)
            card.close()
            card.deleteLater()
            QCoreApplication.processEvents()
        finally:
            i18n.set_language(prev_lang)

    def test_persistent_row_morphs_found_paired_charging_and_away(self):
        _app()
        ctrl = _FakeController()
        card = PhoneBatteryCard(ctrl, THEME_LIGHT)
        card.resize(600, 400)
        card.show()
        with mock.patch("app.hub.components.fold.animations_enabled", return_value=False), \
                mock.patch("app.hub.components.phone_battery_card.animations_enabled", return_value=False):
            card.sw_enabled.setChecked(True)
            # 1) Found
            ctrl.phone_service.push_peers([
                PhonePeer(device_id="p1", name="Galaxy S21 Ultra 5G", paired=False, connected=True)
            ])
            row = card._rows["p1"]
            self.assertEqual(row.badge.mode(), "found")
            self.assertEqual(row.badge.ring_morph_value(), 0.0)
            self.assertTrue(row.btn_pair.isVisible())

            # 2) Paired -> mesmo widget faz morph para o meio-anel na cor de destaque!
            ctrl.phone_service.push_peers([
                PhonePeer(device_id="p1", name="Galaxy S21 Ultra 5G", paired=True, connected=True, percent=69.0, charging=False)
            ])
            self.assertIs(card._rows["p1"], row)
            self.assertEqual(row.badge.mode(), "paired")
            self.assertEqual(row.badge.ring_morph_value(), 1.0)
            self.assertTrue(row.btn_unpair.isVisible())
            self.assertFalse(row.btn_pair.isVisible())

            # 3) Charging -> mantém o meio-anel + ativa a bolinha pulsando à esquerda do número
            ctrl.phone_service.push_peers([
                PhonePeer(device_id="p1", name="Galaxy S21 Ultra 5G", paired=True, connected=True, percent=74.0, charging=True)
            ])
            self.assertEqual(row.badge.mode(), "charging")
            self.assertEqual(row.badge.ring_morph_value(), 1.0)
            pix = row.badge.grab()
            self.assertEqual((pix.width(), pix.height()), (52, 52))

            # 4) Away -> recolhe de volta para o ícone discreto do celular
            ctrl.phone_service.push_peers([
                PhonePeer(device_id="p1", name="Galaxy S21 Ultra 5G", paired=True, connected=False, percent=None)
            ])
            self.assertEqual(row.badge.mode(), "away")
            self.assertEqual(row.badge.ring_morph_value(), 0.0)

        for th in (THEME_LIGHT, THEME_DARK, THEME_TRUE_DARK):
            card.set_theme(th)
        card.close()
        card.deleteLater()
        QCoreApplication.processEvents()

    def test_same_network_copy_in_pt_and_en(self):
        prev = i18n.current_language
        try:
            i18n.set_language("en")
            self.assertIn("same network", t("battery_phone_step2").lower())
            self.assertEqual(t("battery_phone_not_found"), "Not found!")
            self.assertEqual(t("battery_phone_remove"), "Remove")
            i18n.set_language("pt")
            self.assertIn("mesma rede", t("battery_phone_step2").lower())
            self.assertEqual(t("battery_phone_not_found"), "Não encontrei!")
            self.assertEqual(t("battery_phone_remove"), "Remover")
        finally:
            i18n.set_language(prev)

    def test_remove_device_auto_unpairs_and_ignores_until_cleared(self):
        _app()
        paired_store = {"p1": {"name": "Galaxy S21 Ultra 5G", "cert_sha256": "abc"}}
        ignored_store: list[str] = []
        with tempfile.TemporaryDirectory() as td:
            svc = KdeConnectService(
                storage_dir=Path(td) / "pc",
                get_paired=lambda: dict(paired_store),
                set_paired=lambda d: (paired_store.clear(), paired_store.update(d)),
                get_ignored=lambda: list(ignored_store),
                set_ignored=lambda ids: (ignored_store.clear(), ignored_store.extend(ids)),
            )
            fake_sock = mock.Mock()
            fake_sock.state.return_value = 0
            fake_sess = kdeconnect._PeerSession(fake_sock, incoming=False, device_id="p1", name="Galaxy S21 Ultra 5G")
            fake_sess.encrypted = True
            svc._sessions["p1"] = fake_sess

            self.assertEqual([p.device_id for p in svc.peers()], ["p1"])
            svc.remove_device("p1")
            self.assertNotIn("p1", paired_store)
            self.assertIn("p1", ignored_store)
            self.assertEqual(svc.peers(), [])

            svc.clear_ignored()
            self.assertEqual(ignored_store, [])
            svc.deleteLater()
            QCoreApplication.processEvents()

    def test_progressive_row_unpair_trapdoor_and_bin_remove_flow(self):
        _app()
        ctrl = _FakeController()
        card = PhoneBatteryCard(ctrl, THEME_DARK)
        card.resize(560, 400)
        card.show()
        QCoreApplication.processEvents()

        with mock.patch("app.hub.components.fold.animations_enabled", return_value=False), \
                mock.patch("app.hub.components.expandable_button.animations_enabled", return_value=False), \
                mock.patch("app.hub.components.phone_battery_card.animations_enabled", return_value=False):
            card.sw_enabled.setChecked(True)
            ctrl.phone_service.push_peers([
                PhonePeer(device_id="p1", name="Galaxy S21 Ultra 5G", paired=True, connected=True, percent=48.0, charging=False)
            ])
            row = card._rows["p1"]
            # Pareado: mostra apenas Unpair (com soft_fill=True e danger=False, igual ao + Adicionar celular); lixeira oculta
            self.assertTrue(row.btn_unpair.isVisible())
            self.assertFalse(row.btn_unpair._danger)
            self.assertTrue(row.btn_unpair._soft_fill)
            self.assertFalse(row.btn_remove.isVisible())
            self.assertFalse(row.btn_pair.isVisible())

            # Desparear -> fluxo progressivo revela Parear + Lixeira (01 Minimal Taper)
            row.btn_unpair.click()
            self.assertEqual(ctrl.phone_service.unpaired_ids, ["p1"])
            self.assertFalse(row.btn_unpair.isVisible())
            self.assertTrue(row.btn_pair.isVisible())
            self.assertTrue(row.btn_remove.isVisible())

            # Clicar na Lixeira -> remove o celular do app e limpa a linha
            row.btn_remove.click()
            self.assertEqual(ctrl.phone_service.removed_ids, ["p1"])
            self.assertNotIn("p1", card._rows)

            # Abrir QR novamente limpa a lista de ignorados para permitir readicionar
            overlay = card.open_qr_overlay("android")
            self.assertGreaterEqual(ctrl.phone_service.cleared_ignored, 1)
            overlay.close()

        card.close()
        card.deleteLater()
        QCoreApplication.processEvents()

    def test_animated_trapdoor_and_orb_drop_fx_complete_cleanly(self):
        _app()
        ctrl = _FakeController()
        card = PhoneBatteryCard(ctrl, THEME_DARK)
        card.resize(560, 400)
        card.show()
        QCoreApplication.processEvents()

        with mock.patch("app.hub.components.fold.animations_enabled", return_value=False), \
                mock.patch("app.hub.components.expandable_button.animations_enabled", return_value=False), \
                mock.patch("app.hub.components.phone_battery_card.animations_enabled", return_value=True):
            card.sw_enabled.setChecked(True)
            ctrl.phone_service.push_peers([
                PhonePeer(device_id="p1", name="Galaxy S21 Ultra 5G", paired=True, connected=True, percent=48.0, charging=False)
            ])
            QCoreApplication.processEvents()
            row = card._rows["p1"]

            # 1) Double Trapdoor Hinge -> Staggered Spring Pop
            row.btn_unpair.click()
            self.assertTrue(card._fx_overlay.is_running())
            self.assertTrue(_spin(lambda: not card._fx_overlay.is_running(), timeout_s=2.0))
            self.assertTrue(row.btn_pair.isVisible())
            self.assertTrue(row.btn_remove.isVisible())

            # 2) Orb Morph & Drop -> remove_device
            row.btn_remove.click()
            self.assertTrue(card._fx_overlay.is_running())
            self.assertTrue(_spin(lambda: "p1" not in card._rows, timeout_s=3.0))
            self.assertEqual(ctrl.phone_service.removed_ids, ["p1"])

        card.close()
        card.deleteLater()
        QCoreApplication.processEvents()

    def test_bin_stays_on_the_right_while_the_phone_is_removed(self):
        """A lixeira ia para o meio do cartão (e a linha encolhia) quando o resto da linha sumia."""
        _app()
        ctrl = _FakeController()
        card = PhoneBatteryCard(ctrl, THEME_DARK)
        card.resize(560, 400)
        card.show()
        with mock.patch("app.hub.components.fold.animations_enabled", return_value=False),                 mock.patch("app.hub.components.expandable_button.animations_enabled", return_value=True),                 mock.patch("app.hub.components.phone_battery_card.animations_enabled", return_value=True):
            card.sw_enabled.setChecked(True)
            ctrl.phone_service.push_peers([
                PhonePeer(device_id="p1", name="Galaxy", paired=False, connected=True, percent=48.0, charging=False)
            ])
            QCoreApplication.processEvents()
            row = card._rows["p1"]
            bin_btn = row.btn_remove
            bin_btn.set_expanded(True)
            self.assertTrue(_spin(lambda: not bin_btn.is_animating(), timeout_s=3.0))

            def right():
                return bin_btn.mapTo(card, QPoint(bin_btn.width(), 0)).x()

            right0, height0, wide = right(), row.height(), bin_btn.width()
            seen = []
            bin_btn.click()
            job = card._fx_overlay._jobs[0]

            def watch():
                if "p1" in card._rows and row.isVisible() and card._fx_overlay.is_running():
                    seen.append((right(), row.height(), bin_btn.width()))
                return "p1" not in card._rows

            self.assertTrue(_spin(watch, timeout_s=4.0))
            self.assertGreater(len(seen), 10)
            for r, h, _w in seen:
                self.assertLessEqual(abs(r - right0), 2)
                self.assertEqual(h, height0)
            self.assertGreater(seen[0][2], bin_btn.height())          # recolhe com movimento, não no corte
            self.assertLess(min(w for _r, _h, w in seen), wide)
            # O orbe cai no centro da lixeira recolhida
            self.assertLessEqual(abs(job.bin_center.x() - (right0 - bin_btn.height() / 2.0)), 2)
            self.assertEqual(row.btn_pair._pop_progress, 0.0)
        card.close()
        card.deleteLater()
        QCoreApplication.processEvents()


if __name__ == "__main__":
    unittest.main()
