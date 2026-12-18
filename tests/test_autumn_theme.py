"""Tema Outono: paletas, cor de destaque própria, campo de pontos, opções (Pour) e troca de tema."""

import unittest
from unittest import mock

from PySide6.QtCore import QPointF, QRectF, QSize
from PySide6.QtGui import QColor, QPainter, QPixmap
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QVBoxLayout, QWidget

from app.core import theme_crossfade as tc
from app.core.config_manager import config_manager
from app.hub import hub_window
from app.hub.backdrop import BACKDROPS, FULL, NIGHT, ramp_for
from app.hub.components import autumn_options as ao, collapsible_section as cs, dot_field as df, tab_pill
from app.hub.components.autumn_options import AutumnOptions
from app.hub.components.dot_field import DotGrid
from app.hub.hub_window import AimedgetHubWindow
from app.hub.theme import (
    AUTUMN, AUTUMN_THEMES, LAVENDER, LAVENDER_THEMES, SAGE, SAGE_THEMES, THEME_AUTUMN_DARK, THEME_AUTUMN_LIGHT, THEME_DARK,
    THEME_LIGHT, THEME_TRUE_DARK, autumn_theme, default_accent, get_hub_stylesheet,
    icon_accent, resolve_theme,
)

app = QApplication.instance() or QApplication([])


def _luminance(color: str) -> float:
    out = []
    for c in QColor(color).getRgbF()[:3]:
        out.append(c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4)
    return 0.2126 * out[0] + 0.7152 * out[1] + 0.0722 * out[2]


def _contrast(a: str, b: str) -> float:
    hi, lo = sorted((_luminance(a), _luminance(b)), reverse=True)
    return (hi + 0.05) / (lo + 0.05)


def _animations(test: unittest.TestCase, on: bool):
    for mod in (df, ao, cs, tc, hub_window, tab_pill):
        patcher = mock.patch.object(mod, "animations_enabled", return_value=on)
        patcher.start()
        test.addCleanup(patcher.stop)


def _keep_config(test: unittest.TestCase):
    """O teste mexe numa cópia da seção do Hub, sem gravar em disco."""
    hub = dict(config_manager._data.get("hub", {}))
    patcher = mock.patch.object(config_manager, "_save")
    patcher.start()

    def restore():
        patcher.stop()
        config_manager._data["hub"] = hub

    test.addCleanup(restore)
    config_manager._data["hub"] = dict(hub)
    for key in ("accent_color", "accent_hue", "autumn_accent_color", "autumn_accent_hue", "autumn_mode",
                "autumn_backdrop", "sage_mode", "sage_accent_color", "sage_accent_hue", "lavender_mode"):
        config_manager._data["hub"].pop(key, None)


def _drive(card, *sections) -> list[int]:
    """Avança as seções à mão, passo a passo (não depende da velocidade do PC), e devolve as alturas do cartão."""
    running = [s for s in sections if s.is_animating()]
    for section in running:
        section._anim.pause()
    seen = [card.height()]
    for ms in range(10, 440, 10):
        for section in running:
            section._anim.setCurrentTime(min(ms, section._anim.duration() - 1))
        seen.append(card.height())
    for section in running:
        section._anim.resume()
    for _ in range(600):
        if not any(section.is_animating() for section in running):
            break
        QTest.qWait(10)
    QTest.qWait(20)
    seen.append(card.height())
    return seen


def _paint_minimal_weather(p, theme):
    from app.widgets.weather import font_skins
    from app.widgets.weather.card_painter import paint_card
    from app.widgets.weather.specs import mock_state
    state = mock_state("", font_skins.MINIMAL_SKIN)
    state.preview_hover = False
    paint_card(p, QRectF(0, 0, 140, 126), state, 0.0, hub_theme=theme, shape=(280.0, 252.0))


def _paint_minimal_perf(p, theme):
    from app.widgets.performance.card_painter import paint_performance_card
    from app.widgets.performance.specs import mock_state
    paint_performance_card(p, QRectF(0, 0, 140, 126), mock_state("minimal"), hub_theme=theme, shape=(280.0, 252.0))


