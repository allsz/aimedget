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

from typing import Callable

from PySide6.QtCore import QEasingCurve, QEvent, QPoint, QRect, QRectF, QSize, Qt
from PySide6.QtGui import QColor, QPainter, QPainterPath, QPen, QPixmap
from PySide6.QtWidgets import QApplication, QScrollArea, QSizePolicy, QVBoxLayout, QWidget

from app.core.clock_animation import ClockAnimation
from app.core.widget_animator import animations_enabled
from app.hub.ui_tokens import CARD_RADIUS

DURATION_MS = 420
MORPH_DURATION_MS = 300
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
        self._morph: tuple[QPixmap | None, QPixmap, int, QColor | None, QColor | None] | None = None
        self._collapse_height: int | None = None   # altura inicial ao recolher saindo direto de um morph
        self._edge: QColor | None = None   # cor da borda do cartão, lida da foto (segue o tema sem saber dele)
        self._fill: QColor | None = None   # cor de fundo do cartão, para a moldura nunca sumir antes do texto
        self._steady: list[QWidget] = []   # vizinhos que NÃO podem mudar de tamanho enquanto a seção anima
        self._syncing_layout = False       # evita reentrância quando o layout ancestral re-envia Resize
        self._capturing = False            # ignora LayoutRequest enquanto mede/fotografa o conteúdo fora do ciclo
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
        if opened and self._morph is not None and self.is_animating():
            return   # já está morfeando para aberto; não interrompe a troca em curso
        self._open = opened
        parent = self.parentWidget()
        can_animate = animate and animations_enabled() and parent is not None and parent.isVisible()
        if not can_animate:
            self._anim.stop()
            self._morph = None
            self._collapse_height = None
            self._progress = 1.0 if opened else 0.0
            self._settle()
            return

        for w in self._steady:
            w.setMinimumHeight(w.height())   # só a galeria anima; o card de cima mantém o tamanho
        cur_h = self.height()
        was_animating = self.is_animating()
        was_morphing = self._morph is not None
        self.setVisible(True)
        if parent.layout() is not None:
            parent.layout().activate()
        if was_morphing and not opened:
            # Saindo direto de um morph para recolher: fotografa o quadro misturado atual na altura exata
            # para recolher de cur_h -> 0 sem salto de altura nem piscada de cartão.
            cur_frame = self._grab_current_frame()
            self._morph = None
            if cur_frame is not None and not cur_frame.isNull():
                self._snapshot = cur_frame
                self._collapse_height = cur_h
                self._progress = 1.0
            else:
                self._collapse_height = None
                self._take_snapshot()
        else:
            self._morph = None
            self._collapse_height = None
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

    def swap_content(self, mutate: Callable[[], None], animate: bool = True):
        """
        Troca o conteúdo de uma seção já aberta com morph suave (altura + crossfade entre a foto antiga e a nova),
        mantendo os widgets vivos ocultos até o fim — elimina o salto seco e o quadro rasgado/espremido ao trocar
        entre duas skins que têm cartões de altura diferente.
        """
        if not self._open:
            self._capturing = True
            try:
                mutate()
            finally:
                self._capturing = False
            self.invalidate_snapshot()
            return

        parent = self.parentWidget()
        can_animate = animate and animations_enabled() and parent is not None and parent.isVisible() and self.width() > 1
        if not can_animate:
            self._anim.stop()
            self._morph = None
            self._collapse_height = None
            self._capturing = True
            try:
                mutate()
                self._settle_content_layout()
            finally:
                self._capturing = False
            self._progress = 1.0
            self._settle()
            return

        for w in self._steady:
            w.setMinimumHeight(w.height())
        start_h = self.height()
        if self.is_animating():
            old_snap = self._grab_current_frame()
            old_edge, old_fill = self._edge, self._fill
        else:
            old_snap = self._content.grab()
            old_edge, old_fill = _card_colors(old_snap)

        self._anim.stop()
        self._content.hide()
        self._capturing = True
        try:
            mutate()
            new_snap, new_edge, new_fill = self._grab_fresh_snapshot()
        finally:
            self._capturing = False

        self._collapse_height = None
        self._morph = (old_snap, new_snap, start_h, old_fill, old_edge)
        self._snapshot = new_snap
        self._edge = new_edge or old_edge
        self._fill = new_fill or old_fill
        self._progress = 0.0
        self._anim.blockSignals(True)
        self._anim.setStartValue(0.0)
        self._anim.setEndValue(1.0)
        self._anim.blockSignals(False)
        self._anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._anim.setDuration(MORPH_DURATION_MS)
        self._anim.start()
        self.update()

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
        if self._morph is not None:
            start_h = self._morph[2]
            end_h = self._natural_height(width)
            return int(round(start_h + (end_h - start_h) * self._progress))
        if self._collapse_height is not None:
            return int(round(self._collapse_height * self._height_fraction()))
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
            if not self._capturing and not self.is_animating():
                self._place_content()
                self._apply_height()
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

    def _settle_content_layout(self):
        """Mostra e acomoda o conteúdo na largura atual (2 passes para grids responsivos e labels com wordWrap)."""
        self._content.show()
        for _ in range(2):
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

    def _grab_fresh_snapshot(self) -> tuple[QPixmap, QColor | None, QColor | None]:
        """Acomoda o conteúdo na largura/altura natural, fotografa e o esconde de novo (sem pintar no ecrã)."""
        self._settle_content_layout()
        snap = self._content.grab()
        edge, fill = _card_colors(snap)
        self._content.hide()
        return snap, edge, fill

    def _grab_current_frame(self) -> QPixmap | None:
        """Captura exatamente o que a seção está pintando agora (sem filhos), útil ao interromper um morph."""
        vis_h = self.height() - self._gap
        if self.width() <= 0 or vis_h <= 0:
            return None
        dpr = self.devicePixelRatioF() or 1.0
        pm = QPixmap(max(1, int(round(self.width() * dpr))), max(1, int(round(vis_h * dpr))))
        pm.setDevicePixelRatio(dpr)
        pm.fill(Qt.GlobalColor.transparent)
        self.render(pm, QPoint(0, 0), QRect(0, self._gap, self.width(), vis_h), QWidget.RenderFlag(0))
        return pm

    def _take_snapshot(self):
        """Foto do conteúdo na altura natural; os widgets reais ficam ocultos até a animação acabar."""
        if self._snapshot is None:
            self._capturing = True
            try:
                self._snapshot, self._edge, self._fill = self._grab_fresh_snapshot()
            finally:
                self._capturing = False
        else:
            self._content.hide()

    def _on_progress(self, value):
        self._progress = float(value)
        self._apply_height()
        self.update()

    def paintEvent(self, event):
        if self._morph is not None:
            self._paint_morph()
            return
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

    def _paint_morph(self):
        """Fade-through + morph de altura dentro de uma única moldura arredondada firme (sem texto sobreposto)."""
        assert self._morph is not None
        old_snap, new_snap, _start_h, old_fill, old_edge = self._morph
        visible = self.height() - self._gap
        if visible <= 0:
            return
        prog = max(0.0, min(1.0, self._progress))
        w = float(self.width())
        frame = QRectF(0.0, float(self._gap), w, float(visible))
        radius = min(float(CARD_RADIUS), frame.height() / 2.0, frame.width() / 2.0)
        fill = _lerp_color(old_fill, self._fill, prog)
        edge = _lerp_color(old_edge, self._edge, prog)

        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)

        # 1. Fundo sólido do cartão na altura atual (nunca pisca nem desbota durante a troca)
        if fill is not None:
            p.setOpacity(1.0)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(fill)
            p.drawRoundedRect(frame, radius, radius)

        # 2. Fade-through dentro da moldura (inset de 1.5 px evita borda interna duplicada)
        inset = 1.5 if fill is not None else 0.0
        frame_inner = frame.adjusted(inset, inset, -inset, -inset)
        if frame_inner.width() > 0 and frame_inner.height() > 0:
            r_in = max(0.0, radius - inset)
            frame_clip = QPainterPath()
            frame_clip.addRoundedRect(frame_inner, r_in, r_in)

            # 2a. Conteúdo antigo sai rápido (0.00 -> 0.40) com leve subida de 4 px
            if old_snap is not None and not old_snap.isNull() and prog < 0.40:
                t_out = prog / 0.40
                old_alpha = 1.0 - t_out
                dy_out = -int(round(4.0 * t_out))
                old_h = old_snap.height() / (old_snap.devicePixelRatio() or 1.0)
                old_rect = QRectF(0.0, float(self._gap + dy_out), w, old_h).adjusted(inset, inset, -inset, -inset)
                if old_rect.height() > 0 and old_alpha > 0.0:
                    old_r = min(r_in, old_rect.height() / 2.0, old_rect.width() / 2.0)
                    old_clip = QPainterPath()
                    old_clip.addRoundedRect(old_rect, old_r, old_r)
                    p.save()
                    p.setClipPath(frame_clip.intersected(old_clip))
                    p.setOpacity(old_alpha)
                    p.drawPixmap(QPoint(0, self._gap + dy_out), old_snap)
                    p.restore()

            # 2b. Conteúdo novo entra limpo (0.30 -> 1.00) assentando 4 px no lugar
            if prog > 0.30:
                t_in = (prog - 0.30) / 0.70
                new_alpha = t_in
                dy_in = int(round(4.0 * (1.0 - t_in)))
                new_h = new_snap.height() / (new_snap.devicePixelRatio() or 1.0)
                new_rect = QRectF(0.0, float(self._gap + dy_in), w, new_h).adjusted(inset, inset, -inset, -inset)
                if new_rect.height() > 0 and new_alpha > 0.0:
                    new_r = min(r_in, new_rect.height() / 2.0, new_rect.width() / 2.0)
                    new_clip = QPainterPath()
                    new_clip.addRoundedRect(new_rect, new_r, new_r)
                    p.save()
                    p.setClipPath(frame_clip.intersected(new_clip))
                    p.setOpacity(new_alpha)
                    p.drawPixmap(QPoint(0, self._gap + dy_in), new_snap)
                    p.restore()

        # 3. Borda nítida de 1 px na moldura animada
        if edge is not None and frame.height() >= 2.0:
            p.setOpacity(1.0)
            p.setPen(QPen(edge, 1.0))
            p.setBrush(Qt.BrushStyle.NoBrush)
            r = max(0.0, radius - 0.5)
            p.drawRoundedRect(frame.adjusted(0.5, 0.5, -0.5, -0.5), r, r)
        p.end()

    def _on_finished(self):
        self._settle()

    def _settle(self):
        """Estado final: aberta = altura natural cheia (acompanha o conteúdo se ele crescer); fechada = oculta."""
        self._morph = None
        self._collapse_height = None
        self._snapshot = None
        for w in self._steady:
            w.setMinimumHeight(0)
        if self._open:
            self._place_content()
            self._content.show()
        self._apply_height()
        self.setVisible(self._open)
        self._sync_ancestor_layouts()
        self.update()


