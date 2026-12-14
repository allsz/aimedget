"""
Configuração comum da suíte.

Os testes NÃO leem a mídia que estiver tocando no PC. Todo MusicWidgetController sem worker injetado (e a ponte
global do Hub) cria um WindowsMediaWorker real, cuja thread consulta o GSMTC do Windows a cada 0,35 s e emite a
música do momento. Essas threads ficavam vivas pela suíte inteira e entregavam mídia real (ex.: YouTube Music no
Firefox) a widgets que outros testes estavam animando ou fechando: o processo caía de forma intermitente (access
violation), e o resultado dependia do que tocava na máquina. Aqui a thread de fundo não é iniciada; o resto do
worker (classificação, posição, comandos) continua testável chamando os métodos diretamente.
"""

import os

import pytest

# --- Sem janelas na tela por padrão ---
# A suíte roda com a plataforma "offscreen" do Qt: as janelas existem e desenham, mas só na memória, então o usuário
# pode usar o PC enquanto os testes rodam. Os testes que precisam de janelas de verdade do Windows (ordem Z, desktop
# dono, monitores, lotes de SetWindowPos, taxa de atualização do monitor, captura de pixels) levam
# `@pytest.mark.native` e só rodam com AIMEDGET_NATIVE_TESTS=1, que também desliga o offscreen. O gancho pre-push
# (.githooks/pre-push) roda a suíte inteira assim, na tela, antes de qualquer push.
NATIVE = os.environ.get("AIMEDGET_NATIVE_TESTS") == "1"
if not NATIVE:
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

# --- Pasta de dados da sessão, nunca a do usuário ---
# Configurações, temas e caches vêm de %LOCALAPPDATA%/Aimedget (`app.core.paths`). Apontado para uma pasta vazia ANTES
# de qualquer `import app`, nenhum teste lê nem grava o que o usuário escolheu no PC: com o tema do Timer, a skin ou
# um tema do Music salvos ali, rótulos e miniaturas mudavam e a suíte passava num PC e falhava em outro. Os
# substitutos mais abaixo (ancoragem, Novidades, mixer) continuam: eles isolam um teste do OUTRO dentro da sessão.
import shutil  # noqa: E402
import tempfile  # noqa: E402

_REAL_LOCALAPPDATA = os.environ.get("LOCALAPPDATA")
_SESSION_DATA_ROOT = tempfile.mkdtemp(prefix="aimedget-tests-")
os.environ["LOCALAPPDATA"] = _SESSION_DATA_ROOT


def _keep_precise_timers():
    """
    O Windows 11 deixa de honrar timers de 1 ms num processo cujas janelas estão todas escondidas ou cobertas: os
    timers de 8 ms passam a bater a cada ~31 ms, com rajadas de recuperação. Na suíte na tela, depois de centenas de
    testes, toda janela de teste está escondida, e os testes de ritmo e de mola falhavam ao acaso. No app real isso
    só pega widgets que ninguém está vendo (os visíveis batem no ritmo pedido). Aqui o processo pede para não ser
    estrangulado (PROCESS_POWER_THROTTLING_IGNORE_TIMER_RESOLUTION).
    """
    import ctypes
    from ctypes import wintypes

    class _State(ctypes.Structure):
        _fields_ = [("Version", wintypes.ULONG), ("ControlMask", wintypes.ULONG), ("StateMask", wintypes.ULONG)]

    try:
        k32 = ctypes.windll.kernel32
        k32.GetCurrentProcess.restype = wintypes.HANDLE
        k32.SetProcessInformation.argtypes = (wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD)
        state = _State(1, 0x4, 0)   # versão 1; controla IGNORE_TIMER_RESOLUTION; estado 0 = não ignorar
        k32.SetProcessInformation(k32.GetCurrentProcess(), 4, ctypes.byref(state), ctypes.sizeof(state))
    except (AttributeError, OSError):
        pass


if NATIVE and os.name == "nt":
    _keep_precise_timers()


def pytest_configure(config):
    config.addinivalue_line("markers", "native: precisa de janelas reais do Windows (roda com AIMEDGET_NATIVE_TESTS=1)")
    # Configurações gravam na hora nos testes: a thread de disco do app (agrupa 120 ms) deixava um teste ler o
    # arquivo antes da gravação, e gravações atrasadas caíam na pasta temporária do teste seguinte.
    # importlib: `from app.core import config_manager` dá a instância global (o pacote a exporta com o nome do módulo)
    import importlib

    importlib.import_module("app.core.config_manager").SYNC_WRITES = True