class PaletteTests(unittest.TestCase):
    def test_every_mode_and_backdrop_has_a_ramp(self):
        for mode in AUTUMN_THEMES:
            for backdrop in BACKDROPS:
                theme = autumn_theme(mode, backdrop)
                ramp = ramp_for(theme.mode, theme.backdrop)
                self.assertIsNotNone(ramp)
                self.assertEqual(theme.titlebar, ramp.bg[0][1])   # a barra de título continua o degradê

    def test_text_is_readable_on_cards(self):
        for theme in AUTUMN_THEMES.values():
            for ink in (theme.text, theme.body, theme.mute):
                self.assertGreaterEqual(_contrast(ink, theme.panel), 4.5, (theme.mode, ink))
            self.assertGreaterEqual(_contrast(theme.ink, theme.accent), 4.5, theme.mode)
            self.assertGreaterEqual(_contrast(theme.pill_ink, theme.pill), 4.5, theme.mode)

    def test_every_widget_uses_the_theme_widget_color(self):
        """Escuro: fundo do app; claro: cor dos cartões. Vale para todo widget que segue o app, em todo tema."""
        from app.core.app_theme import keylock_theme_from_hub, minimal_mixer_theme_from_hub, mixer_theme_from_hub
        from app.core.nothing_theme import APP_NOTHING_THEME, resolve_nothing_theme
        from app.widgets.battery.card_painter import PALETTES as battery
        from app.widgets.file_tray.card_painter import PALETTES as file_tray
        from app.widgets.music.skins.idle_backdrop import idle_backdrop_palette
        from app.widgets.storage.card_painter import PALETTES as storage
        from app.widgets.timer import theme as timer_theme
        from app.widgets.timer.skins.nothing_dot_skin import _resolve_nothing_colors
        from app.widgets.timer.skins.skin import TimerState, paint_windows_timer
        keys = {THEME_TRUE_DARK.mode: "black"}
        for theme in (THEME_LIGHT, THEME_DARK, THEME_TRUE_DARK, *AUTUMN_THEMES.values(),
                      *SAGE_THEMES.values(), *LAVENDER_THEMES.values()):
            with self.subTest(theme.mode):
                # Temas do usuário podem pôr o fundo próprio (own_widget_bg); os embutidos seguem a regra
                rule = theme.own_widget_bg or (theme.bg if theme.is_dark else theme.panel)
                want = QColor(rule).name()
                img = QPixmap(164, 164).toImage()
                img.fill(0)
                p = QPainter(img)
                paint_windows_timer(p, QRectF(0, 0, 164, 164), TimerState(), theme)
                p.end()
                key = keys.get(theme.mode, theme.mode)
                dot = _resolve_nothing_colors(theme, timer_theme.app_timer_theme())
                minimal = {}
                for name, paint in (("minimal weather", _paint_minimal_weather), ("minimal perf", _paint_minimal_perf)):
                    m_img = QPixmap(140, 126).toImage()
                    m_img.fill(0)
                    mp = QPainter(m_img)
                    paint(mp, theme)
                    mp.end()
                    minimal[name] = m_img.pixelColor(70, 14)
                found = {
                    "mixer": mixer_theme_from_hub(theme).card_bg, "keylock": keylock_theme_from_hub(theme).card_bg,
                    "minimal mixer": minimal_mixer_theme_from_hub(theme).card_bg,
                    "dots": resolve_nothing_theme(APP_NOTHING_THEME, theme).card_bg, "dot timer": dot["card_bg"],
                    "timer": img.pixelColor(30, 140), "music": idle_backdrop_palette(theme).base,
                    "battery": battery[key].surface, "storage": storage[theme.mode].surface,
                    "file_tray": file_tray[theme.mode].surface, **minimal,
                }
                self.assertEqual({k: c.name() for k, c in found.items()}, dict.fromkeys(found, want))
                self.assertNotEqual(dot["screen_top"].name(), want)   # a tela aparece dentro do cartão

    def test_the_icon_follows_the_theme_accent(self):
        for theme in (*LAVENDER_THEMES.values(), *AUTUMN_THEMES.values(), *SAGE_THEMES.values()):
            self.assertEqual(icon_accent(theme, None), theme.accent)
            self.assertEqual(icon_accent(theme, "#3366FF"), "#3366FF")
        for theme in (THEME_LIGHT, THEME_DARK, THEME_TRUE_DARK):
            self.assertIsNone(icon_accent(theme, None))   # âmbar oficial

    def test_a_custom_timer_card_color_wins(self):
        from app.widgets.timer.theme import TimerTheme
        for base in (THEME_DARK, THEME_LIGHT):
            themed = TimerTheme(colors=(("panel", QColor("#f3ecff")),)).apply_to(base)
            self.assertEqual(QColor(themed.widget_bg), QColor("#f3ecff"))

    def test_sage_and_lavender_text_is_readable(self):
        for theme in (*SAGE_THEMES.values(), *LAVENDER_THEMES.values()):
            for ink, back in ((theme.text, theme.panel), (theme.body, theme.panel), (theme.mute, theme.panel),
                              (theme.mute, theme.panel2), (theme.nav or theme.mute, theme.sidebar_bg),
                              (theme.text, theme.bg), (theme.ink, theme.accent), (theme.pill_ink, theme.pill)):
                self.assertGreaterEqual(_contrast(ink, back), 4.5, (theme.mode, ink, back))
            self.assertNotIn(theme.switch_off, (theme.panel, theme.bg))   # o interruptor desligado aparece

    def test_sidebar_labels_are_readable_over_the_gradient_even_in_a_short_window(self):
        for theme in AUTUMN_THEMES.values():
            for backdrop in BACKDROPS:
                for height in (540, 680, 1100):
                    grid = DotGrid(nav_safe=True)
                    grid.set_size(QSize(1000, height))
                    grid.set_ramp(ramp_for(theme.mode, backdrop))
                    for y in range(60, 430, 10):
                        tone = round(grid.position(y) * (df.STEPS - 1))
                        ratio = _contrast(theme.mute, grid._bg[tone].name())
                        self.assertGreaterEqual(ratio, 4.5, (theme.mode, backdrop, height, y))

    def test_only_the_backdrop_themes_get_the_transparent_style(self):
        self.assertIn("QFrame.StageCard { background-color: transparent; }", get_hub_stylesheet(THEME_AUTUMN_DARK))
        self.assertNotIn("QFrame.StageCard { background-color: transparent; }",
                         get_hub_stylesheet(resolve_theme("dark")))


