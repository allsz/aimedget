"""
Definições de temas, tokens e folha de estilo (QSS) para o Aimedget Hub.
Diretrizes Impeccable (Operate/Tool mode):
- Tipografia unificada estilo Notion (Inter / Segoe UI Variable).
- Escala tipográfica rigorosa (11px, 12px, 13.5px, 15px, 20px, 24px).
- Pesos contidos: Regular (400) e SemiBold (600). Eliminado negrito agressivo (800/Black).
- Paleta neutra e equilibrada inspirada em Notion e Linear.
- Suporte refinado aos modos: Sistema, Claro, Escuro e True Dark (OLED).
- 'system' resolve apenas para Claro ou Escuro; True Dark é sempre escolha manual.
"""

from dataclasses import dataclass, replace
import colorsys
import winreg

from app.hub.backdrop import BACKDROPS, FULL, ramp_for
from app.core.contrast import contrast_ratio  # noqa: F401  (reexportado: as páginas e os testes importam daqui)


@dataclass(frozen=True)
class HubTheme:
    mode: str        # 'light', 'dark', 'true_dark', 'autumn_light/_dark/_oled', 'sage_light/_dark' ou 'lavender_light/_dark'
    is_dark: bool
    bg: str          # Fundo geral da aplicação
    sidebar_bg: str  # Fundo da barra lateral
    panel: str       # Superfície de cards principais
    panel2: str      # Superfície de botões secundários e chips inativos
    line: str        # Bordas e separadores sutis
    text: str        # Texto principal (títulos e rótulos fortes)
    body: str        # Texto de leitura
    mute: str        # Texto secundário e legendas
    accent: str      # Cor de destaque principal (Âmbar/Laranja acolhedor)
    accent_hover: str
    ink: str         # Texto de contraste sobre o acento
    stage_bg: str    # Palco das miniaturas de preview
    menu_bg: str     # Fundo de menus de contexto (QMenu)
    hover: str       # Realce de itens em menus e listas
    backdrop: str = ""   # Fundo vivo (degradê e pontos) do Hub: "full", "night" ou "" (fundo liso)
    pill: str = ""       # Fundo do item ativo na barra lateral ("" = panel2)
    pill_ink: str = ""   # Texto do item ativo ("" = text)
    nav: str = ""        # Texto dos outros itens da barra lateral ("" = mute)
    switch_off: str = "" # Trilho do interruptor desligado ("" = line)
    own_widget_bg: str = ""   # Fundo de widget próprio (um tema do usuário, ou o OLED: fundo preto, cartão não; "" = a regra)

    @property
    def widget_bg(self) -> str:
        """Fundo de TODO widget que segue o app: o do app nos temas escuros e o dos cartões nos claros, ou seja, o
        escuro mais escuro e o claro mais claro do tema."""
        return self.own_widget_bg or (self.bg if self.is_dark else self.panel)

    @property
    def widget_inset(self) -> str:
        """O outro tom: áreas rebaixadas dentro do widget e o palco das miniaturas, para o widget aparecer sobre ele."""
        return self.panel if self.is_dark else self.bg

    @property
    def titlebar(self) -> str:
        """Cor da barra de título nativa: continua o topo do degradê, ou o fundo liso."""
        ramp = ramp_for(self.mode, self.backdrop)
        return ramp.bg[0][1] if ramp is not None else self.bg

    @property
    def chip_on(self) -> str:
        """Fundo do chip escolhido."""
        return self.accent if self.pill else self.text

    @property
    def chip_ink(self) -> str:
        return self.ink if self.pill else self.bg


