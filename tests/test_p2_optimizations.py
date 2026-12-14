"""Testes de regressão das otimizações P2:
- Vinil: cache 2x do tonearm, disco+selo compostos e zero QSvgRenderer.render() durante o giro
- BaseMusicSkin: cadência ociosa de 20 FPS (50 ms) compartilhada entre Vinyl, FullCover e Ripple
- LayoutMotion: atalho O(1) em repouso sem alterar posições nem transições
- Hub: construção preguiçosa das 9 páginas ocultas, mantendo tema, idioma e catch-up intactos
"""

import time
from unittest import mock

import pytest
from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QImage, QPainter
from PySide6.QtWidgets import QApplication

from app.core.i18n import i18n
from app.core.refresh_rate import refresh_interval_ms
from app.hub import hub_window as hw
from app.hub.theme import THEME_DARK, THEME_LIGHT, get_hub_stylesheet
from app.widgets.music.skins.free_layout import LayoutMotion, vinyl_layout
from app.widgets.music.skins.fullcover_skin import FullCoverSkin
from app.widgets.music.skins.ripple_skin import RippleSkin
from app.widgets.music.skins.vinyl_skin import VinylMusicSkin
from test_music_carry_over import _cover
from test_music_idle_cache import _shot
from test_vblank_clock import run_loop

_app = QApplication.instance() or QApplication([])


# --- 1. Vinyl: tonearm 2x cache + combo disc + zero SVG render on spin frames ---

def test_vinyl_spin_frames_do_not_call_svg_render_after_warmup():
    with mock.patch("app.widgets.music.skins.base_skin.config_manager.set_music_card_shape"):
        sk = VinylMusicSkin(scale=0.5)
    try:
        sk.timer.stop()
        sk.on_media_updated("Midnight Drive", "Neon Harbor", True, 85.0, 243.0, _cover(), "spotify")
        sk.skip_entrance()
        sk.arm_state, sk.arm_current_angle = "on", sk.play_angle
        for _ in range(4):
            _shot(sk)
        assert sk._spin_cache.has_photo()

        with mock.patch.object(sk.svg_arm, "render", side_effect=AssertionError("svg_arm.render ao vivo")), \
                mock.patch.object(sk.svg_vinyl, "render", side_effect=AssertionError("svg_vinyl.render ao vivo")), \
                mock.patch.object(sk.svg_glare, "render", side_effect=AssertionError("svg_glare.render ao vivo")), \
                mock.patch.object(sk.svg_arm_base, "render", side_effect=AssertionError("svg_arm_base.render ao vivo")):
            for _ in range(10):
                sk.vinyl_angle = (sk.vinyl_angle + 9.0) % 360.0
                sk.current_time += 0.05
                sk._update_spin()
                _shot(sk)
    finally:
        sk.deleteLater()


@pytest.mark.parametrize("angle", [0.0, 17.7, 22.2])
@pytest.mark.parametrize("dpr", [1.0, 2.0])
def test_vinyl_cached_tonearm_matches_vector_render(angle, dpr):
    with mock.patch("app.widgets.music.skins.base_skin.config_manager.set_music_card_shape"):
        sk = VinylMusicSkin(scale=0.5)
    try:
        sk.timer.stop()
        sk.arm_current_angle = angle

        def render_arm(use_cache: bool) -> QImage:
            w, h = int(round(200 * dpr)), int(round(260 * dpr))
            img = QImage(w, h, QImage.Format.Format_ARGB32_Premultiplied)
            img.setDevicePixelRatio(dpr)
            img.fill(Qt.GlobalColor.transparent)
            p = QPainter(img)
            p.setRenderHints(QPainter.RenderHint.Antialiasing | QPainter.RenderHint.SmoothPixmapTransform)
            p.scale(sk.scale, sk.scale)
            arm_w, arm_h = 158.6, 399.3
            origin_x, origin_y = 67.34, 57.04
            p.translate(150.0, 80.0)
            p.rotate(angle)
            rect = QRectF(-origin_x, -origin_y, arm_w, arm_h)
            if use_cache:
                sk._draw_svg(p, sk.svg_arm, rect, supersample=2.0)
            else:
                sk.svg_arm.render(p, rect)
            p.end()
            return img

        # Use matching DPR during _svg_pixmap sizing
        with mock.patch.object(sk, "devicePixelRatioF", return_value=dpr):
            cached = render_arm(True)
            direct = render_arm(False)

        xb, yb = bytes(cached.constBits()), bytes(direct.constBits())
        mean_diff = sum(abs(a - b) for a, b in zip(xb, yb)) / len(xb)
        assert mean_diff < 1.0, f"mean pixel diff {mean_diff:.3f} >= 1.0"
    finally:
        sk.deleteLater()