class AccentTests(unittest.TestCase):
    def setUp(self):
        _keep_config(self)

    def test_the_first_time_uses_the_brown_and_leaving_restores_the_other_color(self):
        config_manager.set_hub_theme("dark")
        config_manager.set_hub_accent("#3366FF")
        config_manager.set_hub_theme(AUTUMN)
        self.assertIsNone(config_manager.get_hub_accent())
        self.assertEqual(resolve_theme(AUTUMN).accent, THEME_AUTUMN_DARK.accent)
        config_manager.set_hub_theme("dark")
        self.assertEqual(config_manager.get_hub_accent(), "#3366FF")

    def test_a_color_chosen_in_autumn_stays_in_autumn(self):
        config_manager.set_hub_theme(AUTUMN)
        config_manager.set_hub_accent("#CC4488")
        config_manager.set_hub_theme("light")
        self.assertIsNone(config_manager.get_hub_accent())
        config_manager.set_hub_theme(AUTUMN)
        self.assertEqual(config_manager.get_hub_accent(), "#CC4488")
        config_manager.set_hub_accent(None)
        self.assertIsNone(config_manager.get_hub_accent())

    def test_each_mode_has_its_brown(self):
        self.assertEqual(default_accent(THEME_AUTUMN_LIGHT), "#A45631")
        self.assertEqual(default_accent(THEME_AUTUMN_DARK), "#EAC08C")