# Paleta Notion / Linear - Modo Claro
THEME_LIGHT = HubTheme(
    mode="light",
    is_dark=False,
    bg="#F7F6F3",         # Fundo clássico acolhedor estilo Notion
    sidebar_bg="#F1F0ED", # Sidebar ligeiramente contrastada
    panel="#FFFFFF",      # Cards brancos limpos
    panel2="#EAE8E3",     # Controles inativos e chips
    line="#E4E2DC",       # Linhas divisórias orgânicas sutis
    text="#1F1E1D",       # Preto suave / carvão
    body="#37352F",       # Notion primary text (#37352F)
    mute="#787774",       # Notion secondary mute (#787774)
    accent="#E58A18",     # Âmbar elegante e legível
    accent_hover="#D47B0E",
    ink="#FFFFFF",
    stage_bg="#EDEDEA",
    menu_bg="#FFFFFF",
    hover="#F1F0ED",
)

# Paleta Notion / Linear - Modo Escuro
THEME_DARK = HubTheme(
    mode="dark",
    is_dark=True,
    bg="#191919",         # Notion Dark background
    sidebar_bg="#141414", # Sidebar mais profunda
    panel="#202020",      # Superfície de cards com elevação sutil
    panel2="#2A2A2A",     # Controles secundários
    line="#303030",       # Bordas finas e discretas
    text="#FFFFFF",       # Títulos brancos limpos
    body="#D4D4D4",       # Corpo claro confortável aos olhos
    mute="#8A8A8A",       # Textos secundários legíveis
    accent="#FFA336",     # Âmbar suave e luminoso
    accent_hover="#FF9419",
    ink="#1A1305",
    stage_bg="#1E1E1E",
    menu_bg="#202020",
    hover="#2A2A2A",
)

# True Dark (OLED) - fundo preto total (pixels apagados no OLED); cards e widgets em camadas de grafite por cima
THEME_TRUE_DARK = HubTheme(
    mode="true_dark",
    is_dark=True,
    bg="#000000",         # Preto total: o fundo do Hub e da barra de título
    sidebar_bg="#000000", # A barra lateral no mesmo preto (mais clara que o fundo ela parecia acesa)
    panel="#17171A",      # Cards elevados em tom de preto grafite
    panel2="#202024",     # Controles secundários, chips e item ativo
    line="#26262B",       # Bordas e divisores finos e nítidos
    text="#F5F5F7",
    body="#D4D4D9",
    mute="#86868F",       # Contraste confortável sobre #101012 e #17171A
    accent="#FFA336",
    accent_hover="#FF9419",
    ink="#1A1305",
    stage_bg="#0C0C0E",
    menu_bg="#141417",    # Menus de contexto em camada intermediária
    hover="#25252A",
    own_widget_bg="#101012",   # Os widgets continuam no obsidian (sobre a área de trabalho o preto total some)
)

# Lavanda - fundo liso, modos claro ("Paper") e escuro ("Plum"), escolhidos pelo usuário em
# mockups/lavender-dark-theme.html.
THEME_LAVENDER = HubTheme(
    mode="lavender_light",
    is_dark=False,
    bg="#EAE2FA",
    sidebar_bg="#EAE2FA",
    panel="#FFFFFF",
    panel2="#EEE7FB",
    line="#D9CBF5",       # 300
    text="#302767",       # 900
    body="#3E3377",
    mute="#5E5090",
    accent="#6650B8",
    accent_hover="#513FA2",
    ink="#FFFFFF",
    stage_bg="#E1D6F7",
    menu_bg="#FFFFFF",
    hover="#E1D6F7",
    pill="#513FA2",       # 800
    pill_ink="#F7F5FE",   # 50
    switch_off="#BCAEDD",
)

THEME_LAVENDER_DARK = HubTheme(
    mode="lavender_dark",
    is_dark=True,
    bg="#1D1624",
    sidebar_bg="#1D1624",
    panel="#291F33",
    panel2="#3A2D48",
    line="#403150",
    text="#FAF5FE",
    body="#EADFF3",
    mute="#BDAACC",
    accent="#D6BFF2",
    accent_hover="#C3A7E6",
    ink="#271A36",
    stage_bg="#35293F",
    menu_bg="#291F33",
    hover="#3A2D48",
    pill="#5F3F86",
    pill_ink="#FAF5FE",
    switch_off="#655473",
)

