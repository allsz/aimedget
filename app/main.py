import os
import sys

def _app_user_model_id() -> str:
    """Identidade fixa do app na barra de tarefas.
    - Release (.exe): "Aimedget.Hub" (mesmo ID do atalho no Menu Iniciar em installer/Aimedget.iss).
    - Desenvolvimento (python app/main.py): "Aimedget.Hub.Dev", separado do atalho instalado para que
      o Windows exiba o ícone DEV da janela em vez do ícone do python.exe ou do Aimedget instalado.
    """
    return "Aimedget.Hub" if getattr(sys, "frozen", False) else "Aimedget.Hub.Dev"


# Define o App ID para a barra de tarefas antes de criar o QApplication
if sys.platform == "win32":
    try:
        import ctypes
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(_app_user_model_id())
    except Exception:
        pass

# Garante que a raiz do projeto esteja no sys.path mesmo executando `python app/main.py` diretamente
PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

from app.core import startup_trace   # só biblioteca padrão: pode (e deve) vir antes dos imports pesados

startup_trace.mark("python_start")

from PySide6.QtWidgets import QApplication
from app.core.console import make_console_safe
from app.core.crash_reporter import install_crash_reporter
from app.core.single_instance import SingleInstance

startup_trace.mark("qt_imported")


def main():
    make_console_safe()   # primeiro: um print com título de música em japonês/emoji não pode matar uma thread
    install_crash_reporter()
    app = QApplication(sys.argv)
    startup_trace.mark("qapplication")

    # Processo 2 dedicado ao Hub UI (isolado em seu próprio núcleo da CPU, sem competir com os widgets)
    if "--hub-process" in sys.argv:
        from app.hub.ipc.supervisor import run_hub_process
        sys.exit(run_hub_process(app, sys.argv))

    # Se chamado com --minimized ou --tray (ex: arranque do Windows), mantém o Hub na bandeja
    start_minimized = (
        "--minimized" in sys.argv
        or "--tray" in sys.argv
        or "-m" in sys.argv
    )

    # Instância única: se o Aimedget já está aberto, só pede para ele mostrar o Hub e encerra. Vem ANTES de fontes, ícones
    # e do resto dos módulos do app: a segunda cópia não paga nada disso.
    instance = SingleInstance(app)
    if instance.notify_running(show=not start_minimized):
        return
    instance.listen()

    # O resto dos módulos do app só é importado agora (a cópia que encerra acima nunca os carrega)
    from app.core.typography import init_app_font, get_ui_font
    from app.hub.hub_icon import create_aimedget_icon
    from app.hub.service_bridge import get_service_bridge
    startup_trace.mark("app_imported")

    init_app_font()
    app.setFont(get_ui_font(16))
    app.setWindowIcon(create_aimedget_icon())

    from app.core import screen_debug   # AIMEDGET_SCREEN_DEBUG=1 (ou =observe): registro de trocas de monitor
    screen_debug.install()

    # Temas que vêm com o app vão para a pasta de temas do usuário (uma vez; antes dos flyouts lerem os temas)
    from app.core.bundled_themes import seed_bundled_themes
    seed_bundled_themes()

    # Inicializa todos os serviços integrados (Música, Lock Keys e Mixer)
    bridge = get_service_bridge()
    startup_trace.mark("bridge_created")
    # Os widgets que abrem agora esperam invisíveis e entram juntos quando o app já desenha liso (startup_reveal.py)
    from app.core.startup_reveal import startup_reveal
    startup_reveal().begin()
    bridge.start_all()
    startup_trace.mark("widgets_started")

    if os.environ.get("AIMEDGET_SINGLE_PROCESS") == "1":
        # Modo legado 1-processo (fallback de diagnóstico)
        from app.hub.hub_window import AimedgetHubWindow
        app.aboutToQuit.connect(bridge.cleanup_all)
        hub_window = AimedgetHubWindow(defer_ui=start_minimized)
        bridge.manage_music_skins_requested.connect(hub_window.show_music_skins)
        bridge.manage_weather_cities_requested.connect(hub_window.show_weather_cities)
        bridge.configure_widget_requested.connect(hub_window.show_widget_page)
        instance.show_requested.connect(hub_window.show_and_activate)
        if start_minimized:
            from app.core.idle_gate import IdleGate
            hub_window._idle_gate = IdleGate(hub_window.prebuild_ui, parent=hub_window)
            hub_window._idle_gate.start()
        else:
            hub_window.show_and_activate()
    else:
        # Arquitetura 2-processos: Processo 1 (este) roda os widgets, serviços, hotkeys e a bandeja;
        # Processo 2 (`--hub-process`) roda a janela do Hub isolada em outro núcleo da CPU.
        from app.core.config_manager import config_manager
        from app.hub.hub_icon import set_icon_accent
        from app.hub.ipc.supervisor import HubProcessSupervisor
        from app.hub.theme import icon_accent, resolve_theme
        from app.hub.tray_manager import AimedgetTrayIcon

        theme_pref = config_manager.get_hub_theme("system")
        cur_theme = resolve_theme(theme_pref)
        set_icon_accent(icon_accent(resolve_theme(theme_pref, None), config_manager.get_hub_accent()))

        # Mantém o processo daemon vivo mesmo sem nenhuma janela aberta (só bandeja + widgets)
        app.setQuitOnLastWindowClosed(False)

        supervisor_holder = {}

        def _quit_all():
            def _exit():
                sup = supervisor_holder.get("sup")
                if sup is not None:
                    sup.shutdown()
                QApplication.exit(0)

            from app.core.quit_motion import leave_then
            leave_then(_exit)   # os widgets voltam para a barra de tarefas antes de o app sair

        tray_icon = AimedgetTrayIcon(
            on_open_hub=lambda: supervisor_holder["sup"].show_hub(),
            on_quit=_quit_all,
            parent=app,
        )
        tray_icon.update_theme(cur_theme)
        tray_icon.retranslate_ui()
        tray_icon.show()

        supervisor = HubProcessSupervisor(bridge, tray_icon=tray_icon, parent=app)
        supervisor_holder["sup"] = supervisor
        supervisor.start_server()
        tray_icon.messageClicked.connect(supervisor.on_tray_message_clicked)
        instance.show_requested.connect(supervisor.show_hub)

        # Modo "Sistema" no Processo 1: widgets + bandeja acompanham claro/escuro do Windows mesmo com o Hub fechado!
        hints = QApplication.styleHints()
        if hasattr(hints, "colorSchemeChanged"):
            def _on_sys_scheme(_scheme=None):
                if config_manager.get_hub_theme("system") == "system":
                    resolved = resolve_theme("system")
                    tray_icon.update_theme(resolved)
                    bridge.on_theme_changed(resolved)
                bridge.on_windows_mode_changed()
            hints.colorSchemeChanged.connect(_on_sys_scheme)

        app.aboutToQuit.connect(lambda: (supervisor.shutdown(), bridge.cleanup_all()))
        if not start_minimized:
            supervisor.show_hub()

    startup_trace.mark("ready")
    startup_trace.finish("minimized" if start_minimized else "normal")
    startup_reveal().release_when_settled()
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
