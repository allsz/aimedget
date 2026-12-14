# Aimedget: instruções para o Claude

## Movimento (obrigatório em toda mudança de interface)

Nada na interface muda de estado "no corte". Toda vez que algo aparece, some, troca de lugar, muda de tamanho ou de
estado (lista, chip, botão, página, cartão, widget), a mudança tem movimento. O usuário não deveria ter que conferir
item por item: antes de dar uma tarefa de UI por terminada, revise cada mudança de estado que ela introduz e anime as
que estiverem secas.

- **Referência:** https://designbookmark.com/motion. Molas no modelo de lá (massa 1, Euler semi-implícito, 4
  subpassos): veja `Spring` em `app/hub/components/city_list.py`. Valores já usados: MORPH 320/20, PRESS 520/20,
  LIFT 260/24, GAP 280/22, LIFT_UP 520/30, SLIDE 420/34, SETTLE 380/30, CLOSE 280/34 (fechar/reabrir fileiras de
  um grupo de ancoragem, sem passar do ponto; `app/core/anchor_manager.py`), PIVOT 380/30 ("Giro em torno do
  clicado": alinhar ou reorganizar um grupo, os vizinhos giram em volta do clicado). Curvas: `app/widgets/weather/motion.py`.
- **Nunca para o vazio (EdgeFit, `app/core/edge_fit.py`):** tudo é medido pela EXTENSÃO VISUAL (cartão + pixels
  opacos das figurinhas, `visual_overhang`/`visual_rect` em `anchor_manager.py`, o mesmo contorno do brilho). Widget
  solto fica só se está inteiro na área útil do monitor que tem mais dele (nunca na divisa), senão volta com a SLIDE.
  Grupo (alinhar ou soltar) fica inteiro no monitor do clicado: espelha a fila, empurra ou vira o
  eixo, pelo menor custo; cabendo como pedido, nada muda. O que volta para dentro para, de cada borda que encosta
  (num canto, das duas), à folga do slider do alinhador: a do grupo, ou a última escolhida para widget sozinho; nunca
  menos que 4 px (`edge_margin`), contada do último pixel da figurinha. O que já cabia não ganha folga. Protótipos
  `mockups/widget-offscreen-pullback.html` e `mockups/widget-stack-edge-aware.html`. Testes de ancoragem trocam
  `AnchorManager._screen_areas` por telas fixas.
- **Formato livre do Music na borda ("beauty safe"):** o canto para com o "Freio antes da borda" (`edge_fit.brake`,
  60 px; protótipo `mockups/widget-edge-stop-resize.html`, estilo 01) e grava o que se vê. Qualquer outra mudança de
  tamanho, arte ou monitor (troca de skin, "Tamanho padrão", escala do texto, tema, troca de monitores, mostrar) passa
  por `schedule_screen_fit`: o cartão encolhe até as figurinhas caberem (`screen_fit_shape`, SEM gravar o tamanho
  lembrado) e desliza para dentro (`AnchorManager.keep_on_screen`).
  Troca de área de trabalho virtual: `SlideFadeAnimator.sweep` (fica invisível 400 ms enquanto o Windows desliza,
  porque nesse tempo ele não desenha os widgets fixados; depois entra 24 px do lado da área nova com a SLIDE e fade;
  protótipo `mockups/virtual-desktop-switch.html`, variação B, "Depois do slide").
- **Abrir e encerrar o app ("Sweep da bandeja"):** o mesmo movimento da troca de área, no eixo da barra de tarefas
  (`app/core/taskbar_edge.py`: lado pela área útil do monitor do widget). Ao abrir, quem mostra entre
  `startup_reveal().begin()` e a liberação aparece invisível 24 px do lado da barra (`SlideFadeAnimator.enter_held`)
  e todos entram juntos (SLIDE + fade 160 ms) quando o laço já desenha liso (`app/core/startup_reveal.py`); nunca
  comece animação de abertura antes do `app.exec()`, o relógio dela corre durante a montagem e ela "pula". Ao
  encerrar (bandeja, X do Hub), `quit_motion.leave_then` leva os widgets para a barra (`exit_to`: curva da CLOSE
  em 315 ms, fade 252 ms) e só então sai; é só visual, nunca pelo `hide()` dos controllers (gravaria "desligado").
  Protótipo `mockups/app-start-quit-motion.html`, estilo 01.
- **Troca de tema/aparência:** escolher um tema num widget = o MESMO efeito da troca de skin
  (`skin_switch.theme_switch` no Music e Timer, `FloatingCard.begin_theme_switch` no Clima e Desempenho; "Dissolver" =
  `theme_crossfade`, 160 ms). O mixer tem a transição própria. Trocar o MODO claro/escuro
  (manual ou seguindo o Windows) = `mode_crossfade` (300 ms, in-out, sem encolher; cartões flutuantes:
  `begin_skin_crossfade(MODE_DURATION_MS, mode_switch=True)`), com a barra de título nativa do Hub mudando de cor
  junto, quadro a quadro (`app/core/theme_crossfade.py`, protótipo `mockups/theme-mode-transition.html`, variante C).
- **Tema Outono (fundo de losangos):** `app/hub/components/dot_field.py` (reação "Parting grass": 420 ms, alcance
  120 px, rampas em `app/hub/backdrop.py`). Com `theme.backdrop`, o QSS deixa `HubCard`/`StageCard` transparentes e o
  campo pinta o fundo deles: um cartão novo só precisa da classe. Cor sólida igual à do cartão (recortes) vem de
  `surface_color(widget, theme)`, nunca de `theme.panel`; barra de título, de `theme.titlebar`. Pontos parados = zero
  quadros. As opções (`autumn_options.py`) abrem com "Pour" (420 ms, reversível) e a dissolvência da troca acompanha
  a dobra (`SplitFold`). O Outono guarda a própria cor de destaque (`_accent_prefix`). Protótipos
  `mockups/autumn-ridge-theme.html` e `mockups/autumn-theme-options.html`. **Sálvia** (`SAGE_THEMES`, fundo liso, cores
  escolhidas em `mockups/sage-theme.html`) e **Lavanda** (`LAVENDER_THEMES`, `mockups/lavender-dark-theme.html`) só têm a linha Modo; trocar entre eles fecha uma seção com a curva
  espelhada enquanto a outra abre (`ThemeOptionsStack`), para a altura não tremer.
- **Troca de visual do mixer:** não usa a foto do `theme_crossfade`. 200 ms, mola MORPH 320/20 no cartão; se algum dos
  dois visuais tem figurinhas, "Encolhe e salta" (elas se recolhem, depois saem da borda), senão só a mola de morph
  (`app/widgets/volume_mixer/skin_transition.py`, protótipo `mockups/skin-switch-transition.html`). A janela guarda a folga
  da arte antiga até o fim; o card desliza ao lugar novo (a âncora depende da arte).
- **Mixer "Mínima" (layout `type`):** `app/widgets/volume_mixer/type_skin.py`, protótipo `mockups/minimal-mixer.html`
  (ideia 09 "Tipografia"). Só texto: arrasta o número para os lados, clique no nome = mudo (traço no meio do número,
  curva da SLIDE; no volume principal, junto com ele, "Volume" se dissolve em "Mutado" no lugar, 420 ms ease-out,
  `mockups/minimal-mixer-mute.html` estilo 01; nos apps o nome fica), seta só no hover, linhas sobem uma a uma na linha do tempo da abertura. Medidas do flyout por layout
  (`_apply_layout_metrics`); trocar de/para ela leva a altura na mola do cartão (`_tx_from_h`).
- **Troca de skin do Music ("Mola" = Carry over):** 420 ms, protótipo `mockups/music-skin-transition.html` (estilo 01),
  código em `app/widgets/music/skins/carry_over.py`. Capa, título, artista, play e barra voam (SLIDE) e o cartão muda de
  tamanho junto (MORPH). Skin nova: todo desenho passa por `_draws(peça)` e `carry_cover()` diz onde está a capa.
  Os outros efeitos (`app/core/skin_switch.py`) valem para todos os widgets, inclusive fixados no desktop, e nunca
  deixam o cartão transparente: o antigo só some depois que o novo o cobre.
- **Formato livre do Music (Vinil, Capa Completa, Ecos):** largura e altura do desenho são livres (canto do widget,
  "Igualar tamanho" da ancoragem via `match_card_size`); a escala é só o tamanho do texto. Cada skin troca de FAIXA
  pelo formato (`app/widgets/music/skins/free_layout.py`); na troca, `LayoutMotion` desliza as peças (SLIDE) e some/
  mostra as que saem/entram. Em 960x540 as posições são as de sempre (testes em `tests/test_music_free_shape.py`).
  Protótipo `mockups/music-free-resize.html`. A Capa Empilhada também é livre (`stacked_layout`, formato gravado à
  parte em `card_shape_stacked`): a pilha de capas é um grupo escalado, e as figurinhas do tema "seguem a borda"
  (`theme_art.fit_stickers_to_card`); protótipo `mockups/stacked-cover-free-resize.html`.
- **Tamanho por skin do Music:** cada skin lembra o seu (`SHAPE_KEY`: `card_shape_vinyl`/`_fullcover`/`_ripple`/
  `_stacked`; o antigo `card_shape` só vale até a skin gravar o dela). Num grupo que igualou o tamanho, o lado do
  grupo (`group_side`) vence em qualquer skin enquanto agrupado, sem gravar no tamanho lembrado; o canto do widget
  apaga esse lado. Trocar de skin na tela (efeitos que não o Mola) = "Live settle": a nova nasce do tamanho da antiga (o efeito de "Troca de
  skin" nunca estica foto) e, no fim do efeito, vai ao dela com `animate_shape_to` (`swap_skin_windows(after=...)`).
  "Tamanho padrão" (menu Skins) só aparece com tamanho diferente do de sempre. Protótipo
  `mockups/skin-size-memory-switch.html`.
- **Textos do Baterias** (`app/widgets/battery/card_state.py`, 320 ms, protótipo
  `mockups/battery-text-options-motion.html`): Título = "Anéis primeiro" (ligando, os anéis descem e o título sobe
  4 px 160 ms depois; desligando, o título sai e os anéis só sobem depois de 160 ms, via `layout_header`); Nomes =
  "Letra a letra" (onda pelas letras, anéis nas molas de sempre); Dispositivo ↔ Tipo = "Morph de largura" (a caixa do
  texto vai da largura antiga à nova pela curva da MORPH e os textos se cruzam dentro dela).
- **Armar/desarmar o Alarme ("Voo do horário")** (`mode_motion.ArmFlight`, pintura em
  `app/widgets/timer/skins/arm_flight_paint.py`, protótipo `mockups/shinra-alarm-arm-label.html`, estilo 04): armado, o
  nome do modo é só o horário. Ao armar, HH:MM sai dos números grandes e voa encolhendo até o lugar do nome na mola
  SLIDE (465 ms), "Alarme" some e a contagem entra por baixo; desarmar é o caminho de volta. Vale nas skins que mostram
  o nome (Padrão, Nothing Dot, pacotes de arte): cada uma entrega `paint_label`/`paint_digits` (com `slot_fx`) e as
  caixas da maiúscula. Outro rótulo no mesmo modo (outro horário, Concluído) usa `ModeChange.start_label`.
- **Balões do "?" (`HelpBadge`):** só no clique; balão em `app/hub/components/help_popover.py` (entrada "05 Foco",
  320 ms; fundo "Escurecer leve"), cena do kit `help_scene_kit.py` (SVG + trilhas, molas do projeto; toca 2x e para
  no quadro final). Um "?" novo entra no registro `help_scenes.py` (cena em `help_scene_art.py` ou compacto) com
  `<chave>_title`/`_foot` no i18n; o teste `tests/test_help_popover.py` cobra. Galeria: `mockups/help-popover-gallery.html`.
- **Miniaturas das skins acompanham o tema** (`app/hub/components/skin_previews.py`): `skin_and_theme_block` liga
  as skins a todo seletor com sinal `theme_changed`; cada miniatura refaz o estado pela spec e dissolve (160 ms)
  só se o desenho mudou. Skin nova com tema: o `mock_state` leva o tema em uso (None = padrão) e o `paint` o desenha;
  seletor de tema novo: só precisa emitir `theme_changed`.
- **Exemplos prontos no app:** entrada "Unfold and rise", remoção com check, arrastar para reordenar (levanta, as
  vizinhas deslizam, assenta) em `city_list.py`; onda de pontos e assentar do cartão no Weather Widget.
- **Relógio no vblank:** animação quadro a quadro usa `FrameTimer` (`app/core/frame_clock.py`) ou `ClockAnimation`
  (`app/core/clock_animation.py`), nunca QTimer próprio, `QVariantAnimation` ou `QPropertyAnimation`: o relógio bate
  logo depois de cada vblank do monitor (fase lida do Windows, `app/core/vblank.py`), e um timer solto escorrega de
  fase e tropeça (~30 Hz por alguns quadros num monitor de 60). Nada de thread esperando o vblank: ela disputa o GIL
  com a pintura e cada quadro da rolagem ficava ~4 ms mais caro.
- **Respeite o Windows:** com `animations_enabled()` (app/core/widget_animator.py) falso, tudo acontece na hora.
- **Movimento novo ou de gosto discutível:** primeiro um protótipo HTML em `mockups/` (seguindo a skill `.agents/skills/motion-mockup-lab/SKILL.md`: 10 estilos distintos, slider `120–600 ms`, slow-mo `0.33×`, loop e temas Claro/Escuro/OLED) para o usuário escolher; só depois implementar com os valores escolhidos.
- **Vizinhos juntos:** quando algo anima dentro de um layout, tudo o que muda na MESMA atualização (botões que
  aparecem/somem, rótulo de vazio, resultados de busca, contadores) anima na mesma linha do tempo. Um vizinho que
  some "no corte" enquanto a linha ainda abre faz o cartão encolher e crescer de novo (tremida). Antes de terminar,
  confira: a altura total do contêiner deve variar sem dente (só cresce ou só diminui) durante a animação.
- **Teste:** um teste que confirme que anima (não pula) e que termina limpo, mais o caso sem animações. Para listas,
  inclua a altura do contêiner pai ao longo da animação (sem encolher-e-crescer).

## Textos e rótulos de opções (obrigatório em toda opção nova)

O app adota redação minimalista e precisa (veja a skill completa em `.agents/skills/ui-copy-guidelines/SKILL.md`):

- **Sem subtítulo redundante:** se o título + controle (chips, switch, slider) já explicam a opção, deixe o subtítulo
  vazio (`""`), como em `Unidade de temperatura`, `Fonte do cartão` e `Fonte da previsão`.
- **Subtítulo curto quando necessário:** no máximo 1 frase curta (3–8 palavras) dizendo a consequência prática — nunca
  repita o título nem comece com "Escolha qual..." / "Permite...".
- **Detalhes extras no `HelpBadge` (`?`):** dicas condicionais ou explicações adicionais vão em `help_key` (`HelpBadge`),
  nunca inflam o cartão.
- **Zero jargão interno:** não exponha nomes de APIs/bibliotecas (`Open-Meteo`, `GSMTC`, etc.) nem termos de código em
  rótulos voltados ao usuário.
- **Botões e chips:** 1–2 palavras no máximo; paridade natural entre `pt` e `en` em `app/core/i18n.py`.

## Espaçamento e peças padrão do Hub (obrigatório)

- **Nada de número solto:** espaçamentos e margens vêm de `app/hub/ui_tokens.py` (`CARD_MARGINS`, `ROWS_GAP`,
  `INLINE_GAP`, `CHIP_GAP`, `STACK_GAP`, ...). Precisa de um valor novo? Crie o token lá, com comentário dizendo onde
  se usa; nunca um `setSpacing(7)` na página.
- **Peças prontas:** cartão, título+subtítulo, divisor, linha com switch e chip vêm de `BaseHubPage` (`_card`,
  `_info`, `_divider`, `_switch_row`, `_chip`); nunca recopie essas funções numa página. Botões lado a lado sempre em
  `chip_row(...)` (`app/hub/components/chips.py`), que já traz o vão.
- **Um dono por vão:** o espaço entre dois itens pertence ao layout pai. Um item não põe margem em volta de si. Exceção:
  vão que abre/fecha junto com o item (`Fold`, linhas da `CityList`) fica dentro dele, e o vizinho desconta (ex.:
  `STACK_GAP - LIST_ROW_GAP`).

## Cor dos widgets (obrigatório)

Todo widget que segue o app pinta o fundo com `theme.widget_bg` (escuro = `bg`, claro = `panel`; no OLED, `#000000`
como o fundo do app; nenhum tema embutido tem exceção), nunca com `bg` ou `panel` direto. Área rebaixada dentro dele e palco das miniaturas usam o outro tom, `theme.widget_inset`. A cor de
cartão de um tema do usuário vence (`own_widget_bg`). Widget novo entra em
`test_every_widget_uses_the_theme_widget_color` (`tests/test_autumn_theme.py`). Ficam de fora os visuais próprios
(Weather azul/vidro/Midnight) e os estilos do Windows.

## Armadilhas do Qt já encontradas

- Widget fixado no desktop tem o desktop como janela dona (`desktop_layer.ensure_desktop_owner`). O Qt zera a dona
  ao mostrar a janela (depois do `showEvent`), então o vínculo é refeito logo em seguida pelo `DesktopPinGuard`. E o
  gancho de WM_WINDOWPOSCHANGING só reescreve subidas (HWND_TOP etc.): reescrever o movimento que o Windows faz
  levando o widget junto com o desktop o deixava atrás dele (piscada). Mas o mesmo vínculo faz o Windows subir
  TODOS os fixados quando um é clicado (grupo do dono). Regra medida: o clicado vem SEM `SWP_NOACTIVATE` e com
  uma vizinha que se move no mesmo lote (a "Default IME" do app), então ativação é sempre reescrita; quem é levado
  com o desktop vem COM `SWP_NOACTIVATE` e passa. Rede de segurança: `on_window_pos_changed` (WM_WINDOWPOSCHANGED).
  Diagnóstico: `AIMEDGET_ZORDER_DEBUG=1` grava `crash_reports/zorder_debug.log`.
- Nunca `setParent(None)` em widget visível: ele vira uma janela solta por um instante, fora do Hub. Use
  `hide()` + `removeWidget()` + `deleteLater()`.
- Rodar a suíte: `python -m pytest --ignore=tests/test_pack_theme.py` (esse arquivo abre um diálogo nativo). O
  `pytest.ini` limita a coleta a `tests/`: scripts soltos em `scratch/` rodam ao serem importados, e um deles já
  apagou o desenho de `assets/icons/aimedget_icon_clean.svg`. Nunca reescreva assets a partir de script de rascunho.
- **Testes sem janelas na tela (padrão):** a suíte roda com o Qt "offscreen" (`tests/conftest.py`), para o usuário
  poder usar o PC enquanto ela roda. Teste que precisa de janela real do Windows (ordem Z, desktop dono, monitores,
  SetWindowPos em lote, taxa do monitor, pixels capturados) leva `@pytest.mark.native` e só roda com
  `AIMEDGET_NATIVE_TESTS=1`. Mexeu nessas áreas? Rode `AIMEDGET_NATIVE_TESTS=1 python -m pytest
  --ignore=tests/test_pack_theme.py -m native` (~15 s na tela). Teste novo que só passa na tela: marque `native`.
- **Gancho pre-push** (`.githooks/pre-push`, ligado com `git config core.hooksPath .githooks`): roda a suíte inteira
  NA TELA antes de qualquer push e cancela o push se algo falhar. Nunca use `--no-verify` sem o usuário pedir.