class DotGridTests(unittest.TestCase):
    def setUp(self):
        self.grid = DotGrid()
        self.grid.set_size(QSize(600, 500))
        self.grid.set_ramp(ramp_for("autumn_dark", FULL))

    def _settle(self, seconds=3.0):
        for i in range(int(seconds / 0.008)):
            if not self.grid.step(0.008):
                return i
        self.fail("os pontos não assentaram")

    def test_cells_built_by_row_and_column_match_the_per_dot_rule(self):
        """A grade é montada por linha e coluna (rápida no redimensionamento); o resultado é o da regra ponto a ponto."""
        for size, dim, nav in ((QSize(600, 500), QRectF(), False), (QSize(1100, 420), QRectF(0, 30, 180, 260), True),
                               (QSize(37, 23), QRectF(5, 5, 10, 10), False)):
            grid = DotGrid(nav_safe=nav)
            grid.set_size(size)
            grid.set_ramp(ramp_for("autumn_dark", FULL))
            grid.set_dim(dim)
            expected = [(x, y, grid._tone(x, y), dim.contains(x, y)) for _x0, _y0, _t, _d in grid.cells()
                        for x, y in [(_x0, _y0)]]
            self.assertEqual(grid.cells(), expected, size)

    def test_dragging_the_edge_reuses_the_ready_image_and_settles_the_tones_after(self):
        """Arrastar a borda do Hub não refaz a camada de losangos a cada passo; os tons da altura final vêm depois."""
        grid = DotGrid(nav_safe=True, overscan=df.OVERSCAN_PX)
        grid.set_ramp(ramp_for("autumn_dark", FULL))
        grid.set_size(QSize(1000, 700))
        full = grid.plain_pixmap(1.0) and grid._full
        grid.set_size(QSize(1080, 700))                     # só a largura, dentro da sobra: nada a refazer
        grid._ensure(1.0)
        self.assertIs(grid._full, full)
        self.assertFalse(grid.is_stale())
        grid.set_size(QSize(1080, 690))                     # a altura mudou: tons para depois
        grid._ensure(1.0)
        self.assertIs(grid._full, full)
        self.assertTrue(grid.is_stale())
        self.assertTrue(grid.refresh())                     # fim do arrasto
        grid._ensure(1.0)
        self.assertIsNot(grid._full, full)
        exact = DotGrid(nav_safe=True)
        exact.set_ramp(ramp_for("autumn_dark", FULL))
        exact.set_size(QSize(1080, 690))
        mine = {(x, y): tone for x, y, tone, _d in grid.cells()}
        self.assertTrue(all(mine[(x, y)] == tone for x, y, tone, _d in exact.cells()))   # tons da altura final
        grid.set_size(QSize(1400, 690))                     # passou da sobra: grade nova
        self.assertGreaterEqual(grid._grid_size.width(), 1400 + df.OVERSCAN_PX)

    def test_hub_backdrop_settles_the_tones_after_a_resize(self):
        shell = QWidget()
        from PySide6.QtWidgets import QStackedWidget
        sidebar, stack = QWidget(shell), QStackedWidget(shell)
        stack.addWidget(QWidget())
        shell.resize(900, 600)
        shell.show()                                       # escondido, o Qt guarda o Resize para quando mostrar
        self.addCleanup(shell.close)
        field = df.DotField(shell, sidebar, stack)
        field.set_theme(THEME_AUTUMN_DARK)
        shell.resize(900, 580)
        self.assertTrue(field.grid.is_stale() and field._settle.isActive())
        QTest.qWait(df.SETTLE_MS + 80)
        self.assertFalse(field.grid.is_stale())

    def test_dots_part_away_from_the_pointer_and_come_back(self):
        self.grid.pointer = (300.0, 250.0)
        self.grid.step(0.008)
        near = next(i for i in self.grid.active if 10 < self.grid.center(i)[0] - 300 < 40
                    and abs(self.grid.center(i)[1] - 250) < 10)
        self.assertLess(abs(self.grid.active[near][0]), 5.0)   # começa a andar, não pula
        self._settle()
        self.assertGreater(self.grid.active[near][0], 5.0)     # afastou-se para a direita
        self.assertGreater(self.grid.active[near][4], 0.1)     # e acendeu
        self.grid.pointer = None
        self._settle()
        self.assertEqual(self.grid.active, {})
        self.assertTrue(self.grid.dirty_rect().isEmpty())

    def test_without_animations_the_dots_only_light_up(self):
        self.grid.pointer = (300.0, 250.0)
        self.grid.snap()
        self.assertTrue(self.grid.active)
        for s in self.grid.active.values():
            self.assertEqual(s[:4], [0.0, 0.0, 0.0, 0.0])
        self.grid.pointer = None
        self.grid.snap()
        self.assertEqual(self.grid.active, {})

    def test_the_spring_does_not_depend_on_the_frame_rate(self):
        def run(dt, steps):
            x, v = 10.0, 0.0
            xx, xv, vx, vv = df.spring_step(dt)
            for _ in range(steps):
                x, v = xx * x + xv * v, vx * x + vv * v
            return x
        self.assertAlmostEqual(run(0.016, 10), run(0.008, 20), places=6)

    def test_only_the_moved_dots_change_in_the_picture(self):
        def shot():
            pm = QPixmap(600, 500)
            p = QPainter(pm)
            self.grid.paint(p, QRectF(0, 0, 600, 500), 1.0)
            p.end()
            return pm.toImage()
        still = shot()
        self.grid.pointer = (300.0, 350.0)
        self._settle()
        moved = shot()
        self.assertNotEqual(still, moved)
        self.assertEqual(still.copy(0, 0, 600, 180), moved.copy(0, 0, 600, 180))
        self.grid.pointer = None
        self._settle()
        self.assertEqual(shot(), still)


