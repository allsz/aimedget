"""
CollapsibleSection - recolhe/expande um bloco da página do Hub com animação (altura + fade).

Serve para esconder o que não vale para a opção escolhida (ex.: a galeria de temas quando a skin do Timer não aceita
temas), em vez de deixar um controle que não faz nada.

Como funciona (e por que assim): o conteúdo NÃO fica num layout da seção. Ele é posicionado à mão, sempre com a sua
altura natural, no topo da seção; a seção só muda a própria altura (altura natural x progresso) e o que passa dela é
cortado. Assim o conteúdo nunca é espremido nem re-quebrado durante a animação, e a seção não tem "altura mínima" que
brigue com a altura animada (era isso que fazia a página tremer). O espaço entre o bloco e o de cima (`gap`) fica DENTRO
da seção, então ao recolher nada abaixo dá o salto de um espaçamento que some de uma vez.

Durante a animação a seção pinta uma FOTO do conteúdo (tirada no início) em vez dos widgets vivos: os cards da galeria
não são repintados a cada quadro nem passam por um efeito de opacidade, que era o que rasgava a imagem (tearing).

Respeita "Efeitos de animação" do Windows (desligado = troca instantânea). Fechada, a seção fica oculta de verdade:
nada nela recebe foco nem clique.
"""

from PySide6.QtCore import QEasingCurve, QEvent, QPoint, QRectF, QSize, Qt
from PySide6.QtGui import QColor, QPainter, QPainterPath, QPen, QPixmap
from PySide6.QtWidgets import QApplication, QScrollArea, QSizePolicy, QVBoxLayout, QWidget

from app.core.clock_animation import ClockAnimation
from app.core.widget_animator import animations_enabled
from app.hub.ui_tokens import CARD_RADIUS

DURATION_MS = 420
SLIDE_PX = 8           # quanto o conteúdo "desce" para o lugar enquanto a seção abre (e sobe ao fechar). Tem de caber
                       # acima do título do cartão (o texto começa ~24 px abaixo da borda): com mais que isso o título
                       # cruzava a aresta de cima da moldura, cortado ao meio e fora do cartão (visto em gravação)
SHELL_FADE_END = 0.25       # a moldura do cartão (fundo + borda) já fica 100% visível cedo
CONTENT_FADE_START = 0.22   # o texto/conteúdo some ANTES da moldura apagar — nunca flutua fora do cartão
QWIDGETSIZE_MAX = 16777215