LAVENDER = "lavender"
LAVENDER_THEMES = {"light": THEME_LAVENDER, "dark": THEME_LAVENDER_DARK}

# Outono ("Autumn ridge") - terra, cobre e trigo, com modo próprio (claro/escuro/OLED) e fundo de losangos.
# As cores lisas daqui valem para cartões, menus e widgets; o degradê do Hub está em app/hub/backdrop.py.
THEME_AUTUMN_LIGHT = HubTheme(
    mode="autumn_light",
    is_dark=False,
    bg="#FFF8EC",
    sidebar_bg="#FBEBD3",
    panel="#FFFAF2",
    panel2="#F8E6CC",
    line="#E3C8A6",
    text="#24160F",
    body="#43261A",
    mute="#6B3F28",
    accent="#A45631",     # Cobre
    accent_hover="#8A4528",
    ink="#FFF8EE",
    stage_bg="#FBEBD3",
    menu_bg="#FFFAF2",
    hover="#F8E6CC",
    backdrop=FULL,
    pill="#5D2E1C",
    pill_ink="#FFF3E2",
)

THEME_AUTUMN_DARK = HubTheme(
    mode="autumn_dark",
    is_dark=True,
    bg="#24160F",
    sidebar_bg="#1C110B",
    panel="#2A1A12",
    panel2="#43261A",
    line="#55321F",
    text="#FFF3E2",
    body="#F0D9BE",
    mute="#E2C2A2",
    accent="#EAC08C",     # Trigo
    accent_hover="#D38D5C",
    ink="#24160F",
    stage_bg="#24160F",
    menu_bg="#2A1A12",
    hover="#43261A",
    backdrop=FULL,
    pill="#A45631",
    pill_ink="#FFF6EA",
)

THEME_AUTUMN_OLED = replace(
    THEME_AUTUMN_DARK,
    mode="autumn_oled",
    bg="#000000",
    sidebar_bg="#000000",
    panel="#0A0605",
    panel2="#24160F",
    line="#3A2117",
    stage_bg="#000000",
    menu_bg="#0E0806",
    hover="#24160F",
    pill="#8A4526",
)

AUTUMN = "autumn"
AUTUMN_THEMES = {"light": THEME_AUTUMN_LIGHT, "dark": THEME_AUTUMN_DARK, "true_dark": THEME_AUTUMN_OLED}

# Sálvia (Sage) - verdes calmos, fundo liso, modos claro e escuro. As cores foram montadas pelo usuário em
# mockups/sage-theme.html (claro: fundo 300, cartão 200, linhas 400; escuro: fundo 950, cartão 900).
THEME_SAGE_LIGHT = HubTheme(
    mode="sage_light",
    is_dark=False,
    bg="#B9C6B7",         # 300
    sidebar_bg="#B9C6B7",
    panel="#DAE0D9",      # 200
    panel2="#C8D2C6",     # entre 200 e 300: aparece tanto no cartão quanto no fundo
    line="#94A791",       # 400
    text="#243222",       # 900
    body="#344532",       # 800
    mute="#455A42",       # 700
    accent="#576E54",     # 600
    accent_hover="#455A42",
    ink="#F2F4F2",        # 100
    stage_bg="#C8D2C6",
    menu_bg="#DAE0D9",
    hover="#C8D2C6",
    pill="#576E54",
    pill_ink="#F2F4F2",
    nav="#344532",
    switch_off="#A1ADA0",
)

THEME_SAGE_DARK = HubTheme(
    mode="sage_dark",
    is_dark=True,
    bg="#172016",         # 950
    sidebar_bg="#172016",
    panel="#243222",      # 900
    panel2="#344532",     # 800
    line="#344532",
    text="#F2F4F2",       # 100
    body="#DAE0D9",       # 200
    mute="#B9C6B7",       # 300
    accent="#B9C6B7",
    accent_hover="#94A791",
    ink="#172016",
    stage_bg="#40533E",
    menu_bg="#243222",
    hover="#344532",
    pill="#576E54",
    pill_ink="#F2F4F2",
    switch_off="#5D6A5B",
)

