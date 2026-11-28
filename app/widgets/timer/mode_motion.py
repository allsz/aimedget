"""
Troca de modo do Timer (Temporizador / Cronômetro / Alarme): os números entram com o pop-in da temperatura do Clima
e o rótulo troca como os textos do Clima. Puro (sem Qt): a skin pergunta o estado de cada caractere e desenha.

Regra (variação "Como no Clima", escolhida no protótipo `mockups/timer-mode-digits.html`): compara o tempo mostrado
antes e depois da troca; do primeiro caractere diferente até o fim, cada número novo sobe `DIGIT_DISTANCE` px e
aparece (`EASE_DIGIT`, 500 ms, passa um pouco e volta). Os dois últimos números começam 70 e 140 ms depois.
Só a troca de MODO anima: a contagem correndo segundo a segundo não pula nada.
"""

from app.widgets.timer.time_layout import COLON_KEYS, slot_texts
from app.widgets.weather import motion as mo

PAST = -1e9


def shown_keys(morph_target: float) -> tuple:
    """Os campos à mostra no formato `morph_target` (1 = HH:MM:SS, 0 = MM:SS:cc), na ordem da tela."""
    if morph_target >= 0.5:
        return ("hours", "colon1", "minutes", "colon2", "seconds")
    return ("minutes", "colon2", "seconds", "colon3", "centis")


def shown_text(texts: dict, morph_target: float) -> str:
    return "".join(texts[k] for k in shown_keys(morph_target))


class ModeChange:
    """Estado da última troca de modo: início do pop-in de cada número e a troca do rótulo."""

    def __init__(self):
        self.starts: dict[str, list[float]] = {}
        self.label_old = ""
        self.label_new = ""
        self.label_t0 = PAST

    def start(self, old_mode: str, old_seconds: float, old_target: float, old_label: str,
              new_mode: str, new_seconds: float, new_target: float, new_label: str, now: float):
        old = shown_text(slot_texts(old_mode, old_seconds), old_target)
        texts = slot_texts(new_mode, new_seconds)
        new = shown_text(texts, new_target)
        first = 0
        while first < len(old) and first < len(new) and old[first] == new[first]:
            first += 1
        n = len(new)
        starts: dict[str, list[float]] = {}
        pos = 0
        for key in shown_keys(new_target):
            for i in range(len(texts[key])):
                if key not in COLON_KEYS:
                    if pos >= first:
                        stagger = 1 if pos == n - 2 else 2 if pos == n - 1 else 0
                        starts.setdefault(key, [PAST] * len(texts[key]))[i] = now + stagger * mo.DIGIT_STAGGER
                pos += 1
        self.starts = starts
        if old_label != new_label:
            self.label_old, self.label_new, self.label_t0 = old_label, new_label, now

    def char_state(self, key: str, i: int, now: float) -> tuple:
        """(deslocamento y em px do cartão no tamanho padrão, opacidade) do caractere i do campo `key`."""
        row = self.starts.get(key)
        if row is None or i >= len(row) or row[i] == PAST:
            return 0.0, 1.0
        e = mo.EASE_DIGIT(mo.progress(now, row[i], mo.DIGIT_DUR))
        return mo.DIGIT_DISTANCE * (1.0 - e), max(0.0, min(1.0, e))

    def label_state(self, now: float):
        """(texto, deslocamento y, opacidade) do rótulo durante a troca; None fora dela (vale o rótulo de agora)."""
        d = mo.TEXT_SWAP_DUR
        if now >= self.label_t0 + 2 * d:
            return None
        if now < self.label_t0 + d:
            p = mo.EASE_IN_OUT(mo.progress(now, self.label_t0, d))
            return self.label_old, -mo.TEXT_SWAP_Y * p, 1.0 - p
        q = mo.EASE_IN_OUT(mo.progress(now, self.label_t0 + d, d))
        return self.label_new, mo.TEXT_SWAP_Y * (1.0 - q), q

    def busy(self, now: float) -> bool:
        digits = any(now < s + mo.DIGIT_DUR for row in self.starts.values() for s in row)
        return digits or now < self.label_t0 + 2 * mo.TEXT_SWAP_DUR

    def clear(self):
        self.starts = {}
        self.label_t0 = PAST