# --- 2. BaseMusicSkin: 20 Hz idle pacing across all idle-backdrop skins ---

@pytest.mark.parametrize("skin_cls", [VinylMusicSkin, FullCoverSkin, RippleSkin])
def test_idle_backdrop_skins_pace_clock_to_20hz_and_wake_on_activity(skin_cls):
    with mock.patch("app.widgets.music.skins.base_skin.config_manager.set_music_card_shape"), \
            mock.patch("app.widgets.music.skins.base_skin.animations_enabled", return_value=True):
        sk = skin_cls(scale=0.5)
    try:
        sk.move(300, 300)   # fora de (0, 0) para o cursor fantasma do offscreen não disparar hover
        with mock.patch("app.widgets.music.skins.base_skin.animations_enabled", return_value=True):
            sk.show()
            sk._hovered = False
            sk._orb_magnet.reset()
            phase_before = sk._idle_phase_sec
            deadline = time.perf_counter() + 2.5
            while time.perf_counter() < deadline and not sk.is_idle_paced():
                run_loop(40)
            assert sk.is_idle_paced()
            assert not sk.is_dozing()
            assert sk.timer.isActive() and sk.timer.interval() == sk.IDLE_DRIFT_MS

            # Continua avançando os orbes suavemente a ~20 Hz (e não a 60 Hz)
            beats = []
            sk.timer.timeout.connect(lambda: beats.append(1))
            run_loop(500)
            assert sk._idle_phase_sec > phase_before
            assert len(beats) <= 15, f"esperava ~10 batidas em 500 ms, recebeu {len(beats)}"

            # Qualquer interação (`update()` / hover / play) acorda imediatamente para a taxa do monitor
            sk.update()
            assert not sk.is_idle_paced()
            assert sk.timer.interval() == refresh_interval_ms(sk)
    finally:
        sk.hide()
        sk.deleteLater()


# --- 3. LayoutMotion O(1) fast-path ---

def test_layout_motion_settled_fast_path_skips_spring_steps():
    motion = LayoutMotion()
    lay = vinyl_layout(960.0, 540.0)
    motion.frame(lay, True, now=1.0)
    assert not motion.busy()
    before = {k: motion.place(k) for k in lay.boxes}

    with mock.patch("app.widgets.music.skins.free_layout._Spring.step", side_effect=AssertionError("step em repouso")):
        motion.frame(lay, True, now=1.016)
    after = {k: motion.place(k) for k in lay.boxes}
    assert after == before

    # Mudança de faixa ainda ativa a mola normalmente
    tall = vinyl_layout(500.0, 728.0)
    motion.frame(tall, True, now=1.032)
    assert motion.busy()


# --- 4. Hub lazy page construction ---

def test_hub_builds_only_overview_at_startup_and_materializes_pages_on_demand():
    orig_lang = i18n.current_language
    with mock.patch.object(hw.QTimer, "singleShot"):
        win = hw.AimedgetHubWindow()
    try:
        assert win.stack.count() == 1
        assert list(win._pages_by_key.keys()) == ["ov"]

        # Troca de tema e idioma ANTES de visitar páginas ocultas: não materializa nenhuma delas
        win._apply_theme(THEME_DARK)
        new_lang = "en" if orig_lang == "pt" else "pt"
        i18n.set_language(new_lang)
        win.retranslate_ui()
        assert win.stack.count() == 1
        assert list(win._pages_by_key.keys()) == ["ov"]

        # 1ª visita a "battery": nasce já com o tema e o idioma novos
        win.sidebar.select_page("battery")
        assert win.stack.count() == 2
        assert "battery" in win._pages_by_key
        assert win.stack.currentWidget() is win.page_battery
        assert win.page_battery.styleSheet() == get_hub_stylesheet(THEME_DARK)
        assert win.page_battery._theme == THEME_DARK

        # 1ª visita a "storage": agora existem 3 páginas materializadas
        win.sidebar.select_page("storage")
        assert win.stack.count() == 3

        # Nova troca de tema: estiliza só a visível ("storage") e deixa as 2 ocultas visitadas pendentes
        win._apply_theme(THEME_LIGHT)
        assert win.page_storage.styleSheet() == get_hub_stylesheet(THEME_LIGHT)
        pending = win.pending_theme_pages()
        assert len(pending) == 2
        assert set(pending) == {win.page_overview, win.page_battery}
    finally:
        i18n.set_language(orig_lang)
        win.hide()
        win.close()
        win.deleteLater()