SAGE = "sage"
SAGE_THEMES = {"light": THEME_SAGE_LIGHT, "dark": THEME_SAGE_DARK}

# Temas com modos próprios, cuja cor de destaque padrão não é o âmbar
FAMILY_THEMES = (*AUTUMN_THEMES.values(), *SAGE_THEMES.values(), *LAVENDER_THEMES.values())

THEME_MODES = ("system", "light", LAVENDER, "dark", "true_dark", AUTUMN, SAGE)


def autumn_theme(mode: str, backdrop: str) -> HubTheme:
    """O Outono num dos três modos e com um dos dois fundos (valor desconhecido = escuro / destacado)."""
    base = AUTUMN_THEMES.get(mode, THEME_AUTUMN_DARK)
    return replace(base, backdrop=backdrop if backdrop in BACKDROPS else FULL)


def has_own_accent(theme: HubTheme) -> bool:
    """Temas cuja cor de destaque padrão não é o âmbar do app (Lavanda, Outono e Sálvia)."""
    return theme.mode in (a.mode for a in FAMILY_THEMES)


def default_accent(theme: HubTheme) -> str:
    """Cor de destaque padrão do tema, sem cor personalizada."""
    for own in FAMILY_THEMES:
        if theme.mode == own.mode:
            return own.accent
    return (THEME_DARK if theme.is_dark else THEME_LIGHT).accent


def icon_accent(theme: HubTheme, accent):
    """Cor do ícone do app: a escolhida; sem escolha, a do tema (None = âmbar oficial, nos temas sem cor própria)."""
    return default_accent(theme) if accent is None and has_own_accent(theme) else accent


def get_windows_system_theme() -> str:
    """Detecta se o Windows está configurado em tema 'light' ou 'dark'."""
    try:
        key = winreg.OpenKey(
            winreg.HKEY_CURRENT_USER,
            r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize",
        )
        val, _ = winreg.QueryValueEx(key, "AppsUseLightTheme")
        return "light" if val == 1 else "dark"
    except Exception:
        return "dark"


# --- Cor de destaque personalizável ---------------------------------------------------------------
# O padrão (accent_hue=None) é a identidade âmbar do app, com os valores exatos das paletas acima.
# Com um matiz escolhido, o destaque é derivado com a mesma saturação e brilho do âmbar de cada modo.

DEFAULT_ACCENT_HUE = 33    # matiz do âmbar da identidade (só referência visual do seletor)
_LIGHT_INK = "#FFFFFF"
_UNSET = object()


def _hex(r: float, g: float, b: float) -> str:
    return "#{:02X}{:02X}{:02X}".format(round(r * 255), round(g * 255), round(b * 255))


def derive_accent(hue: int, is_dark: bool) -> tuple[str, str, str]:
    """(accent, accent_hover, ink) para um matiz 0-359. Mantém S/V do âmbar do modo; no claro escurece até o
    destaque ter >= 3:1 sobre o painel branco (matizes claros como amarelo e ciano ficariam ilegíveis)."""
    h = (int(hue) % 360) / 360.0
    dark_ink = _hex(*colorsys.hsv_to_rgb(h, 0.85, 0.10))

    def best_ink(accent: str) -> str:
        return _LIGHT_INK if contrast_ratio(accent, _LIGHT_INK) >= contrast_ratio(accent, dark_ink) else dark_ink

    if is_dark:
        sat = 0.79
        while True:   # clareia (menos saturação) só o necessário para o texto sobre o destaque ter >= 4,5:1
            accent = _hex(*colorsys.hsv_to_rgb(h, sat, 1.0))
            if contrast_ratio(accent, best_ink(accent)) >= 4.5 or sat <= 0.5:
                break
            sat -= 0.02
        hover = _hex(*colorsys.hsv_to_rgb(h, min(1.0, sat + 0.11), 0.97))
    else:
        v = 0.90
        while v > 0.30:
            accent = _hex(*colorsys.hsv_to_rgb(h, 0.90, v))
            ink = best_ink(accent)
            if contrast_ratio(accent, "#FFFFFF") >= 3.0 and contrast_ratio(accent, ink) >= 4.5:
                break
            v -= 0.02
        hover = _hex(*colorsys.hsv_to_rgb(h, 0.93, max(0.0, v - 0.07)))
    return accent, hover, best_ink(accent)