_exit_status = None


def pytest_sessionfinish(session, exitstatus):
    global _exit_status
    _exit_status = int(exitstatus)


@pytest.hookimpl(trylast=True)
def pytest_unconfigure(config):
    """
    Sai com o resultado do pytest antes de o Python desmontar o Qt. Depois da suíte inteira NA TELA, a destruição das
    centenas de QObjects na saída do interpretador derrubava o processo ("access violation", sem frame Python) com
    todos os testes passando, e o gancho pre-push via isso como falha. O resultado (e o resumo) já está impresso aqui.
    """
    shutil.rmtree(_SESSION_DATA_ROOT, ignore_errors=True)
    if _exit_status is None:
        return
    import sys
    sys.stdout.flush()
    sys.stderr.flush()
    if sys.platform == "win32":
        # os._exit ainda desmonta as DLLs (DLL_PROCESS_DETACH roda os destrutores estáticos do Qt) e, depois da suíte
        # na tela, isso caía de vez em quando com o mesmo "access violation". TerminateProcess encerra sem desmontar.
        import ctypes
        from ctypes import wintypes
        k32 = ctypes.windll.kernel32
        k32.GetCurrentProcess.restype = wintypes.HANDLE
        k32.TerminateProcess.argtypes = (wintypes.HANDLE, wintypes.UINT)
        k32.TerminateProcess(k32.GetCurrentProcess(), _exit_status)
    os._exit(_exit_status)


def pytest_collection_modifyitems(config, items):
    if NATIVE or os.environ.get("QT_QPA_PLATFORM") != "offscreen":
        return
    skip = pytest.mark.skip(reason="janela real do Windows: rode com AIMEDGET_NATIVE_TESTS=1")
    for item in items:
        if item.get_closest_marker("native"):
            item.add_marker(skip)


try:
    from app.services import media_worker as _media_worker
except ModuleNotFoundError:   # sem winrt (dependências do app não instaladas): nada a desligar
    _media_worker = None

if _media_worker is not None:
    _media_worker.WindowsMediaWorker._thread_main = lambda self: None

# O Weather Widget nunca consulta a rede nos testes (previsão, cidade e local pelo IP): toda chamada falha como
# "sem conexão", e os testes que precisam de dados montam a resposta à mão.
try:
    from app.services import weather_service as _weather_service
except ModuleNotFoundError:
    _weather_service = None

if _weather_service is not None:
    def _no_network(url):
        raise OSError("rede desligada nos testes")

    _weather_service._http_get_json = _no_network
    _weather_service._metar_get_json = _no_network

# A Capa Empilhada nunca busca o álbum e as capas extras na rede nos testes: cada troca para ela abria uma thread que
# ficava presa no DNS e sobrevivia ao teste. Os testes da busca chamam `media_worker.fetch_stack_extras` direto.
try:
    from app.widgets.music.skins import capa_empilhada_skin as _stack_skin
except ModuleNotFoundError:
    _stack_skin = None

if _stack_skin is not None:
    _stack_skin.fetch_stack_extras = lambda title, artist: ("", [])

# A ancoragem (grupos de widgets salvos) nunca lê nem grava a configuração do usuário nos testes: com grupos salvos
# no PC, um cartão mostrado num teste qualquer seria puxado para a pilha dele e as posições conferidas mudariam.
try:
    from app.core.config_manager import config_manager as _config_manager
except ModuleNotFoundError:
    _config_manager = None

if _config_manager is not None:
    _anchor_store: dict = {}
    _config_manager.get_anchor = lambda key, default=None: _anchor_store.get(key, default)
    _config_manager.set_anchor = lambda key, value: _anchor_store.__setitem__(key, value)
    # O formato livre do Music (canto do widget) também: os testes partem sempre do 16:9 (o lado do grupo, abaixo)
    _music_shape_store: dict = {}
    _config_manager.get_music_card_shape = lambda key="card_shape": _music_shape_store.get(key)
    _config_manager.set_music_card_shape = lambda shape, key="card_shape": _music_shape_store.__setitem__(key, shape)
    # O lado imposto pelo "Igualar tamanho" de um grupo, de TODOS os widgets, no nível genérico (os atalhos do Music
    # e do Timer passam por aqui): o Music gravava direto no genérico, por fora do substituto do atalho, e a suíte
    # deixava ("h", 200) no settings.json do usuário (a altura do Music presa a 200 px num grupo).
    _group_side_store: dict = {}

    def _get_group_side(section):
        val = _group_side_store.get(section)
        return (str(val[0]), float(val[1])) if val else None

    def _set_group_side(section, side):
        _group_side_store[section] = None if side is None else (str(side[0]), round(float(side[1]), 1))

    _config_manager.get_widget_group_side = _get_group_side
    _config_manager.set_widget_group_side = _set_group_side
    # "Novidades": todo teste que mostra o Hub decide o modal e grava a versão vista; nunca no settings.json real
    _whats_new_store: dict = {}
    _config_manager.get_whats_new_seen = lambda: _whats_new_store.get("seen")
    _config_manager.set_whats_new_seen = lambda key: _whats_new_store.__setitem__("seen", key)

