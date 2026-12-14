"""
HubProcessSupervisor (Processo 1 — Daemon) + run_hub_process (Processo 2 — Hub UI).

Processo 1:
- Mantém `HubServiceBridge` (todos os widgets, flyouts, serviços e atalhos globais) + `AimedgetTrayIcon`.
- Sobe `HubIpcServer` num named pipe único.
- Lança o Processo 2 (`--hub-process`) sob demanda quando o Hub é aberto (ou na subida normal se não for `--minimized`).
- Quando o Hub fica fechado na bandeja por `HUB_IDLE_EXIT_MS` (60 s), o Processo 2 encerra sozinho e devolve
  ~140–160 MB de RAM ao Windows; ao clicar na bandeja/Configurar novamente, sobe de novo em ~0,7 s.

Processo 2 (`--hub-process`):
- Conecta via `RemoteServiceBridge` ao Processo 1, injeta-o em `service_bridge.set_service_bridge(...)` e cria
  `AimedgetHubWindow(defer_ui=False, create_tray=False)` sem duplicar tray, widgets ou hotkeys.
- Vigia o PID pai + desconexão do socket: se o Processo 1 encerrar, o Processo 2 sai imediatamente (0 órfãos).
"""

from __future__ import annotations

import ctypes
import logging
import os
import subprocess
import sys
import time
from typing import Any, Optional

from PySide6.QtCore import QCoreApplication, QEventLoop, QObject, QTimer
from PySide6.QtWidgets import QApplication, QSystemTrayIcon

from app.core.config_manager import config_manager
from app.hub.ipc.protocol import default_pipe_name
from app.hub.ipc.remote_bridge import RemoteServiceBridge
from app.hub.ipc.server import HubIpcServer

logger = logging.getLogger(__name__)

HUB_IDLE_EXIT_MS = 60_000    # após 60 s escondido na bandeja, Processo 2 encerra para devolver ~150 MB de RAM
PARENT_POLL_MS = 1_500       # verifica a cada 1,5 s se o Processo 1 (daemon) ainda está vivo


def _allow_foreground(pid: int):
    if sys.platform != "win32" or pid <= 0:
        return
    try:
        ctypes.windll.user32.AllowSetForegroundWindow(int(pid))
    except Exception:
        pass


def _is_pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    if sys.platform == "win32":
        SYNCHRONIZE = 0x00100000
        WAIT_TIMEOUT = 0x00000102
        k32 = ctypes.windll.kernel32
        handle = k32.OpenProcess(SYNCHRONIZE, False, int(pid))
        if not handle:
            return False
        try:
            return k32.WaitForSingleObject(handle, 0) == WAIT_TIMEOUT
        finally:
            k32.CloseHandle(handle)
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def build_hub_command(pipe_name: str, parent_pid: int) -> list[str]:
    """Linha de comando para lançar o Processo 2 (compatível com PyInstaller .exe e python -m app.main)."""
    if getattr(sys, "frozen", False):
        return [sys.executable, "--hub-process", "--ipc-pipe", pipe_name, "--parent-pid", str(parent_pid)]
    return [sys.executable, "-m", "app.main", "--hub-process", "--ipc-pipe", pipe_name, "--parent-pid", str(parent_pid)]