def parse_color(text: str) -> str | None:
    """Lê uma cor digitada pelo usuário e devolve '#RRGGBB' (ou None se não for uma cor válida).
    Aceita #RGB, #RRGGBB, #RRGGBBAA (com ou sem #), rgb(r, g, b) e rgba(r, g, b, a). A transparência é ignorada."""
    import re
    raw = (text or "").strip()
    m = re.fullmatch(r"rgba?\(\s*(\d{1,3})\s*[, ]\s*(\d{1,3})\s*[, ]\s*(\d{1,3})\s*(?:[,/]\s*[\d.]+%?\s*)?\)",
                     raw, re.IGNORECASE)
    if m:
        r, g, b = (int(v) for v in m.groups())
        return "#{:02X}{:02X}{:02X}".format(r, g, b) if max(r, g, b) <= 255 else None
    h = raw.lstrip("#")
    if re.fullmatch(r"[0-9a-fA-F]{3}", h):
        h = "".join(ch * 2 for ch in h)
    elif re.fullmatch(r"[0-9a-fA-F]{8}", h):
        h = h[:6]
    if re.fullmatch(r"[0-9a-fA-F]{6}", h):
        return "#" + h.upper()
    return None


def _rgb(hex_color: str) -> tuple[float, float, float]:
    c = hex_color.lstrip("#")
    return tuple(int(c[i:i + 2], 16) / 255 for i in (0, 2, 4))


def hue_of(hex_color: str) -> int:
    """Matiz (0-359) de uma cor, para posicionar o seletor."""
    return int(round(colorsys.rgb_to_hsv(*_rgb(hex_color))[0] * 359)) % 360


def fit_accent(color: str, is_dark: bool) -> tuple[str, str, str]:
    """(accent, accent_hover, ink) para uma cor escolhida pelo usuário. A cor é usada como veio; só é ajustada,
    o mínimo possível, quando ficaria ilegível no modo atual: >= 3:1 sobre o painel e texto sobre ela >= 4,5:1.
    No escuro clareia (brilho e depois menos saturação); no claro escurece."""
    h, sat, val = colorsys.rgb_to_hsv(*_rgb(color))
    panel = "#202020" if is_dark else "#FFFFFF"

    def make(s_: float, v_: float) -> str:
        return _hex(*colorsys.hsv_to_rgb(h, s_, v_))

    def ink_for(accent: str) -> str:
        dark_ink = _hex(*colorsys.hsv_to_rgb(h, 0.85, 0.10))
        return _LIGHT_INK if contrast_ratio(accent, _LIGHT_INK) >= contrast_ratio(accent, dark_ink) else dark_ink

    def ok(accent: str) -> bool:
        return contrast_ratio(accent, panel) >= 3.0 and contrast_ratio(accent, ink_for(accent)) >= 4.5

    accent = make(sat, val)
    if is_dark:
        while not ok(accent) and val < 1.0:
            val = min(1.0, val + 0.02)
            accent = make(sat, val)
        while not ok(accent) and sat > 0.0:
            sat = max(0.0, sat - 0.02)
            accent = make(sat, val)
        hover = make(min(1.0, sat + 0.08), max(0.0, val - 0.04))
    else:
        while not ok(accent) and val > 0.0:
            val = max(0.0, val - 0.02)
            accent = make(sat, val)
        hover = make(min(1.0, sat + 0.03), max(0.0, val - 0.07))
    return accent, hover, ink_for(accent)