# O Battery Widget nunca lê periféricos reais nos testes (HID/XInput da máquina): a leitura devolve lista vazia, e
# os testes que precisam de dispositivos montam a lista à mão.
try:
    from app.services.battery import service as _battery_service
except ModuleNotFoundError:
    _battery_service = None

if _battery_service is not None:
    # A função real fica guardada para os testes que a exercitam com as fontes simuladas
    _battery_service.real_read_all_sources = _battery_service.read_all_sources
    _battery_service.read_all_sources = lambda: []

# O KDE Connect (bateria do celular) nunca abre UDP 1716 nem anuncia na rede local real nos testes:
# sem isso, qualquer teste que instancia o HubServiceBridge/BatteryController lê `phone_enabled=True` do usuário,
# carrega o mesmo `device_id` real e sequestra a conexão TCP do celular que está pareado com o Aimedget aberto!
# Testes explícitos de loopback (`test_battery_phone.py`) passam `storage_dir` temporário e exercitam TLS em 127.0.0.1.
try:
    from app.services.battery import kdeconnect as _kdeconnect
except ModuleNotFoundError:
    _kdeconnect = None

if _kdeconnect is not None:
    _orig_kdec_start = _kdeconnect.KdeConnectService.start
    _kdeconnect.KdeConnectService.broadcast_now = lambda self: None

    def _test_safe_kdec_start(self):
        from pathlib import Path
        from app.core.paths import get_app_data_dir
        if self._storage_dir == (Path(get_app_data_dir()) / "kdeconnect"):
            return False
        return _orig_kdec_start(self)

    _kdeconnect.KdeConnectService.start = _test_safe_kdec_start

# O modo claro/escuro do WINDOWS nunca vem do PC nos testes: o visual embutido "Windows" do mixer e do flyout de
# Caps/Num Lock (`default_theme()`) e o modo "Sistema" do app seguem o registro, e a suíte dava resultados diferentes
# num PC claro e num escuro. Fica fixo em escuro (o DEFAULT_THEME); os testes do modo claro trocam com mock.patch.
try:
    from app.hub import theme as _hub_theme
except ModuleNotFoundError:
    _hub_theme = None

if _hub_theme is not None:
    _hub_theme.real_get_windows_system_theme = _hub_theme.get_windows_system_theme
    _hub_theme.get_windows_system_theme = lambda: "dark"

# Os cliques do usuário no PC nunca chegam aos testes: o mixer some quando o mouse é apertado fora dele (lido do estado
# global do Windows), e clicar em qualquer lugar durante a suíte na tela escondia o mixer no meio de um teste. Os testes
# do clique fora trocam `_buttons_down` com mock.patch.
try:
    from app.widgets.volume_mixer import mixer_flyout as _mixer_flyout
except ModuleNotFoundError:
    _mixer_flyout = None

if _mixer_flyout is not None:
    _mixer_flyout.VolumeMixerFlyout._buttons_down = lambda self: False

# O visual do mixer escolhido no PC nunca entra nos testes: o flyout relê o tema do usuário a cada `show_osd`, e com
# outro visual escolhido (ex.: "Mínima", em que a linha inteira é o número arrastável) as medidas e os cliques que
# os testes conferem mudavam. Os testes de um visual o aplicam com `_apply_theme`/mock.patch.
try:
    from app.widgets.volume_mixer import mixer_flyout as _mixer_flyout
except ModuleNotFoundError:
    _mixer_flyout = None

if _mixer_flyout is not None:
    _mixer_flyout.load_user_theme = lambda: _mixer_flyout.DEFAULT_THEME