class HubProcessSupervisor(QObject):
    """Gerencia o ciclo de vida do Processo 2 (Hub UI) a partir do Processo 1 (Daemon)."""

    def __init__(self, bridge, tray_icon=None, pipe_name: Optional[str] = None, parent: Optional[QObject] = None):
        super().__init__(parent)
        self._bridge = bridge
        self._tray = tray_icon
        self._pipe_name = pipe_name or default_pipe_name()
        self.server = HubIpcServer(bridge, self._pipe_name, parent=self)
        self._proc: Optional[subprocess.Popen] = None
        self._queued_cmds: list[tuple[str, dict[str, Any]]] = []
        self._shutting_down = False

        self.server.client_connected.connect(self._on_client_connected)
        self.server.client_disconnected.connect(self._on_client_disconnected)
        self.server.quit_requested.connect(self._on_quit_requested)
        self.server.tray_theme_requested.connect(self._on_tray_theme)
        self.server.tray_retranslate_requested.connect(self._on_tray_retranslate)
        self.server.tray_message_requested.connect(self._on_tray_message)

        # Liga sinais do daemon que pedem para abrir o Hub numa página/modal específica
        bridge.manage_music_skins_requested.connect(self.show_music_skins)
        bridge.manage_weather_cities_requested.connect(self.show_weather_cities)
        bridge.configure_widget_requested.connect(self.show_widget_page)
        bridge.status_changed.connect(self._sync_tray_checkmarks)

    def start_server(self) -> bool:
        return self.server.start()

    def is_hub_running(self) -> bool:
        return self._proc is not None and self._proc.poll() is None

    def show_hub(self):
        self.send_or_launch("show")

    def show_widget_page(self, page_id: str):
        self.send_or_launch("show_widget_page", page_id=str(page_id))

    def show_music_skins(self):
        self.send_or_launch("show_music_skins")

    def show_weather_cities(self):
        self.send_or_launch("show_weather_cities")

    def on_tray_message_clicked(self):
        self.send_or_launch("tray_message_clicked")

    def send_or_launch(self, cmd: str, **payload: Any):
        if self._shutting_down:
            return
        if self.server.is_connected():
            target_pid = self.server.client_pid or (self._proc.pid if (self._proc and self._proc.poll() is None) else 0)
            if target_pid:
                _allow_foreground(target_pid)
            self.server.send_command(cmd, **payload)
            return
        self._queued_cmds.append((cmd, payload))
        if not self.is_hub_running():
            self._spawn_hub()

    def _spawn_hub(self):
        cmd = build_hub_command(self._pipe_name, os.getpid())
        try:
            env = dict(os.environ)
            cwd = None
            if not getattr(sys, "frozen", False):
                cwd = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
            self._proc = subprocess.Popen(cmd, env=env, cwd=cwd)
            _allow_foreground(self._proc.pid)
            logger.info("HubProcessSupervisor: Processo 2 do Hub lançado (pid=%s)", self._proc.pid)
        except Exception as e:
            logger.error("HubProcessSupervisor: falha ao lançar Processo 2 do Hub: %s", e)
            self._proc = None

    def _on_client_connected(self):
        target_pid = self.server.client_pid or (self._proc.pid if (self._proc and self._proc.poll() is None) else 0)
        if target_pid:
            _allow_foreground(target_pid)
        queued = list(self._queued_cmds)
        self._queued_cmds.clear()
        for cmd, payload in queued:
            self.server.send_command(cmd, **payload)

    def _on_client_disconnected(self):
        if self._proc is not None and self._proc.poll() is not None:
            self._proc = None

    def _on_quit_requested(self):
        from app.core.quit_motion import leave_then

        def _exit():
            self.shutdown()
            QApplication.exit(0)

        leave_then(_exit)   # os widgets voltam para a barra de tarefas antes de o app sair

    def _on_tray_theme(self, theme):
        if self._tray is not None:
            from app.hub.hub_icon import create_aimedget_icon, set_icon_accent
            from app.hub.theme import icon_accent, resolve_theme
            pref = config_manager.get_hub_theme("system")
            acc = icon_accent(resolve_theme(pref, None), config_manager.get_hub_accent())
            set_icon_accent(acc)
            self._tray.setIcon(create_aimedget_icon(32))
            self._tray.update_theme(theme)

    def _on_tray_retranslate(self):
        from app.core.i18n import i18n
        i18n.set_language(config_manager.get_language())
        if self._tray is not None:
            self._tray.retranslate_ui()

    def _on_tray_message(self, title: str, msg: str, duration_ms: int):
        if self._tray is not None:
            try:
                self._tray.showMessage(title, msg, QSystemTrayIcon.MessageIcon.Information, duration_ms)
            except Exception:
                pass

    def _sync_tray_checkmarks(self, widget_id: str, active: bool):
        if self._tray is None:
            return
        mapping = {
            "music_vinyl": "act_music",
            "keys_osd": "act_keys",
            "vol_mixer": "act_vol",
        }
        act_name = mapping.get(widget_id)
        act = getattr(self._tray, act_name, None) if act_name else None
        if act is not None and act.isChecked() != bool(active):
            act.blockSignals(True)
            act.setChecked(bool(active))
            act.blockSignals(False)

    def shutdown(self):
        if self._shutting_down:
            return
        self._shutting_down = True
        self._queued_cmds.clear()
        if self.server.is_connected():
            self.server.send_command("quit")
            self.server.flush_client(200)
        proc = self._proc
        self._proc = None
        if proc is not None and proc.poll() is None:
            # Bombeia o event loop em fatias curtas enquanto espera o Processo 2 encerrar limpo:
            # evita travar uma RPC em voo do Processo 2 e garante que o `atexit` do filho rode (0 falsos crashes).
            deadline = time.perf_counter() + 2.5
            while proc.poll() is None and time.perf_counter() < deadline:
                QCoreApplication.processEvents(QEventLoop.ProcessEventsFlag.ExcludeUserInputEvents, 20)
                time.sleep(0.015)
            if proc.poll() is None:
                try:
                    proc.terminate()
                    proc.wait(timeout=0.8)
                except Exception:
                    pass
        self.server.close()