def with_accent(theme: HubTheme, accent) -> HubTheme:
    """Aplica a cor de destaque: None = identidade âmbar (o tema como está), int = matiz 0-359, str = '#RRGGBB'."""
    if accent is None:
        return theme
    if isinstance(accent, str):
        color, hover, ink = fit_accent(accent, theme.is_dark)
    else:
        color, hover, ink = derive_accent(accent, theme.is_dark)
    return replace(theme, accent=color, accent_hover=hover, ink=ink)


def resolve_theme(preference: str, accent=_UNSET) -> HubTheme:
    """
    Resolve a preferência ('system', 'light', 'dark', 'true_dark') para o tema ativo, já com a cor de destaque
    salva (ou `accent` explícito: matiz, '#RRGGBB' ou None = âmbar padrão).
    'system' segue o Windows e mapeia somente para Claro ou Escuro (cinza Fluent clássico);
    True Dark nunca é inferido, apenas escolhido explicitamente.
    """
    if preference == "system":
        sys_mode = get_windows_system_theme()
        base = THEME_DARK if sys_mode == "dark" else THEME_LIGHT
    elif preference == "true_dark":
        base = THEME_TRUE_DARK
    elif preference == LAVENDER:
        from app.core.config_manager import config_manager
        base = LAVENDER_THEMES[config_manager.get_lavender_mode()]
    elif preference == AUTUMN:
        from app.core.config_manager import config_manager
        base = autumn_theme(config_manager.get_autumn_mode(), config_manager.get_autumn_backdrop())
    elif preference == SAGE:
        from app.core.config_manager import config_manager
        base = SAGE_THEMES[config_manager.get_sage_mode()]
    elif preference == "dark":
        base = THEME_DARK
    else:
        base = THEME_LIGHT
    if accent is _UNSET:
        from app.core.config_manager import config_manager
        accent = config_manager.get_hub_accent()
    return with_accent(base, accent)


# A parte da folha que não muda com o tema. Fica na janela do Hub (e só ela): trocar a folha de um widget refaz o
# estilo de toda a descendência, então a janela nunca troca a dela; quem recebe o tema é o sidebar e cada página.
HUB_BASE_STYLESHEET = """
    * {
        font-family: 'Inter', 'Segoe UI Variable', -apple-system, sans-serif;
    }
"""


