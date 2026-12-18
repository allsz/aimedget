"""
Janela Principal do Hub do Aimedget.
Design refinado com integração nativa ao Windows 11 DWM:
- A barra de título nativa se funde perfeitamente com a cor de fundo do app (claro ou escuro).
- Ícones do sistema operacional em resolução nativa perfeita (Windows Segoe Fluent Icons), idênticos aos do Discord/1Password.
- Cantos arredondados nativos do Windows 11 (DWMWCP_ROUND) preservados sem serrilhado.
- Suporte total aos Snap Layouts e atalhos de janela (Win + Setas).
"""

import sys
import time
from PySide6.QtCore import QEasingCurve, QPoint, QRect, Qt, QTimer
from PySide6.QtGui import QCloseEvent, QColor, QPainter, QPalette
from PySide6.QtWidgets import (
    QApplication,
    QHBoxLayout,
    QMainWindow,
    QStackedWidget,
    QSystemTrayIcon,
    QWidget,
)

from app.core.clock_animation import ClockAnimation
from app.core.config_manager import config_manager
from app.core.i18n import t
from app.core.theme_crossfade import SplitFold, mode_crossfade
from app.core.widget_animator import animations_enabled
from app.core.version import __version__
from app.hub.components.message_dialog import confirm
from app.hub.dwm_helper import apply_windows_dwm_titlebar, mix_hex, set_dark_frame, set_titlebar_colors
from app.hub.hub_icon import create_aimedget_icon, create_aimedget_clean_icon, set_icon_accent
from app.hub.service_bridge import get_service_bridge
from app.hub.theme import HUB_BASE_STYLESHEET, HubTheme, get_hub_stylesheet, icon_accent, resolve_theme
from app.hub.tray_manager import AimedgetTrayIcon


# Trocar a cor do Hub inteiro leva ~70 ms de interface congelada. Aplicar isso a cada passo do arrasto derrubava o
# slider (e a onda) para 30-40 quadros por segundo. Por padrão a cor só é aplicada (e pintada) ao SOLTAR; o botão do
# seletor já mostra a cor escolhida durante o arrasto. True volta ao comportamento antigo (ao vivo, com travadas).
LIVE_APPLY_WHILE_DRAGGING = False

# Partida minimizada (arranque do Windows): o Hub não é montado na hora. Sobem só a bandeja, os serviços e os atalhos;
# as páginas são montadas na 1ª vez que o Hub abre OU, antes disso, quando a CPU do sistema se acalma (app/core/idle_gate.py). Assim
# o app fica pronto antes e a abertura do Hub pela bandeja continua instantânea.
PREBUILD_STEP_GAP_MS = 150   # respiro entre importar as páginas e montá-las

# Páginas escondidas recebem o tema depois da dissolvência da troca (300 ms) e uma de cada vez, com respiro: cada uma
# custa ~15-30 ms de estilo; todas juntas travavam o Hub e os widgets na tela por ~150 ms.
STYLE_CATCHUP_DELAY_MS = 700
STYLE_CATCHUP_STEP_MS = 60
WHATS_NEW_DELAY_MS = 450      # o modal de novidades entra depois do fade-in do Hub (170 ms) assentar


class _HubShell(QWidget):
    """
    O miolo do Hub, que pinta o próprio fundo (a cor `bg` do tema). Antes ele vinha da folha da janela; ela agora é fixa
    (trocá-la refazia o estilo de todas as páginas), e as fotos do miolo (dissolvência, troca de destaque) precisam dele.
    """

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("HubShell")
        self._bg = QColor()

    def set_background(self, color: QColor):
        if color != self._bg:
            self._bg = QColor(color)
            self.update()

    def paintEvent(self, event):
        if self._bg.isValid():
            QPainter(self).fillRect(event.rect(), self._bg)