def _options(opened=False, on_mode=None, on_backdrop=None):
    host = QWidget()
    lay = QVBoxLayout(host)
    opt = AutumnOptions("dark", FULL, on_mode or (lambda m: None), on_backdrop or (lambda b: None),
                        THEME_AUTUMN_DARK, opened=opened)
    lay.addWidget(opt)
    lay.addStretch(1)
    host.resize(720, 500)
    host.show()
    QTest.qWait(1)
    return host, opt


class OptionsTests(unittest.TestCase):
    def _heights(self, opt, limit_ms=3000):
        seen, waited = [opt.height() if opt.isVisible() else 0], 0
        while opt.is_animating() and waited < limit_ms:
            QTest.qWait(8)
            waited += 8
            seen.append(opt.height() if opt.isVisible() else 0)
        return seen

    def test_pour_opens_and_closes_without_a_bounce(self):
        _animations(self, True)
        host, opt = _options()
        opt.set_open(True)
        self.assertTrue(opt.is_animating())
        seen = self._heights(opt)
        self.assertEqual(seen, sorted(seen))
        self.assertGreater(len(set(seen)), 4)          # animou, não pulou
        self.assertTrue(opt.thumbs[FULL].isVisible())
        self.assertEqual(opt._parts, [])
        full = opt.height()
        opt.set_open(False)
        seen = self._heights(opt)
        self.assertEqual(seen, sorted(seen, reverse=True))
        self.assertFalse(opt.isVisible())
        self.assertGreater(full, 150)

    def test_reversing_midway_continues_from_the_same_height(self):
        _animations(self, True)
        _host, opt = _options()
        opt.set_open(True)
        while opt._progress < 0.2 and opt.is_animating():
            QTest.qWait(8)
        before = opt.height()
        opt.set_open(False)
        self.assertLess(abs(opt.height() - before), 30)
        seen = self._heights(opt)
        self.assertEqual(seen, sorted(seen, reverse=True))

    def test_without_animations_it_is_instant(self):
        _animations(self, False)
        _host, opt = _options()
        opt.set_open(True)
        self.assertFalse(opt.is_animating())
        self.assertTrue(opt.thumbs[NIGHT].isVisible())
        opt.set_open(False)
        self.assertFalse(opt.isVisible())

    def test_picking_tells_the_hub_only_when_something_changed(self):
        _animations(self, False)
        modes, backs = [], []
        _host, opt = _options(True, modes.append, backs.append)
        opt.thumbs[FULL].click()
        opt.mode_group.button("autumn_dark").click()
        self.assertEqual((modes, backs), ([], []))
        opt.thumbs[NIGHT].click()
        opt.mode_group.button("autumn_oled").click()
        self.assertEqual((modes, backs), (["true_dark"], [NIGHT]))
        self.assertTrue(opt.thumbs[NIGHT].isChecked())
        self.assertFalse(opt.thumbs[FULL].isChecked())

    def test_thumb_dots_move_and_the_clock_stops(self):
        _animations(self, True)
        _host, opt = _options(True)
        thumb = opt.thumbs[FULL]
        thumb._point(QPointF(60, 60))
        self.assertTrue(thumb.is_animating())
        thumb._point(None)
        for _ in range(300):
            if not thumb.is_animating():
                break
            QTest.qWait(10)
        self.assertFalse(thumb.is_animating())