def get_hub_stylesheet(t: HubTheme) -> str:
    """
    Gera a folha de estilo (QSS) com rigor tipográfico e espacial:
    - Tipografia única: Inter, Segoe UI Variable, sans-serif.
    - Hierarquia limpa sem ruído visual.
    """
    return HUB_BASE_STYLESHEET + f"""

    /* Tooltips: pequenos, no painel do tema (o padrão do Qt herda a fonte grande e a cor do sistema) */
    QToolTip {{
        background-color: {t.menu_bg};
        color: {t.body};
        border: 1px solid {t.line};
        border-radius: 6px;
        padding: 5px 8px;
        font-size: 12px;
        font-weight: 400;
    }}

    QMainWindow, QWidget#HubShell {{
        background-color: {t.bg};
        color: {t.body};
    }}

    /* Barra lateral estilo Notion/Linear */
    QWidget#HubSidebar {{
        background-color: {t.sidebar_bg};
        border-right: {'none' if t.sidebar_bg == t.bg else '1px solid ' + t.line};
    }}

    QLabel#HubBrand {{
        color: {t.text};
        font-size: 16px;
        font-weight: 600;
        letter-spacing: -0.2px;
        padding: 6px 12px 14px 12px;
    }}

    /* Botões da barra lateral */
    QPushButton.NavButton {{
        background-color: transparent;
        color: {t.nav or t.mute};
        font-size: 13.5px;
        font-weight: 500;
        text-align: left;
        padding: 7px 12px;
        border: none;
        border-radius: 6px;
    }}

    QPushButton.NavButton[active="false"]:hover {{
        background-color: {t.panel2};
        color: {t.text};
    }}

    /* O fundo do item ativo é a pílula deslizante (TabPill) atrás dele */
    QPushButton.NavButton[active="true"] {{
        background-color: transparent;
        color: {t.text};
        font-weight: 600;
    }}

    /* Áreas de Rolagem e Conteúdo Principal: o fundo sólido vai via QPalette + autoFillBackground em BaseHubPage,
       preservando o blit nativo do backing store (background-color em QSS desligava o blit e repintava 100% da
       viewport a cada quadro da rolagem suave). No tema Outono, _backdrop_stylesheet aplica transparent. */
    QScrollArea {{
        border: none;
    }}

    QScrollArea > QWidget > QWidget {{
        color: {t.body};
    }}

    /* Títulos e Subtítulos - Proporções Notion */
    QLabel.SectionTitle {{
        color: {t.text};
        font-size: 24px;
        font-weight: 600;
        letter-spacing: -0.4px;
        margin: 0px 0px 2px 0px;
    }}

    QLabel.SectionSubtitle {{
        color: {t.mute};
        font-size: 13.5px;
        font-weight: 400;
        line-height: 1.45;
        margin: 0px 0px 12px 0px;
    }}

    /* Cards */
    QFrame.HubCard {{
        background-color: {t.panel};
        border: 1px solid {t.line};
        border-radius: 12px;
        color: {t.body};
    }}

    QFrame.HubCard QLabel {{
        color: {t.body};
    }}

    /* Divisores internos dos cards */
    QFrame.HubDivider {{
        background-color: {t.line};
        border: none;
        min-height: 1px;
        max-height: 1px;
    }}

    /* Palco decorativo da miniatura */
    QFrame.StageCard {{
        background-color: {t.stage_bg};
        border: 1px solid {t.line};
        border-radius: 8px;
    }}

    /* Chips e Botões de Filtro */
    QPushButton.Chip {{
        background-color: {t.panel};
        color: {t.body};
        border: 1px solid {t.line};
        border-radius: 6px;
        padding: 5px 12px;
        font-size: 13px;
        font-weight: 500;
    }}

    QPushButton.Chip:hover {{
        background-color: {t.panel2};
        color: {t.text};
    }}

    QPushButton.Chip[selected="true"] {{
        background-color: {t.chip_on};
        color: {t.chip_ink};
        border-color: {t.chip_on};
        font-weight: 600;
    }}

    /* Campo de busca */
    QLineEdit#SearchInput {{
        background-color: {t.panel};
        color: {t.text};
        border: 1px solid {t.line};
        border-radius: 8px;
        padding: 7px 12px;
        font-size: 13.5px;
        selection-background-color: {t.accent};
    }}

    QLineEdit#SearchInput:focus {{
        border: 1px solid {t.accent};
    }}

    /* Scrollbars elegantes e discretas */
    QScrollBar:vertical {{
        background: transparent;
        width: 6px;
        margin: 4px 2px;
    }}
    QScrollBar::handle:vertical {{
        background: {t.line};
        min-height: 20px;
        border-radius: 3px;
    }}
    QScrollBar::handle:vertical:hover {{
        background: {t.mute};
    }}
    QScrollBar::handle:vertical:disabled {{
        background: transparent;   /* faixa sempre reservada (HubScrollArea): sem nada para rolar, some o puxador */
    }}
    QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{
        height: 0px;
    }}
    QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {{
        background: none;
    }}
    """ + (_backdrop_stylesheet(t) if t.backdrop else "")


def _backdrop_stylesheet(t: HubTheme) -> str:
    """Com fundo vivo, o degradê e os pontos (components/dot_field.py) aparecem atrás de tudo: a barra lateral, a área
    de rolagem e o palco das miniaturas ficam transparentes, e o cartão é pintado pelo próprio fundo (com a cor da
    altura onde está), sem preenchimento do QSS."""
    return f"""
    QWidget#HubSidebar {{ background-color: transparent; border: none; }}
    QScrollArea, QScrollArea > QWidget, QScrollArea > QWidget > QWidget {{ background-color: transparent; }}
    QFrame.HubCard, QFrame.StageCard {{ background-color: transparent; }}
    QScrollBar::handle:vertical {{ background: {t.mute}; }}
    """