class CollapsibleSection(QWidget):
    def __init__(self, content: QWidget, gap: int = 0, opened: bool = True, parent: QWidget | None = None):
        super().__init__(parent)
        self._content = content
        self._gap = gap
        self._open = opened
        self._progress = 1.0 if opened else 0.0   # 0 = recolhida, 1 = aberta
        self._snapshot: QPixmap | None = None
        self._edge: QColor | None = None   # cor da borda do cartão, lida da foto (segue o tema sem saber dele)
        self._fill: QColor | None = None   # cor de fundo do cartão, para a moldura nunca sumir antes do texto
        self._steady: list[QWidget] = []   # vizinhos que NÃO podem mudar de tamanho enquanto a seção anima
        self._syncing_layout = False       # evita reentrância quando o layout ancestral re-envia Resize
        content.setParent(self)
        content.show()
        content.installEventFilter(self)   # o conteúdo cresceu/encolheu (ex.: temas importados): a seção acompanha
        self.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)

        self._anim = ClockAnimation(self)
        self._anim.setEasingCurve(QEasingCurve.Type.InOutCubic)
        self._anim.valueChanged.connect(self._on_progress)
        self._anim.finished.connect(self._on_finished)
        self._apply_height()
        if not opened:   # sem pai ainda: setVisible(True) abriria uma janela solta
            self.hide()

    # --- Estado ---

    def keep_steady(self, *widgets: QWidget):
        """Widgets vizinhos (ex.: o card de skins) que ficam com a altura travada durante a animação. Sem isso, quando
        a página não cabe na janela, o layout espreme o card de skins a cada quadro e ele "pulsa"."""
        self._steady = list(widgets)

    def is_open(self) -> bool:
        return self._open

    def is_animating(self) -> bool:
        return self._anim.state() == ClockAnimation.State.Running

    # --- Controle ---

    def set_open(self, opened: bool, animate: bool = True):
        if opened == self._open and not self.is_animating():
            return
        self._open = opened
        parent = self.parentWidget()
        can_animate = animate and animations_enabled() and parent is not None and parent.isVisible()
        if not can_animate:
            self._anim.stop()
            self._progress = 1.0 if opened else 0.0
            self._settle()
            return

        for w in self._steady:
            w.setMinimumHeight(w.height())   # só a galeria anima; o card de cima mantém o tamanho
        cur_h = self.height()
        was_animating = self.is_animating()
        self.setVisible(True)
        if parent.layout() is not None:
            parent.layout().activate()
        self._take_snapshot()
        if was_animating:
            # Se o conteúdo trocou de altura no meio da animação (ex.: outra galeria de temas),
            # recalibra _progress para continuar da altura atual na tela sem salto.
            nat_h = self._natural_height(self._width_for_measure())
            if nat_h > 0:
                self._progress = self._progress_at(cur_h / nat_h)
        # Guarda o ponto de partida ANTES de mexer na animação: no QVariantAnimation, setStartValue/setEndValue emitiam
        # valueChanged, que atualizava _progress para o valor final e deixava a abertura com 1 ms (a galeria "aparecia"
        # sem animar). A ClockAnimation não emite ali, mas o bloqueio fica: é barato e segura o mesmo contrato.
        start = self._progress
        end = 1.0 if opened else 0.0
        self._anim.stop()
        self._anim.blockSignals(True)
        self._anim.setStartValue(start)
        self._anim.setEndValue(end)
        self._anim.blockSignals(False)
        # Abre com cauda longa (OutQuint: arranca e assenta devagar); fecha mais enxuto
        self._anim.setEasingCurve(self._curve(opened))
        self._anim.setDuration(max(1, int(DURATION_MS * abs(end - start))))
        self._anim.start()

    # --- Medidas: a altura da seção é (altura natural do bloco + gap) x progresso ---

    def _natural_height(self, width: int) -> int:
        inner = max(1, width)
        if self._content.hasHeightForWidth():
            h = self._content.heightForWidth(inner)
        else:
            h = self._content.sizeHint().height()
        return max(h, self._content.minimumSizeHint().height()) + self._gap

    # Uma seção com outro movimento troca só estes três (ver components/autumn_options.py)

    def _curve(self, opened: bool) -> QEasingCurve.Type:
        return QEasingCurve.Type.OutQuint if opened else QEasingCurve.Type.InOutCubic

    def _height_fraction(self) -> float:
        """Quanto da altura natural a seção mostra no progresso atual."""
        return self._progress

    def _progress_at(self, fraction: float) -> float:
        """O progresso em que a seção mostra essa fração da altura (retomar uma animação no meio)."""
        return max(0.0, min(1.0, fraction))

    def _current_height(self, width: int) -> int:
        return int(round(self._natural_height(width) * self._height_fraction()))

    def sizeHint(self) -> QSize:
        return QSize(max(self._content.sizeHint().width(), 1), self._current_height(self._width_for_measure()))

    def _width_for_measure(self) -> int:
        return self.width() if self.width() > 1 else max(self._content.sizeHint().width(), 1)

    def _apply_height(self):
        """Altura FIXA a cada passo (mínima = máxima): o layout da página recebe um valor exato e não redistribui
        sobra de espaço de um jeito diferente a cada quadro. Sincroniza os layouts ancestrais na hora para que
        a seção, o bloco pai e os cartões abaixo sejam pintados no MESMO quadro (sem jitter nem borda dupla)."""
        h = self._current_height(self._width_for_measure())
        if h != self.height() or self.minimumHeight() != h:
            self.setFixedHeight(h)
            self._sync_ancestor_layouts()

    def _sync_ancestor_layouts(self):
        """Acomoda `skin_block`, `content_widget` e `QScrollArea` no mesmo tick de animação, evitando que o Qt
        pinte um quadro intermediário com a seção já na altura nova enquanto o bloco pai e os cards de baixo
        ainda estão na altura velha (o que cortava a borda de baixo e duplicava a borda de cima do card abaixo)."""
        parent = self.parentWidget()
        if self._syncing_layout or parent is None or not parent.isVisible():
            return
        self._syncing_layout = True
        try:
            chain: list[QWidget] = []
            w: QWidget | None = parent
            scroll: QScrollArea | None = None
            while w is not None:
                chain.append(w)
                if isinstance(w, QScrollArea):
                    scroll = w
                    break
                w = w.parentWidget()
            for _ in range(2):
                for anc in chain:
                    if anc.layout() is not None:
                        anc.layout().activate()
                    QApplication.sendPostedEvents(anc, QEvent.Type.LayoutRequest)
                    QApplication.sendPostedEvents(anc, QEvent.Type.Resize)
            if scroll is not None:
                # Força um único repaint coerente da área visível (evita blit parcial de moveRect em cards abaixo)
                scroll.viewport().update()
        finally:
            self._syncing_layout = False

    def eventFilter(self, obj, event):
        if obj is self._content and event.type() == QEvent.Type.LayoutRequest:
            self._apply_height()
            self._place_content()
        return super().eventFilter(obj, event)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._apply_height()   # a largura mudou: a galeria quebra em outro número de linhas
        self._place_content()

    def _place_content(self):
        """O conteúdo fica no topo (abaixo do gap) com a altura natural; o que passa da seção é cortado."""
        width = self.width()
        self._content.setGeometry(0, self._gap, width, max(0, self._natural_height(width) - self._gap))

    # --- Animação ---

    def invalidate_snapshot(self):
        """Descarta a foto em uso para que a próxima animação fotografe o conteúdo atualizado."""
        self._snapshot = None

    def _take_snapshot(self):
        """Foto do conteúdo na altura natural; os widgets reais ficam ocultos até a animação acabar."""
        if self._snapshot is None:
            # Mostra e acomoda o layout na largura atual antes de medir/fotografar: grids responsivos
            # que ainda estavam ocultos só recalculam colunas (e altura real) depois de receberem Resize.
            self._content.show()
            self._place_content()
            if self._content.layout() is not None:
                self._content.layout().activate()
            QApplication.sendPostedEvents(None, QEvent.Type.Resize)
            QApplication.sendPostedEvents(None, QEvent.Type.LayoutRequest)
            if self._content.layout() is not None:
                self._content.layout().activate()
            self._place_content()
            if self._content.layout() is not None:
                self._content.layout().activate()
            self._snapshot = self._content.grab()
            self._edge, self._fill = _card_colors(self._snapshot)
        self._content.hide()

    def _on_progress(self, value):
        self._progress = float(value)
        self._apply_height()
        self.update()

    def paintEvent(self, event):
        if self._snapshot is None:
            return
        visible = self.height() - self._gap
        if visible <= 0:
            return
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        prog = max(0.0, min(1.0, self._progress))
        # A moldura do cartão (fundo + borda) fica firme antes do texto aparecer e só apaga DEPOIS que o texto
        # já sumiu: em temas escuros/OLED, desbotar os dois juntos apagava o cartão antes do título branco,
        # deixando "Tema visual" flutuando fora do cartão.
        shell_fade = min(1.0, prog / SHELL_FADE_END)
        content_fade = max(0.0, min(1.0, (prog - CONTENT_FADE_START) / (1.0 - CONTENT_FADE_START)))

        frame = QRectF(0.0, float(self._gap), float(self.width()), float(visible))
        radius = min(float(CARD_RADIUS), frame.height() / 2.0, frame.width() / 2.0)

        # 1. Fundo do cartão (arredondado na altura visível)
        if self._fill is not None and shell_fade > 0.0:
            p.setOpacity(shell_fade)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(self._fill)
            p.drawRoundedRect(frame, radius, radius)

        # 2. Conteúdo (foto do cartão) deslizando e aparecendo DENTRO da moldura arredondada
        if content_fade > 0.0:
            p.setOpacity(content_fade)
            clip = QPainterPath()
            clip.addRoundedRect(frame, radius, radius)
            p.setClipPath(clip)
            offset = -int(round(SLIDE_PX * (1.0 - prog)))
            p.drawPixmap(QPoint(0, self._gap + offset), self._snapshot)
            p.setClipping(False)

        # 3. Borda do cartão redesenhada na aresta atual (mantém cantos arredondados e contorno visível)
        if self._edge is not None and shell_fade > 0.0 and frame.height() >= 2.0:
            p.setOpacity(shell_fade)
            p.setPen(QPen(self._edge, 1.0))
            p.setBrush(Qt.BrushStyle.NoBrush)
            r = max(0.0, radius - 0.5)
            p.drawRoundedRect(frame.adjusted(0.5, 0.5, -0.5, -0.5), r, r)
        p.end()

    def _on_finished(self):
        self._settle()

    def _settle(self):
        """Estado final: aberta = altura natural cheia (acompanha o conteúdo se ele crescer); fechada = oculta."""
        self._snapshot = None
        for w in self._steady:
            w.setMinimumHeight(0)
        self._apply_height()
        self.setVisible(self._open)
        if self._open:
            self._place_content()
            self._content.show()
        self._sync_ancestor_layouts()
        self.update()