# --- Processo 2: Entrypoint do Hub UI ---

def _parse_arg(argv: list[str], flag: str, default: str = "") -> str:
    try:
        idx = argv.index(flag)
        if idx + 1 < len(argv):
            return argv[idx + 1]
    except ValueError:
        pass
    return default


def run_hub_process(app: QApplication, argv: list[str]) -> int:
    """Roda a janela AimedgetHubWindow isolada no Processo 2 conectada ao Processo 1 via IPC."""
    pipe_name = _parse_arg(argv, "--ipc-pipe")
    parent_pid = int(_parse_arg(argv, "--parent-pid", "0") or "0")
    if not pipe_name:
        logger.error("--hub-process exige --ipc-pipe")
        return 2

    from app.core.typography import get_ui_font, init_app_font
    from app.hub.hub_icon import create_aimedget_icon, set_icon_accent
    from app.hub.service_bridge import set_service_bridge
    from app.hub.theme import icon_accent, resolve_theme

    init_app_font()
    app.setFont(get_ui_font(16))

    remote = RemoteServiceBridge(pipe_name)
    if not remote.connect_to_daemon(timeout_ms=6000):
        return 1
    set_service_bridge(remote)

    # Sincroniza idioma e cor do ícone com a config recém-hidratada do daemon
    from app.core.i18n import i18n
    i18n.set_language(config_manager.get_language())
    pref = config_manager.get_hub_theme("system")
    set_icon_accent(icon_accent(resolve_theme(pref, None), config_manager.get_hub_accent()))
    app.setWindowIcon(create_aimedget_icon())

    from app.hub.hub_window import AimedgetHubWindow
    hub_window = AimedgetHubWindow(defer_ui=False, create_tray=False)

    # Timer ocioso: após 60 s escondido na bandeja, Processo 2 encerra e devolve ~150 MB de RAM ao Windows
    idle_exit = QTimer(hub_window)
    idle_exit.setSingleShot(True)
    idle_exit.setInterval(HUB_IDLE_EXIT_MS)
    idle_exit.timeout.connect(lambda: (remote.flush_config(), QApplication.exit(0)))

    orig_hide = hub_window.hideEvent
    orig_show = hub_window.showEvent

    def _wrapped_hide(ev):
        orig_hide(ev)
        if not hub_window._quitting and config_manager.is_keep_in_tray_enabled():
            remote.notify_hub_hidden(True)
            idle_exit.start()

    def _wrapped_show(ev):
        idle_exit.stop()
        remote.notify_hub_hidden(False)
        orig_show(ev)

    hub_window.hideEvent = _wrapped_hide
    hub_window.showEvent = _wrapped_show

    def _on_command(cmd: str, payload: dict[str, Any]):
        idle_exit.stop()
        if cmd == "show":
            hub_window.show_and_activate()
        elif cmd == "show_widget_page":
            hub_window.show_widget_page(str(payload.get("page_id", "")))
        elif cmd == "show_music_skins":
            hub_window.show_music_skins()
        elif cmd == "show_weather_cities":
            hub_window.show_weather_cities()
        elif cmd == "tray_message_clicked":
            hub_window._on_tray_message_clicked()
        elif cmd == "quit":
            hub_window._quitting = True
            remote.flush_config()
            QApplication.exit(0)

    remote.command_received.connect(_on_command)
    remote.disconnected.connect(lambda: QApplication.exit(0))

    # Vigia o PID do Processo 1 para nunca deixar um Hub órfão caso o daemon morra
    if parent_pid > 0:
        parent_watch = QTimer(hub_window)
        parent_watch.setInterval(PARENT_POLL_MS)
        parent_watch.timeout.connect(lambda: (not _is_pid_alive(parent_pid)) and QApplication.exit(0))
        parent_watch.start()

    app.aboutToQuit.connect(lambda: (remote.flush_config(), remote.close()))
    return app.exec()