class AimedgetHubWindow(QMainWindow):
    """Janela Shell principal do Aimedget Hub."""

    def __init__(self, parent=None, defer_ui: bool = False, create_tray: bool = True):
        """`defer_ui=True`: não monta sidebar e páginas agora (ver app/core/idle_gate.py); `_ensure_ui()` monta.
        `create_tray=False`: usado no Processo 2 (`--hub-process`), onde a bandeja vive no Processo 1 (daemon)."""
        super().__init__(parent)
        self._ui_built = False
        self.setWindowTitle("Aimedget")   # aparece no preview da taskbar; na janela fica invisível (texto da barra pintado com a cor do fundo, ver _apply_theme)
        # Ícone sem fundo (transparente) para o cabeçalho e barra da janela do app
        self.setWindowIcon(create_aimedget_clean_icon(64))
        # Restaurar geometria salva ou aplicar tamanho padrão
        saved_geo = config_manager.get_hub_geometry()
        if saved_geo:
            x, y, w, h = saved_geo
            self.setGeometry(x, y, max(w, 850), max(h, 540))
            self._ensure_on_screen()
        else:
            self.resize(1020, 680)
        self.setMinimumSize(850, 540)

        # Carregar preferência salva
        self._theme_preference = config_manager.get_hub_theme("system")
        self._current_theme: HubTheme = resolve_theme(self._theme_preference)
        self._current_theme_before_mode: HubTheme = self._current_theme
        self._titlebar_hex: str | None = None   # cor que a barra nativa mostra agora (a troca de modo parte dela)

        self._pending_accent = config_manager.get_hub_accent()
        self._icon_accent = icon_accent(self._current_theme, self._pending_accent)
        self._icons_pending = False
        self._gesture_dragged = False   # o gesto atual no seletor foi um ARRASTO (ao vivo, sem a animação de pintura)
        self._accent_timer = QTimer(self)
        self._accent_timer.setSingleShot(True)
        self._accent_timer.setInterval(30)
        self._accent_timer.timeout.connect(self._flush_accent)

        # Fade-in sutil ao exibir/restaurar o Hub: esconde o 1º frame branco do Win32/DWM
        self._reveal_anim = ClockAnimation(self)
        self._reveal_anim.setDuration(170)
        self._reveal_anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._reveal_anim.valueChanged.connect(lambda v: self.setWindowOpacity(float(v)))
        self._reveal_timer = QTimer(self)
        self._reveal_timer.setSingleShot(True)
        self._reveal_timer.setInterval(16)
        self._reveal_timer.timeout.connect(self._start_reveal_anim)

        # Inicializar Tray Icon (no modo 2 processos a bandeja vive no Processo 1 / daemon)
        self._quitting = False
        self._offered_update = None      # versão nova encontrada, à espera da resposta do usuário
        self._offering_update = False
        if create_tray:
            self.tray_icon = AimedgetTrayIcon(on_open_hub=self.show_and_activate, on_quit=self.quit_app, parent=self)
            self.tray_icon.show()
            self.tray_icon.messageClicked.connect(self._on_tray_message_clicked)
        else:
            self.tray_icon = None

        if defer_ui:
            # Só a bandeja já precisa do tema e do idioma
            if self.tray_icon is not None:
                self.tray_icon.update_theme(self._current_theme)
                self.tray_icon.retranslate_ui()
        else:
            self._ensure_ui()

        # Modo "Sistema": acompanha o Windows ao vivo (claro/escuro), não só ao abrir o app
        hints = QApplication.styleHints()
        if hasattr(hints, "colorSchemeChanged"):
            hints.colorSchemeChanged.connect(self._on_system_color_scheme_changed)

        # Verificação discreta de atualizações em segundo plano após 5 segundos
        QTimer.singleShot(5000, self._check_background_update)

        # "Novidades": decide uma vez por execução, na primeira vez que o Hub aparece
        self._whats_new = None
        self._whats_new_checked = False

    def _ensure_ui(self):
        """Monta sidebar e páginas (uma vez). Chamado antes de qualquer coisa que precise delas."""
        if self._ui_built:
            return
        self._ui_built = True
        from app.core import startup_trace
        from app.hub.components.accent_wipe import AccentWipe
        t0 = time.perf_counter()
        # Aplicar a folha fixa da janela ANTES de criar os filhos evita um repolish de ~300 ms em cascata
        if self.styleSheet() != HUB_BASE_STYLESHEET:
            self.setStyleSheet(HUB_BASE_STYLESHEET)
        self._build_ui()
        self._accent_wipe = AccentWipe(self.shell)
        self._apply_theme(self._current_theme)
        self.retranslate_ui()
        self._apply_asymmetric_windows_icons()
        startup_trace.amend("hub_ui_cost", (time.perf_counter() - t0) * 1000)

    def prebuild_ui(self):
        """Monta o Hub escondido, em duas etapas com respiro entre elas (imports, depois as páginas), para a primeira
        abertura pela bandeja não esperar sem congelar de uma vez os widgets que já estão na tela."""
        if self._quitting or self._ui_built:
            return
        self._import_pages()
        QTimer.singleShot(PREBUILD_STEP_GAP_MS, lambda: None if self._quitting else self._ensure_ui())

    @staticmethod
    def _import_pages():
        """Carrega os módulos da casca do Hub e da página inicial; as demais páginas sobem sob demanda na 1ª visita."""
        from app.hub.components import dot_field, page_transition, sidebar   # noqa: F401
        from app.hub import overview_page   # noqa: F401

    def _apply_asymmetric_windows_icons(self):
        """
        Garante assimetria visual no Windows:
        - ICON_SMALL (Barra de título da janela) -> Ícone limpo sem fundo (transparente)
        - ICON_BIG (Alt+Tab / Task Switcher)     -> Ícone limpo sem fundo (transparente)
        - Barra de Tarefas e Executável (.exe)   -> Ícone oficial com fundo branco (AppUserModelID e PE Resource);
          em desenvolvimento (Aimedget.Hub.Dev), usa o HICON da janela com o selo vermelho DEV.
        """
        if sys.platform != "win32":
            return
        try:
            import ctypes
            from ctypes import wintypes

            hwnd = int(self.winId())
            WM_SETICON = 0x0080
            ICON_SMALL = 0
            ICON_BIG = 1
            GCLP_HICON = -14
            GCLP_HICONSM = -34

            clean_small_img = create_aimedget_clean_icon(32).pixmap(32, 32).toImage()
            hicon_small = int(clean_small_img.toHICON())

            clean_big_img = create_aimedget_clean_icon(64).pixmap(64, 64).toImage()
            hicon_big = int(clean_big_img.toHICON())

            user32 = ctypes.windll.user32
            send_msg = user32.SendMessageW
            send_msg.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
            send_msg.restype = wintypes.LPARAM

            send_msg(hwnd, WM_SETICON, ICON_SMALL, hicon_small)
            send_msg(hwnd, WM_SETICON, ICON_BIG, hicon_big)

            # Atualiza também os ícones da classe da janela para que a barra de tarefas em modo DEV
            # (sem atalho no Menu Iniciar para Aimedget.Hub.Dev) não volte para o ícone do python.exe.
            set_class_long = getattr(user32, "SetClassLongPtrW", user32.SetClassLongW)
            set_class_long.argtypes = [wintypes.HWND, ctypes.c_int, wintypes.LPARAM]
            set_class_long.restype = wintypes.LPARAM
            set_class_long(hwnd, GCLP_HICONSM, hicon_small)
            set_class_long(hwnd, GCLP_HICON, hicon_big)

            # Libera os HICONs antigos criados por nós (evita vazamento de handles GDI)
            old_hicons = getattr(self, "_win_hicons", ())
            self._win_hicons = (hicon_small, hicon_big)
            if old_hicons:
                destroy_icon = user32.DestroyIcon
                destroy_icon.argtypes = [wintypes.HICON]
                destroy_icon.restype = wintypes.BOOL
                for old in old_hicons:
                    if old and old not in self._win_hicons:
                        destroy_icon(old)
        except Exception:
            pass

    def _check_background_update(self):
        """
        Consulta o GitHub Releases em segundo plano, sem travar a UI. Só se o usuário deixou ligado (Geral >
        Atualizações) e no máximo uma vez por dia. Uma consulta que falhou (sem internet) não conta: tenta na próxima
        abertura.
        """
        from app.services.updater_service import is_check_due, updater_service
        if not config_manager.is_auto_update_check_enabled():
            return
        if not is_check_due(config_manager.get_last_update_check(), time.time()):
            return
        updater_service.check_for_updates(
            on_update_found=self._on_background_update_found,
            on_up_to_date=lambda _version: config_manager.set_last_update_check(time.time()),
        )

    def _on_background_update_found(self, info):
        """
        Versão nova: pergunta se o usuário quer atualizar. Com o Hub aberto, pergunta na hora; com ele na bandeja,
        avisa por um balão e a pergunta aparece ao clicar nele (nada salta na tela sem o usuário estar olhando).
        """
        config_manager.set_last_update_check(time.time())
        if info.latest_version == config_manager.get_declined_update_version():
            return   # já respondeu "agora não" para esta versão: não insiste (a consulta manual ainda mostra)
        self._offered_update = info
        if self.isVisible() and not self.isMinimized():
            self._offer_update()
            return
        if hasattr(self, "tray_icon") and self.tray_icon:
            try:
                self.tray_icon.showMessage(
                    t("update_toast_title"),
                    t("update_toast_text").format(version=info.latest_version),
                    QSystemTrayIcon.MessageIcon.Information,
                    8000,
                )
            except Exception:
                pass
        else:
            bridge = get_service_bridge()
            if hasattr(bridge, "show_tray_message"):
                bridge.show_tray_message(
                    t("update_toast_title"),
                    t("update_toast_text").format(version=info.latest_version),
                    8000,
                )

    def _offer_update(self):
        """Pergunta se quer atualizar para a versão encontrada. Sim abre Geral e começa; Agora não lembra a versão."""
        info = getattr(self, "_offered_update", None)
        if info is None or self._offering_update:
            return
        self._offering_update = True
        try:
            wants = confirm(
                self, self._current_theme, t("update_prompt_title"),
                t("update_prompt_text").format(version=info.latest_version, current=__version__),
                yes=t("update_prompt_yes"), no=t("update_prompt_no"),
            )
        finally:
            self._offering_update = False
        self._offered_update = None
        if wants:
            self._ensure_ui()
            self.sidebar.select_page("gen")
            self.page_gen.start_update(info)
        else:
            config_manager.set_declined_update_version(info.latest_version)

    def _on_tray_message_clicked(self):
        if getattr(self, "_offered_update", None) is not None:
            self.show_and_activate()
            self._offer_update()

    def _bring_to_front(self):
        """Garante restauração, foco e Z-order no Windows (inclusive após fechar um QMenu de widget flutuante)."""
        if not self.isVisible():
            return
        if self.isMinimized():
            self.setWindowState((self.windowState() & ~Qt.WindowState.WindowMinimized) | Qt.WindowState.WindowActive)
        self.raise_()
        self.activateWindow()
        if sys.platform == "win32":
            try:
                import ctypes
                hwnd = int(self.winId())
                user32 = ctypes.windll.user32
                if user32.IsIconic(hwnd):
                    user32.ShowWindow(hwnd, 9)   # SW_RESTORE
                user32.SetForegroundWindow(hwnd)
            except Exception:
                pass

    def _start_reveal_anim(self):
        """Inicia o fade-in suave após o primeiro frame pintado (evitando o flash branco do Win32/DWM)."""
        if not self.isVisible():
            self.setWindowOpacity(1.0)
            return
        if not animations_enabled():
            self.setWindowOpacity(1.0)
            return
        self._reveal_anim.stop()
        self._reveal_anim.setStartValue(self.windowOpacity())
        self._reveal_anim.setEndValue(1.0)
        self._reveal_anim.start()

    def show_and_activate(self):
        """Traz a janela do Hub para o primeiro plano com fade-in suave (sem flash branco do Windows)."""
        self._ensure_ui()
        needs_reveal = (not self.isVisible()) or self.isMinimized()
        self._reveal_timer.stop()
        self._reveal_anim.stop()
        if needs_reveal:
            self.setWindowOpacity(0.0)
            if not self.isMaximized() and not self.isMinimized():
                self._ensure_on_screen()   # um monitor pode ter saído enquanto o Hub estava escondido
        if self.isMinimized():
            self.setWindowState((self.windowState() & ~Qt.WindowState.WindowMinimized) | Qt.WindowState.WindowActive)
        self.show()
        self._bring_to_front()
        self._apply_asymmetric_windows_icons()
        # Quando disparado de dentro de um QMenu.exec() de widget flutuante, o fechamento do popup pode devolver
        # o foco ao widget logo após `triggered`: reforça a ativação no próximo tick do loop de eventos.
        QTimer.singleShot(0, self._bring_to_front)
        if needs_reveal:
            self._reveal_timer.start()
        elif self.windowOpacity() < 1.0:
            self.setWindowOpacity(1.0)

    def _ensure_on_screen(self):
        """Traz o Hub de volta a uma tela existente se a posição salva ficou fora de todas (ver hub_placement)."""
        from app.hub.hub_placement import current_screens, fit_to_screens
        g = self.geometry()
        rect = (g.x(), g.y(), g.width(), g.height())
        screens, primary = current_screens()
        fitted = fit_to_screens(rect, screens, primary)
        if fitted != rect:
            self.setGeometry(*fitted)

    def show_music_skins(self):
        """Abre o Hub direto na seção de skins da página do Music Player."""
        self._ensure_ui()
        self.sidebar.select_page("music")
        self.show_and_activate()
        self.page_music.focus_skins()

    def show_weather_cities(self):
        """Abre o Hub direto na seção de cidades da página do Clima (pelo menu do cartão)."""
        self._ensure_ui()
        self.sidebar.select_page("weather")
        self.show_and_activate()
        self.page_weather.focus_cities()

    def show_widget_page(self, page_id: str):
        """Abre o Hub na página de configuração de um widget ("Configurar" no menu do widget)."""
        self._ensure_ui()
        self.sidebar.select_page(page_id)
        self.show_and_activate()

    def showEvent(self, event):
        self._ensure_ui()   # quem chama show() direto (sem show_and_activate) também recebe o Hub montado
        super().showEvent(event)
        self._apply_asymmetric_windows_icons()
        self._maybe_show_whats_new()
        # Depois do fade-in, monta as miniaturas da página Música em segundo plano (a 1ª visita não trava mais).
        from app.widgets.music.skins.specs import warm_previews
        warm_previews()

    # --- Novidades ---------------------------------------------------------------------------------------------

    def _maybe_show_whats_new(self):
        """Primeira exibição do Hub nesta execução: abre o modal se a versão instalada trouxe novidades ainda não
        vistas (nunca numa instalação nova). Espera o fade-in do Hub terminar antes de entrar."""
        if self._whats_new_checked:
            return
        self._whats_new_checked = True
        from app.hub.whats_new_notes import take_pending
        release = take_pending(config_manager)
        if release is not None:
            QTimer.singleShot(WHATS_NEW_DELAY_MS, lambda: self.open_whats_new(release))

    def open_whats_new(self, release=None):
        """Abre o modal de novidades (botão "Novidades" em Geral, ou sozinho depois de uma atualização)."""
        if self._quitting:
            return
        from app.hub.components.whats_new_modal import WhatsNewModal
        from app.hub.whats_new_notes import latest_release
        release = release or latest_release()
        if release is None:
            return
        if self._whats_new is not None and self._whats_new.is_open():
            return
        self._ensure_ui()
        modal = WhatsNewModal(self, release, self._current_theme)
        self._whats_new = modal
        modal.closed.connect(lambda m=modal: self._on_whats_new_closed(m))
        modal.open_animated()

    def _on_whats_new_closed(self, modal):
        if self._whats_new is modal:
            self._whats_new = None

    def quit_app(self):
        """
        Encerra o Aimedget de verdade: Hub, widgets, flyouts e serviços, numa etapa só (Encerrar da bandeja, ou o X
        com "Manter na bandeja" desligado).

        Usa QApplication.exit() e não quit(): no Qt 6 o quit() PEDE para fechar todas as janelas e desiste se alguma
        recusar. O Hub recusa (com "Manter na bandeja" ele só se esconde), então o Encerrar às vezes era cancelado e
        o app ficava rodando com os widgets na tela até um segundo Encerrar.
        """
        if self._quitting:
            return
        self._quitting = True
        if self.isVisible() and not self.isMaximized() and not self.isMinimized():
            geo = self.geometry()
            config_manager.save_hub_geometry(geo.x(), geo.y(), geo.width(), geo.height())
        bridge = get_service_bridge()
        if self.tray_icon is None and hasattr(bridge, "quit_daemon"):
            bridge.quit_daemon()
        from app.core.quit_motion import leave_then
        # Com os widgets neste processo (modo de 1 processo), eles voltam para a barra antes; no processo do Hub não
        # há widgets e sai na hora. aboutToQuit continua disparando: os serviços são encerrados por cleanup_all.
        leave_then(lambda: QApplication.exit(0))

    def closeEvent(self, event: QCloseEvent):
        """X da janela: com "Manter na bandeja" só esconde o Hub; sem ele, encerra o app inteiro (widgets juntos)."""
        if self._quitting:
            event.accept()
            return
        if not self.isMaximized() and not self.isMinimized():
            geo = self.geometry()
            config_manager.save_hub_geometry(geo.x(), geo.y(), geo.width(), geo.height())

        if config_manager.is_keep_in_tray_enabled():
            event.ignore()
            self.hide()
        else:
            # Fechar só a janela deixaria os widgets vivos sem Hub e sem ícone útil: encerra tudo
            event.accept()
            QTimer.singleShot(0, self.quit_app)

    def hideEvent(self, event):
        """Garante que a geometria seja salva mesmo ao ocultar a janela."""
        self._reveal_timer.stop()
        self._reveal_anim.stop()
        if not self.isMaximized() and not self.isMinimized():
            geo = self.geometry()
            config_manager.save_hub_geometry(geo.x(), geo.y(), geo.width(), geo.height())
        super().hideEvent(event)

    def _build_ui(self):
        # Importados aqui (e não no topo): na partida minimizada o Hub só é montado depois, e só a página inicial
        # (`OverviewPage`) sobe na abertura; as outras 9 são construídas sob demanda na 1ª visita ou acesso.
        from app.hub.components.dot_field import DotField
        from app.hub.components.page_transition import PageTransition
        from app.hub.components.sidebar import HubSidebar

        self.shell = _HubShell(self)
        self.setCentralWidget(self.shell)

        main_layout = QHBoxLayout(self.shell)
        main_layout.setContentsMargins(0, 0, 0, 0)
        main_layout.setSpacing(0)

        # Barra lateral
        self.sidebar = HubSidebar(theme=self._current_theme, parent=self.shell)
        self.sidebar.page_changed.connect(self._on_navigation)
        main_layout.addWidget(self.sidebar)

        # Stack de páginas (populado sob demanda; `ov` é a única montada na abertura)
        self.stack = QStackedWidget(self.shell)
        main_layout.addWidget(self.stack, stretch=1)
        self._page_transition = PageTransition(self.stack)

        # Fundo vivo do tema Outono, atrás de tudo (oculto nos outros temas)
        self.dot_field = DotField(self.shell, self.sidebar, self.stack)

        self._page_map = {
            "ov": 0,
            "music": 1,
            "keys": 2,
            "vol": 3,
            "timer": 4,
            "weather": 5,
            "performance": 6,
            "storage": 7,
            "battery": 8,
            "file_tray": 9,
            "gen": 10,
        }
        self._pages_by_key: dict[str, QWidget] = {}
        self._page_factories = {
            "ov": self._make_overview_page,
            "music": self._make_music_page,
            "keys": self._make_keys_page,
            "vol": self._make_vol_page,
            "timer": self._make_timer_page,
            "weather": self._make_weather_page,
            "performance": self._make_performance_page,
            "storage": self._make_storage_page,
            "battery": self._make_battery_page,
            "file_tray": self._make_file_tray_page,
            "gen": self._make_gen_page,
        }

        # Monta apenas a página inicial visível na abertura
        self._ensure_page("ov")

        # Inicializar contadores na sidebar
        # Aba Widget: exibe dinamicamente o total de skins marcadas como ativas
        # Demais abas: ocultar badges estáticos ou redundantes (count=0) para eliminar ruído visual
        active_widget_skins = config_manager.get_active_widget_skins()
        self.sidebar.set_badge_count("ov", 0)
        self.sidebar.set_badge_count("music", len(active_widget_skins))
        self.sidebar.set_badge_count("keys", 0)
        self.sidebar.set_badge_count("vol", 0)
        self.sidebar.set_badge_count("timer", 0)
        self.sidebar.set_badge_count("weather", 0)
        self.sidebar.set_badge_count("performance", 0)
        self.sidebar.set_badge_count("storage", 0)
        self.sidebar.set_badge_count("battery", 0)
        self.sidebar.set_badge_count("file_tray", 0)
        self.sidebar.set_badge_count("gen", 0)

        bridge = get_service_bridge()
        bridge.active_skins_changed.connect(self._on_active_skins_changed)

    def _make_overview_page(self):
        from app.hub.overview_page import OverviewPage
        page = OverviewPage(theme=self._current_theme, parent=self.stack)
        page.customize_requested.connect(self._on_customize_requested)
        return page

    def _make_music_page(self):
        from app.hub.music_page import MusicPage
        return MusicPage(theme=self._current_theme, parent=self.stack)

    def _make_keys_page(self):
        from app.hub.keylock_page import LockKeysPage
        return LockKeysPage(theme=self._current_theme, parent=self.stack)

    def _make_vol_page(self):
        from app.hub.volume_page import VolumePage
        return VolumePage(theme=self._current_theme, parent=self.stack)

    def _make_timer_page(self):
        from app.hub.timer_page import TimerPage
        return TimerPage(theme=self._current_theme, parent=self.stack)

    def _make_weather_page(self):
        from app.hub.weather_page import WeatherPage
        return WeatherPage(theme=self._current_theme, parent=self.stack)

    def _make_performance_page(self):
        from app.hub.performance_page import PerformancePage
        return PerformancePage(theme=self._current_theme, parent=self.stack)

    def _make_storage_page(self):
        from app.hub.storage_page import StoragePage
        return StoragePage(theme=self._current_theme, parent=self.stack)

    def _make_battery_page(self):
        from app.hub.battery_page import BatteryPage
        return BatteryPage(theme=self._current_theme, parent=self.stack)

    def _make_file_tray_page(self):
        from app.hub.file_tray_page import FileTrayPage
        return FileTrayPage(theme=self._current_theme, parent=self.stack)

    def _make_gen_page(self):
        from app.core.i18n import i18n
        from app.hub.general_page import GeneralPage
        return GeneralPage(
            on_theme_change=self._change_theme_mode,
            on_language_change=self._change_language,
            on_accent_change=self._change_accent,
            on_autumn_mode=self._change_autumn_mode,
            on_autumn_backdrop=self._change_autumn_backdrop,
            on_sage_mode=self._change_sage_mode,
            on_lavender_mode=self._change_lavender_mode,
            current_pref=self._theme_preference,
            current_lang=i18n.current_language or config_manager.get_language("pt"),
            theme=self._current_theme,
            parent=self.stack,
        )

    def _ensure_page(self, key: str):
        """Materializa a página na 1ª visita ou acesso, já com o tema atual aplicado."""
        page = self._pages_by_key.get(key)
        if page is not None:
            return page
        page = self._page_factories[key]()
        self._pages_by_key[key] = page
        self.stack.addWidget(page)
        if hasattr(self, "_theme_qss"):
            self._style_page(page)
        return page

    def _get_page(self, key: str):
        if not getattr(self, "_ui_built", False):
            raise AttributeError(f"page '{key}' ainda não montada (defer_ui=True)")
        return self._ensure_page(key)

    @property
    def page_overview(self):
        return self._get_page("ov")

    @property
    def page_music(self):
        return self._get_page("music")

    @property
    def page_keys(self):
        return self._get_page("keys")

    @property
    def page_vol(self):
        return self._get_page("vol")

    @property
    def page_timer(self):
        return self._get_page("timer")

    @property
    def page_weather(self):
        return self._get_page("weather")

    @property
    def page_performance(self):
        return self._get_page("performance")

    @property
    def page_storage(self):
        return self._get_page("storage")

    @property
    def page_battery(self):
        return self._get_page("battery")

    @property
    def page_file_tray(self):
        return self._get_page("file_tray")

    @property
    def page_gen(self):
        return self._get_page("gen")

    def _on_active_skins_changed(self, active_skins: list):
        """Atualiza imediatamente o badge numérico da aba Widget quando skins são marcadas/desmarcadas."""
        self.sidebar.set_badge_count("music", len(active_skins))

    def _on_navigation(self, page_key: str):
        self._stop_wipe()   # a foto é da página antiga
        if page_key not in self._page_factories:
            return
        page = self._ensure_page(page_key)
        self._style_page(page)   # antes de aparecer (e da foto da transição)
        self.stack.setCurrentWidget(page)
        self.dot_field.rescan()

    def _on_customize_requested(self, widget_id: str):
        target_map = {
            "music_vinyl": "music",
            "keys_osd": "keys",
            "vol_mixer": "vol",
            "timer": "timer",
            "weather": "weather",
            "performance": "performance",
            "storage": "storage",
            "battery": "battery",
            "file_tray": "file_tray",
        }
        target_page = target_map.get(widget_id, "ov")
        self.sidebar.select_page(target_page)

    def _change_language(self, lang: str):
        from app.core.i18n import i18n
        i18n.set_language(lang)
        self.retranslate_ui()

    def retranslate_ui(self):
        if not getattr(self, "_ui_built", True):
            if self.tray_icon:
                self.tray_icon.retranslate_ui()
            return
        self._stop_wipe()
        self.sidebar.retranslate_ui()
        for page in self._pages_by_key.values():
            page.retranslate_ui()
        if hasattr(self, "tray_icon") and self.tray_icon:
            self.tray_icon.retranslate_ui()
        else:
            bridge = get_service_bridge()
            if hasattr(bridge, "retranslate_tray"):
                bridge.retranslate_tray()

    def _change_theme_mode(self, mode: str):
        self._stop_wipe()
        self._theme_preference = mode
        config_manager.set_hub_theme(mode)
        self._use_theme_accent()
        page = self._pages_by_key.get("gen")   # as opções do tema abrem ou fecham por baixo da dissolvência
        fold = SplitFold(self.shell, page.content_widget, page.theme_options) if (page is not None and page.isVisible()) else None
        self._switch_mode_animated(resolve_theme(mode), fold)
        if page is not None:
            page.accent_entry.set_reset_shown(self._pending_accent is not None)

    def _use_theme_accent(self):
        """Outono e Sálvia guardam a própria cor de destaque (a 1ª vez é a do tema); os outros temas dividem a mesma."""
        accent = config_manager.get_hub_accent()
        if accent == self._pending_accent:
            return
        self._accent_timer.stop()
        self._pending_accent = accent
        page_gen = self._pages_by_key.get("gen")
        if page_gen is not None:
            page_gen.use_accent(accent)   # o ícone acompanha em _switch_mode_animated

    def _change_autumn_mode(self, mode: str):
        if mode == config_manager.get_autumn_mode():
            return
        self._stop_wipe()
        config_manager.set_autumn_mode(mode)
        self._switch_mode_animated(resolve_theme(self._theme_preference))

    def _change_sage_mode(self, mode: str):
        if mode == config_manager.get_sage_mode():
            return
        self._stop_wipe()
        config_manager.set_sage_mode(mode)
        self._switch_mode_animated(resolve_theme(self._theme_preference))

    def _change_lavender_mode(self, mode: str):
        if mode == config_manager.get_lavender_mode():
            return
        self._stop_wipe()
        config_manager.set_lavender_mode(mode)
        self._switch_mode_animated(resolve_theme(self._theme_preference))

    def _change_autumn_backdrop(self, backdrop: str):
        if backdrop == config_manager.get_autumn_backdrop():
            return
        self._stop_wipe()
        config_manager.set_autumn_backdrop(backdrop)
        self._switch_mode_animated(resolve_theme(self._theme_preference))

    def _on_system_color_scheme_changed(self, *_args):
        """O Windows trocou de claro/escuro: no modo "Sistema", o Hub e os widgets que seguem o app trocam juntos,
        com a mesma dissolvência da troca manual. Os visuais "Windows" dos flyouts (Caps/Num Lock e Volume) são a
        exceção: seguem SEMPRE o Windows, então trocam (miniaturas e flyouts) mesmo com o app fixo em claro ou escuro."""
        if not getattr(self, "_ui_built", True):
            # Hub ainda não montado: só acompanha o tema (a bandeja e os widgets seguem o Windows; as páginas nascem
            # já com o tema certo quando forem montadas)
            if self._theme_preference == "system":
                resolved = resolve_theme("system")
                if resolved != self._current_theme:
                    self._current_theme = self._current_theme_before_mode = resolved
                    if self.tray_icon is not None:
                        self.tray_icon.update_theme(resolved)
                    get_service_bridge().on_theme_changed(resolved)
            get_service_bridge().on_windows_mode_changed()
            return
        if self._theme_preference == "system":
            resolved = resolve_theme("system")
            if resolved != self._current_theme:
                self._stop_wipe()
                self._switch_mode_animated(resolved)   # já atualiza os visuais "Windows" dentro da dissolvência
                return
        with mode_crossfade(self.shell):
            self._refresh_windows_looks()

    def _refresh_windows_looks(self):
        """Miniaturas (galerias e Visão geral) e flyouts com o visual "Windows" releem o modo do Windows. Barato quando
        nada mudou: as galerias só recriam os cartões se o objeto do tema mudou."""
        pages = getattr(self, "_pages_by_key", {})
        for key in ("keys", "vol"):
            page = pages.get(key)
            if page is not None:
                page.theme_picker.refresh()
        ov = pages.get("ov")
        if ov is not None:
            ov.refresh_flyout_cards()
        get_service_bridge().on_windows_mode_changed()

    def _switch_mode_animated(self, resolved: HubTheme, fold: SplitFold | None = None):
        """Claro/escuro: a janela dissolve em 300 ms (curva in-out) e a barra de título nativa muda de cor junto,
        quadro a quadro, com a mesma curva (protótipo mockups/theme-mode-transition.html, variante C)."""
        hwnd = int(self.winId())
        start = self._titlebar_hex or self._current_theme.titlebar
        target = resolved.titlebar
        dark_sent = [None]

        def _titlebar(e: float):
            color = target if e >= 1.0 else mix_hex(start, target, e)
            self._titlebar_hex = color
            set_titlebar_colors(hwnd, color, color)   # título = cor da barra (ver _apply_theme)
            want_dark = resolved.is_dark if e >= 0.5 else self._current_theme_before_mode.is_dark
            if dark_sent[0] != want_dark:   # botões do quadro trocam no meio, quando a barra cruza o cinza
                dark_sent[0] = want_dark
                set_dark_frame(hwnd, want_dark)

        self._current_theme_before_mode = self._current_theme
        with mode_crossfade(self.shell, on_progress=_titlebar, split=fold):
            self._apply_theme(resolved, titlebar=False)
            get_service_bridge().on_theme_changed(resolved)
            self._refresh_windows_looks()   # o Windows pode ter trocado de modo junto (app em "Sistema")
        if icon_accent(resolved, self._pending_accent) != self._icon_accent:
            self._refresh_icons()

    def _change_accent(self, accent, committed: bool):
        """Cor de destaque (matiz, '#RRGGBB' ou None = laranja padrão). Ao vivo enquanto arrasta; salva e atualiza
        os ícones ao soltar ou ao confirmar uma cor digitada."""
        self._pending_accent = accent
        if committed:
            config_manager.set_hub_accent(accent)
            self._accent_timer.stop()
            self._flush_accent(refresh_icons=True)
            self._gesture_dragged = False
        elif LIVE_APPLY_WHILE_DRAGGING:
            page_gen = self._pages_by_key.get("gen")
            if page_gen is not None and page_gen.hue_slider.is_wave_dragging():
                self._gesture_dragged = True   # ao vivo: a cor segue o dedo, sem a animação de pintura
            if not self._accent_timer.isActive():
                self._accent_timer.start()   # agrupa os eventos do arrasto (~33 por segundo)
        # Sem aplicação ao vivo: só guarda a cor pedida; ela é aplicada, pintada, ao soltar (commit)

    def _stop_wipe(self):
        wipe = getattr(self, "_accent_wipe", None)   # ainda não existe durante a montagem da janela
        if wipe is not None:
            wipe.stop()

    def _can_wipe(self) -> bool:
        """A pintura animada só vale com a janela à vista, no tamanho final e com os efeitos do Windows ligados."""
        return animations_enabled() and self.isVisible() and not self._gesture_dragged and self.shell.width() > 1

    def _wipe_excluded_rects(self) -> list[QRect]:
        """Controles que ficam AO VIVO durante a pintura (respondem na hora ao clique): o seletor e o campo de cor."""
        page_gen = self._pages_by_key.get("gen")
        if page_gen is None:
            return []
        rects = []
        for w in (page_gen.hue_slider, page_gen.accent_entry):
            if w.isVisible():
                rects.append(QRect(w.mapTo(self.shell, QPoint(0, 0)), w.size()).adjusted(-6, -6, 6, 6))
        return rects

    def _wipe_carved_rects(self) -> list[QRect]:
        """Os círculos de tema (claro/escuro/preto/sistema) ficam acima do seletor, e a margem do seletor invade o
        pé deles: sem isto só o arco de baixo do anel mudava de cor na hora e o resto esperava a onda."""
        page_gen = self._pages_by_key.get("gen")
        if page_gen is None:
            return []
        rects = []
        for w in (getattr(page_gen, "_theme_group", None), getattr(page_gen, "theme_options", None)):
            if w is not None and w.isVisible():
                rects.append(QRect(w.mapTo(self.shell, QPoint(0, 0)), w.size()))
        return rects

    def _apply_accent_theme(self, resolved: HubTheme, animate: bool):
        """Aplica a cor nova. Animado: foto da janela antiga, troca por baixo e a cor nova é "pintada" da esquerda
        para a direita por cima (a troca em si, ~70 ms, fica escondida atrás da foto)."""
        if animate:
            snapshot = self.shell.grab()
            excluded = self._wipe_excluded_rects()
            carved = self._wipe_carved_rects()
        self._apply_theme(resolved)
        get_service_bridge().on_theme_changed(resolved)
        if animate:
            self._accent_wipe.start(snapshot, excluded, carved)

    def _flush_accent(self, refresh_icons: bool = False):
        self._icons_pending = self._icons_pending or refresh_icons
        animate = self._can_wipe()
        page_gen = self._pages_by_key.get("gen")
        entry = page_gen.accent_entry if page_gen is not None else None
        # Reaplicar o estilo do Hub inteiro (~70 ms, mais a foto) trava a thread da interface: no meio da animação do
        # campo de cor congelaria alguns quadros (um clique no seletor liga o "Redefinir" e solta o botão em seguida).
        # Então espera o movimento terminar (o pedido mais recente vence); a pintura começa logo depois.
        if entry is not None and entry.is_animating():
            entry.when_idle(self._flush_accent)
            return
        refresh_icons, self._icons_pending = self._icons_pending, False
        resolved = resolve_theme(self._theme_preference, self._pending_accent)
        if resolved != self._current_theme:   # soltar o seletor depois de arrastar repete a cor já aplicada ao vivo
            self._accent_wipe.stop()
            self._apply_accent_theme(resolved, animate)
        if refresh_icons:
            self._refresh_icons()

    def _refresh_icons(self):
        """Recolore o ícone da janela, da bandeja e do app com o matiz atual."""
        self._icon_accent = icon_accent(resolve_theme(self._theme_preference, None), self._pending_accent)
        set_icon_accent(self._icon_accent)
        icon = create_aimedget_clean_icon(64)
        self.setWindowIcon(icon)
        QApplication.instance().setWindowIcon(icon)
        if self.tray_icon is not None:
            self.tray_icon.setIcon(create_aimedget_icon(32))
        self._apply_asymmetric_windows_icons()

    def _apply_theme(self, theme: HubTheme, titlebar: bool = True):
        """
        `titlebar=False`: a barra nativa fica com quem chamou (a troca de modo a anima junto com a dissolvência).

        O tema vai na hora só para o sidebar e a página visível. Trocar a folha da JANELA refazia o estilo dos ~800
        widgets das dez páginas, escondidas inclusive (150 ms de uma troca de ~220 ms); agora a janela tem uma folha
        fixa e cada página recebe a sua: as outras ao serem abertas ou, depois da dissolvência, uma por vez.
        """
        self._current_theme = theme
        pal = self.palette()
        pal.setColor(QPalette.ColorRole.Window, QColor(theme.bg))
        self.setPalette(pal)
        self.shell.set_background(QColor(theme.bg))
        if self.styleSheet() != HUB_BASE_STYLESHEET:
            self.setStyleSheet(HUB_BASE_STYLESHEET)
        self._theme_qss = get_hub_stylesheet(theme)
        self._theme_gen = getattr(self, "_theme_gen", 0) + 1
        self.sidebar.setStyleSheet(self._theme_qss)
        self.sidebar.update_theme(theme)
        self._style_page(self.stack.currentWidget())
        QTimer.singleShot(STYLE_CATCHUP_DELAY_MS, lambda gen=self._theme_gen: self._style_next_page(gen))
        self.dot_field.set_theme(theme)
        if getattr(self, "_whats_new", None) is not None:
            self._whats_new.set_theme(theme)

        # Atualiza a paleta do menu do Tray em tempo real
        if hasattr(self, "tray_icon") and self.tray_icon:
            self.tray_icon.update_theme(theme)

        if not titlebar:
            return
        # Aplica a cor na barra nativa e garante os cantos arredondados nativos do Windows 11
        self._titlebar_hex = theme.titlebar
        apply_windows_dwm_titlebar(
            hwnd=int(self.winId()),
            bg_hex=theme.titlebar,
            text_hex=theme.titlebar,   # texto do título = cor da barra: invisível na janela, mas o nome aparece no preview da taskbar
            is_dark=theme.is_dark,
        )


    # --- Tema por página ---

    def _style_page(self, page):
        """Dá à página a folha e o tema atuais, se ainda não os tem."""
        if page is None or getattr(page, "_hub_qss", None) is self._theme_qss:
            return
        page._hub_qss = self._theme_qss
        page.setStyleSheet(self._theme_qss)
        page.set_theme(self._current_theme)

    def pending_theme_pages(self) -> list:
        """Páginas que ainda esperam o tema atual (testes/diagnóstico)."""
        pages = (self.stack.widget(i) for i in range(self.stack.count()))
        return [p for p in pages if getattr(p, "_hub_qss", None) is not self._theme_qss]

    def _style_next_page(self, gen: int):
        """Uma página escondida por volta do laço, com respiro entre elas: o tema chega a todas sem uma travada só."""
        if gen != self._theme_gen or self._quitting:
            return   # outra troca começou: ela agenda a própria
        pending = self.pending_theme_pages()
        if not pending:
            return
        self._style_page(pending[0])
        if len(pending) > 1:
            QTimer.singleShot(STYLE_CATCHUP_STEP_MS, lambda: self._style_next_page(gen))


if __name__ == "__main__":
    app = QApplication(sys.argv)
    window = AimedgetHubWindow()
    window.show()
    sys.exit(app.exec())