def _lerp_color(a: QColor | None, b: QColor | None, t: float) -> QColor | None:
    if a is None:
        return b
    if b is None:
        return a
    return QColor(
        int(round(a.red() + (b.red() - a.red()) * t)),
        int(round(a.green() + (b.green() - a.green()) * t)),
        int(round(a.blue() + (b.blue() - a.blue()) * t)),
        int(round(a.alpha() + (b.alpha() - a.alpha()) * t)),
    )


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
    Bloco "skins + galeria de temas" das páginas de widgets (Clima, Desempenho, Timer, Música): a galeria fica numa
    seção que recolhe quando a skin escolhida não aceita temas. O espaço entre os dois cards fica dentro da seção, e
    a sobra de altura vai para um elástico no fim (sem ele o layout a reparte em vãos entre os cards e eles dão
    trancos). Escolher um tema atualiza as miniaturas das skins (`skin_previews.link_skin_previews`).
    Devolve (bloco, seção).
    """
    block = QWidget()
    lay = QVBoxLayout(block)
    lay.setContentsMargins(0, 0, 0, 0)
    lay.setSpacing(0)
    lay.addWidget(skin_card)
    section = CollapsibleSection(theme_card, gap=gap, opened=opened)
    section.keep_steady(skin_card)
    # Toda página com skins + temas: escolher um tema dissolve as miniaturas das skins que mudaram (skin_previews.py)
    from app.hub.components.skin_previews import link_skin_previews
    link_skin_previews(skin_card, theme_card)
    lay.addWidget(section)
    lay.addStretch(1)
    return block, section


class CollapsibleDeck(CollapsibleSection):
    """
    Seção recolhível com múltiplos cartões nomeados (ex.: Padrão vs Nothing Dot no Timer, Nothing Dot vs Meia-noite
    no Clima, Nothing Dot vs Mínima no Desempenho):
    - `set_active(None)`: recolhe mantendo o cartão atual intacto na foto (sem salto antes de encolher).
    - Fechada -> chave X: ativa X e expande suavemente.
    - Aberta (chave A) -> chave B: morph suave de altura + crossfade no lugar (sem rasgar nem empilhar dois cartões).
    """

    def __init__(self, cards: dict[str, QWidget], gap: int = 0, active_key: str | None = None,
                 parent: QWidget | None = None):
        self._cards: dict[str, QWidget] = dict(cards)
        self._active_key: str | None = active_key if active_key in self._cards else None
        host = QWidget()
        lay = QVBoxLayout(host)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)
        for key, card in self._cards.items():
            lay.addWidget(card)
            if key != self._active_key:
                card.hide()
        super().__init__(host, gap=gap, opened=(self._active_key is not None), parent=parent)

    def active_key(self) -> str | None:
        return self._active_key

    def _show_only(self, key: str):
        self._active_key = key
        for k, card in self._cards.items():
            card.setVisible(k == key)

    def set_active(self, key: str | None, animate: bool = True):
        if key is None or key not in self._cards:
            self.set_open(False, animate=animate)
            return
        if key == self._active_key:
            self.set_open(True, animate=animate)
            return
        if self.is_open():
            self.swap_content(lambda: self._show_only(key), animate=animate)
        else:
            self._show_only(key)
            self.invalidate_snapshot()
            self.set_open(True, animate=animate)


def skin_and_theme_deck(skin_card: QWidget, cards: dict[str, QWidget], gap: int, active_key: str | None):
    """Mesmo bloco de `skin_and_theme_block`, mas com um `CollapsibleDeck` para páginas com mais de um cartão por skin."""
    block = QWidget()
    lay = QVBoxLayout(block)
    lay.setContentsMargins(0, 0, 0, 0)
    lay.setSpacing(0)
    lay.addWidget(skin_card)
    deck = CollapsibleDeck(cards, gap=gap, active_key=active_key)
    deck.keep_steady(skin_card)
    from app.hub.components.skin_previews import link_skin_previews
    link_skin_previews(skin_card, deck._content)
    lay.addWidget(deck)
    lay.addStretch(1)
    return block, deck