class HubTests(unittest.TestCase):
    def setUp(self):
        _keep_config(self)
        config_manager.set_hub_theme("dark")
        self.win = AimedgetHubWindow()
        self.addCleanup(self._close)
        self.win.resize(1020, 760)

    def _close(self):
        self.win.hide()
        self.win.deleteLater()

    def _open(self, animated: bool):
        _animations(self, animated)
        self.win.show()
        self.win.sidebar.select_page("gen")
        QTest.qWait(30)

    def _pick(self, mode):
        self.win.page_gen._theme_group.button(mode).click()

    def test_picking_autumn_switches_the_accent_and_shows_the_field(self):
        self._open(False)
        self._pick(AUTUMN)
        self.assertEqual(self.win._current_theme.accent, THEME_AUTUMN_DARK.accent)
        self.assertEqual(self.win.page_gen.accent_edit.text(), THEME_AUTUMN_DARK.accent)
        self.assertTrue(self.win.dot_field.isVisible())
        self.assertTrue(self.win.page_gen.autumn_options.isVisible())
        self._pick("light")
        self.assertFalse(self.win.dot_field.isVisible())
        self.assertEqual(self.win.dot_field._watched, {})
        self.assertFalse(self.win.page_gen.autumn_options.isVisible())

    def test_switching_theme_or_mode_recolors_the_app_icon(self):
        from app.hub import hub_icon
        self.addCleanup(hub_icon.set_icon_accent, None)
        self._open(False)
        self._pick(SAGE)
        options = self.win.page_gen.sage_options
        for mode in ("light", "dark"):
            options.mode_group.button("sage_" + mode).click()
            self.assertEqual(hub_icon._accent, SAGE_THEMES[mode].accent)
        self._pick("dark")
        self.assertIsNone(hub_icon._accent)

    def test_mode_and_backdrop_change_the_hub_and_are_remembered(self):
        self._open(False)
        self._pick(AUTUMN)
        options = self.win.page_gen.autumn_options
        options.mode_group.button("autumn_light").click()
        options.thumbs[NIGHT].click()
        self.assertEqual(self.win._current_theme.mode, "autumn_light")
        self.assertEqual(self.win._current_theme.backdrop, NIGHT)
        self.assertEqual((config_manager.get_autumn_mode(), config_manager.get_autumn_backdrop()), ("light", NIGHT))
        self.assertEqual(resolve_theme(AUTUMN), self.win._current_theme)

    def test_a_custom_color_survives_the_visit_to_autumn(self):
        config_manager.set_hub_accent("#3366FF")
        self.win._pending_accent = "#3366FF"
        self.win.page_gen.use_accent("#3366FF")
        self._open(False)
        self._pick("dark")
        self._pick(AUTUMN)
        self.assertFalse(self.win.page_gen.accent_entry.reset_shown())
        self.assertEqual(self.win._current_theme.accent, THEME_AUTUMN_DARK.accent)
        self._pick("dark")
        self.assertEqual(self.win.page_gen.accent_edit.text(), "#3366FF")

    def test_the_card_never_shrinks_and_grows_back_while_the_options_open(self):
        self._open(True)
        card = self.win.page_gen._general_card
        self._pick(AUTUMN)
        layer = self.win.shell._theme_crossfade
        self.assertIsNotNone(layer.split)
        seen = _drive(card, self.win.page_gen.autumn_options)
        self.assertEqual(seen, sorted(seen))
        self.assertGreater(len(set(seen)), 4)

    def test_sage_has_its_accent_modes_and_no_field(self):
        self._open(False)
        self._pick(SAGE)
        page = self.win.page_gen
        self.assertEqual(self.win._current_theme.accent, SAGE_THEMES["light"].accent)
        self.assertTrue(page.sage_options.isVisible())
        self.assertFalse(page.autumn_options.isVisible())
        self.assertFalse(self.win.dot_field.isVisible())
        page.sage_options.mode_group.button("sage_dark").click()
        self.assertEqual(self.win._current_theme, resolve_theme(SAGE))
        self.assertEqual((self.win._current_theme.mode, config_manager.get_sage_mode()), ("sage_dark", "dark"))
        config_manager.set_hub_accent("#CC4488")
        self._pick(AUTUMN)
        self.assertEqual(self.win._current_theme.accent, THEME_AUTUMN_DARK.accent)
        self._pick(SAGE)
        self.assertEqual(config_manager.get_hub_accent(), "#CC4488")

    def test_going_between_autumn_and_sage_never_bounces_the_card(self):
        self._open(True)
        page, card = self.win.page_gen, self.win.page_gen._general_card
        self._pick(AUTUMN)
        _drive(card, page.autumn_options)
        for pick, down in ((SAGE, True), (AUTUMN, False)):
            self._pick(pick)
            seen = _drive(card, page.autumn_options, page.sage_options)
            self.assertGreater(len(set(seen)), 4)
            # 2 px: arredondamento das duas alturas em inteiros
            steps = [b - a for a, b in zip(seen, seen[1:])]
            self.assertTrue(all(s <= 2 for s in steps) if down else all(s >= -2 for s in steps), (pick, seen))

    def test_lavender_has_two_modes_and_remembers_them(self):
        self._open(False)
        self._pick(LAVENDER)
        page = self.win.page_gen
        self.assertTrue(page.lavender_options.isVisible())
        self.assertEqual(self.win._current_theme, LAVENDER_THEMES["light"])
        page.lavender_options.mode_group.button("lavender_dark").click()
        self.assertEqual(self.win._current_theme, LAVENDER_THEMES["dark"])
        self.assertEqual(config_manager.get_lavender_mode(), "dark")
        self._pick("light")
        self.assertFalse(page.lavender_options.isVisible())
        self._pick(LAVENDER)
        self.assertEqual(self.win._current_theme.mode, "lavender_dark")

    def test_lavender_options_open_and_swap_without_a_bounce(self):
        self._open(True)
        page, card = self.win.page_gen, self.win.page_gen._general_card
        self._pick(LAVENDER)
        seen = _drive(card, page.lavender_options)
        self.assertEqual(seen, sorted(seen))
        self.assertGreater(len(set(seen)), 4)
        self._pick(SAGE)   # mesma altura: o cartão fica parado (2 px: arredondamento)
        seen = _drive(card, page.lavender_options, page.sage_options)
        self.assertLessEqual(max(seen) - min(seen), 2)
        self.assertFalse(page.lavender_options.isVisible())
        self.assertTrue(page.sage_options.isVisible())

    def test_switching_lavender_mode_animates(self):
        self._open(True)
        self._pick(LAVENDER)
        _drive(self.win.page_gen._general_card, self.win.page_gen.lavender_options)
        with mock.patch.object(hub_window, "mode_crossfade", wraps=hub_window.mode_crossfade) as fade:
            self.win.page_gen.lavender_options.mode_group.button("lavender_dark").click()
        fade.assert_called_once()

    def test_the_field_sleeps_when_the_pointer_is_still_or_away(self):
        self._open(True)
        self._pick(AUTUMN)
        field = self.win.dot_field
        field._point(QPointF(210, 600))
        self.assertTrue(field.is_animating())
        for _ in range(300):
            if not field.is_animating():
                break
            QTest.qWait(10)
        self.assertFalse(field.is_animating())
        field._point(None)
        for _ in range(300):
            if not field.is_animating():
                break
            QTest.qWait(10)
        self.assertEqual(field.grid.active, {})

    def test_every_page_is_painted_by_the_field(self):
        self._open(False)
        self._pick(AUTUMN)
        for key in self.win._page_map:
            self.win.sidebar.select_page(key)
            QTest.qWait(5)
            cards = [w for w in self.win.dot_field._cards() if w.isVisible()]
            self.assertTrue(cards, key)


if __name__ == "__main__":
    unittest.main()
