"""
Troca de modo do Timer (Temporizador / Cronômetro / Alarme): os números entram com o pop-in da temperatura do Clima
e o rótulo troca como os textos do Clima. Puro (sem Qt): a skin pergunta o estado de cada caractere e desenha.

Regra (variação "Como no Clima", escolhida no protótipo `mockups/timer-mode-digits.html`): compara o tempo mostrado
antes e depois da troca; do primeiro caractere diferente até o fim, cada número novo sobe `DIGIT_DISTANCE` px e
aparece (`EASE_DIGIT`, 500 ms, passa um pouco e volta). Os dois últimos números começam 70 e 140 ms depois.
Só a troca de MODO anima: a contagem correndo segundo a segundo não pula nada. Um rótulo que muda sem trocar de modo
(o Temporizador acabando, outro horário no Alarme armado) usa só a troca do rótulo (`ModeChange.start_label`).

Armar e desarmar o Alarme ("Voo do horário", escolhido em `mockups/shinra-alarm-arm-label.html`, estilo 04): é
`ArmFlight`. Ao armar, as horas e os minutos dos números grandes voam até o lugar do nome na mola SLIDE (420/34),
encolhendo, enquanto "Alarme" some e a contagem regressiva entra por baixo; desarmar faz o caminho de volta.
"""

from dataclasses import dataclass

from app.core import motion_curves as mc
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

    def start_label(self, old_label: str, new_label: str, now: float):
        """Só o rótulo troca (o modo é o mesmo): o antigo sai para cima, o novo entra de baixo."""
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


# --- Armar / desarmar o Alarme -------------------------------------------------------------------------------------------

ARM_SPRING = mc.SLIDE        # o voo do horário (sem passar do ponto de forma visível)
ARM_WORD_DY = 3.0            # "Alarme" sobe/desce isso (px do tamanho padrão) ao sair/voltar
ARM_COUNT_DY = 6.0           # a contagem entra de / sai para baixo isso


@dataclass(frozen=True)
class ArmFx:
    """Um quadro do voo. `k` = onde está o horário que voa: 0 nos números grandes, 1 no lugar do nome."""
    k: float
    word: str             # o nome desarmado ("ALARME"), saindo ou voltando
    time_text: str        # o horário no canto ("07:30")
    idle_seconds: float   # o que os números mostram desarmados (o horário)
    count_seconds: float | None   # a contagem que sai ao desarmar (None: a de agora)
    word_op: float
    word_dy: float
    rest_op: float        # os segundos do horário (":00"), que não voam
    count_op: float
    count_dy: float
    src_op: float         # o horário com o desenho dos números grandes
    dst_op: float         # o horário com o desenho do nome (os dois cruzam no meio do voo)


FLIGHT_KEYS = ("hours", "colon1", "minutes")   # o que voa: HH:MM
REST_KEYS = ("colon2", "seconds")                # o que fica e some/volta


class ArmFlight:
    """Estado do voo em curso (puro, sem Qt). `direction` 1 = armando, -1 = desarmando."""

    def __init__(self):
        self.t0 = PAST
        self.direction = 1
        self.word = ""
        self.time_text = ""
        self.idle_seconds = 0.0
        self.count_seconds: float | None = None

    @staticmethod
    def duration() -> float:
        return mc.spring_duration(ARM_SPRING)

    def start(self, direction: int, word: str, time_text: str, idle_seconds: float, count_seconds: float | None,
              now: float):
        current = self.fx(now) if self.busy(now) else None
        if current is not None and direction != self.direction:
            # meia-volta no meio do voo: o horário continua de onde está, no sentido novo (a mola não é linear, então
            # procura o ponto da curva nova que tem a mesma posição)
            want = current.k if direction > 0 else 1.0 - current.k
            u = next((i / 400.0 for i in range(401) if mc.spring(i / 400.0, ARM_SPRING) >= want), 1.0)
            self.t0 = now - u * self.duration()
        else:
            self.t0 = now
        self.direction = 1 if direction > 0 else -1
        self.word, self.time_text = word, time_text
        self.idle_seconds, self.count_seconds = float(idle_seconds), count_seconds

    def busy(self, now: float) -> bool:
        return now < self.t0 + self.duration()

    def clear(self):
        self.t0 = PAST

    def fx(self, now: float) -> ArmFx | None:
        if not self.busy(now):
            return None
        p = mc.spring(mc.clamp((now - self.t0) / self.duration()), ARM_SPRING)
        if self.direction > 0:
            out = mc.span(p, 0.0, 0.3)
            word_op, word_dy = 1.0 - out, -ARM_WORD_DY * out
            rest_op = 1.0 - mc.span(p, 0.0, 0.25)
            q = mc.ease_out(mc.span(p, 0.35, 1.0))
            count_op, count_dy = q, ARM_COUNT_DY * (1.0 - q)
            k = p
        else:
            q = mc.ease_in(mc.span(p, 0.0, 0.4))
            count_op, count_dy = 1.0 - q, ARM_COUNT_DY * q
            rest_op = mc.span(p, 0.75, 1.0)
            back = mc.span(p, 0.7, 1.0)
            word_op, word_dy = back, ARM_WORD_DY * (1.0 - back)
            k = 1.0 - p
        return ArmFx(k=k, word=self.word, time_text=self.time_text, idle_seconds=self.idle_seconds,
                     count_seconds=self.count_seconds, word_op=word_op, word_dy=word_dy, rest_op=rest_op,
                     count_op=count_op, count_dy=count_dy,
                     src_op=1.0 - mc.span(k, 0.45, 0.85), dst_op=mc.span(k, 0.25, 0.65))