def _card_colors(snapshot: QPixmap) -> tuple[QColor | None, QColor | None]:
    """Cor da borda (coluna 0) e do fundo interno do cartão fotografado. (None, None) se transparente
    (conteúdo sem cartão em volta: nada a redesenhar)."""
    image = snapshot.toImage()
    w, h = image.width(), image.height()
    if w < 1 or h < 1:
        return None, None
    mid_y = h // 2
    edge = image.pixelColor(0, mid_y)
    if edge.alpha() == 0:
        return None, None
    inset = min(w - 1, max(2, int(round(4 * snapshot.devicePixelRatio()))))
    fill = image.pixelColor(inset, mid_y)
    return edge, (fill if fill.alpha() > 0 else None)


def skin_supports_themes(specs, skin_key: str | None) -> bool:
    """A skin aceita temas visuais? Skins com arte própria declaram `supports_themes=False`."""
    spec = next((s for s in specs if s.id == skin_key), None)
    return True if spec is None else spec.supports_themes


def skin_and_theme_block(skin_card: QWidget, theme_card: QWidget, gap: int, opened: bool):
    """
    Bloco "skins + galeria de temas" das páginas de widgets (Timer, Música): a galeria fica numa seção que recolhe
    quando a skin escolhida não aceita temas. O espaço entre os dois cards fica dentro da seção, e a sobra de altura
    vai para um elástico no fim (sem ele o layout a reparte em vãos entre os cards e eles dão trancos).
    Devolve (bloco, seção).
    """
    block = QWidget()
    lay = QVBoxLayout(block)
    lay.setContentsMargins(0, 0, 0, 0)
    lay.setSpacing(0)
    lay.addWidget(skin_card)
    section = CollapsibleSection(theme_card, gap=gap, opened=opened)
    section.keep_steady(skin_card)
    lay.addWidget(section)
    lay.addStretch(1)
    return block, section
