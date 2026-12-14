---
name: qt-performance
description: >-
  Diretrizes de engenharia de performance para PySide6 / QtWidgets no Aimedget, com 0% de
  perda visual e gatilhos explícitos para avisar quando uma feature exige aceleração de
  hardware (Qt Quick/RHI ou DirectComposition). Use sempre que criar ou editar widgets,
  skins, animações, timers, páginas do Hub, QScrollArea, SVGs ou gradientes.
---

# Performance QtWidgets & Alerta de GPU · Aimedget

Esta skill garante que todo código novo no Aimedget já nasça rápido em máquinas modestas e na bateria — **sem sacrificar fidelidade visual** — e define exatamente **quando avisar o usuário** antes de implementar algo que ultrapasse o teto da rasterização CPU do `QtWidgets`.

---

## 1. Zero Desenho Caro em Loop de 60 FPS

Em `paintEvent`, nunca redesenhe do zero a 60–144 FPS o que é estático ou apenas gira/translada:

1. **SVGs e caminhos vetoriais:**
   - **Proibido** chamar `QSvgRenderer.render()` dentro de `paintEvent` em animações contínuas.
   - Rasterize uma vez em `QPixmap` no tamanho físico exato (`math.ceil(w * dpr)` para evitar corte subpixel) e reutilize via `drawPixmap`.
   - Para elementos que giram mantendo nitidez vetorial: use **2× supersample** (`DISC_SUPERSAMPLE`) ou pré-rotação quantizada em cache 1:1 com DPR (padrão `render_rotated_arm` / `render_disc_combo` em `app/widgets/music/skins/spin_cache.py`).
2. **Separação de camadas (*Still* vs *Live*):**
   - Quando apenas parte do widget anima (disco/braço no Vinil, pontos pulsando na Bateria, barra deslizante em Desempenho, mini-palco em hover), fotografe a camada estática em `QPixmap` (no 2º frame estável) e pinte ao vivo só o delta (padrão `SpinCache`, `IdleCache`, `BatteryCard`, `AnchorPreviewStage`).
3. **Gradientes e overlays:**
   - **Proibido** empilhar múltiplos passes com *alpha blending* por frame sobre áreas grandes (ex.: `QPixmap` + película semitransparente). Pré-mescle as cores em **1 único passe opaco** (`QLinearGradient` ou `QPixmap` pré-composto, como `DotField.card_gradient()`).
   - Evite `QGraphicsDropShadowEffect` e `QGraphicsBlurEffect` em widgets que animam ou rolam.
4. **Validação sem perda visual:**
   - Todo novo cache de renderização deve ter teste de diferença de pixels comparando cache vs desenho direto em `QImage.Format.Format_ARGB32_Premultiplied` (nunca converta para `Format_ARGB32` não pré-multiplicado antes do diff).

---

## 2. Cadência Real, Oclusão e Repouso Barato

1. **Oclusão obrigatória (`WindowOcclusionWatcher`):**
   - Toda janela flutuante/widget com `FrameTimer` deve implementar `is_occluded()` e `set_occluded(bool)` e se registrar em `window_occlusion_watcher()` (`app/core/window_occlusion.py`) no `showEvent`/`hideEvent`, zerando CPU e wakeups quando 100% coberta.
2. **Timer na cadência real do movimento:**
   - Nunca rode o `FrameTimer` a 60/144 Hz quando a animação real anda mais devagar (ex.: `BaseMusicSkin` reduz para `IDLE_DRIFT_MS = 50 ms` / 20 Hz quando só os orbes ociosos orbitam sem hover/ímã, e `DOZE_MS = 200 ms` quando tudo está parado).
   - Nunca chame `self.update()` em ticks sem mudança visual real (use chaves de estado como `_playhead_moved()`).
3. **Atalho O(1) em repouso:**
   - Cálculos por quadro (`LayoutMotion.frame()`, interpolações de paleta, física de molas) devem ter saída rápida imediata quando o estado já assentou e os inputs não mudaram.

---

## 3. Hub Rápido na Abertura, Tema e Scroll

1. **Construção preguiçosa (*Lazy*):**
   - Nunca instancie páginas, galerias ou subárvores ocultas na abertura do Hub se o usuário ainda não navegou até elas (`AimedgetHubWindow._ensure_page`).
2. **Ordem de QSS:**
   - Aplique `setStyleSheet(HUB_BASE_STYLESHEET)` na janela **antes** de construir os filhos; aplicar QSS global depois dispara repolish em cascata em centenas de widgets (~300 ms).
   - Trocas de tema estilizam apenas `sidebar` + página visível na hora, com *catch-up* escalonado para páginas já materializadas.
3. **Scroll nativo por *bitblt* em `QScrollArea`:**
   - **Proibido** definir `background-color` em regras QSS de `QScrollArea` ou `QScrollArea > QWidget > QWidget`: isso força repaint completo da viewport a cada pixel rolado.
   - Use `QPalette.ColorRole.Window` + `setAutoFillBackground(not bool(theme.backdrop))` em `scroll`, `scroll.viewport()` e `content_widget` (padrão `BaseHubPage._apply_scroll_surface`).
4. **Regra sobre `QOpenGLWidget`:**
   - **Não use** `QOpenGLWidget` como viewport de `QScrollArea` no `QtWidgets`: em medições reais no Aimedget (Intel UHD), o readback/composição ficou **2,6× mais lento** que `QWidget` e **9× mais lento** que `QPalette` nativo.

---

## 4. Gatilho de Aviso: Quando Exige Aceleração de Hardware (GPU)

Antes de implementar uma feature nova no `QtWidgets`, **pare e avise o usuário** se ela cruzar qualquer um destes limites da rasterização CPU:

- **Blur / acrílico em tempo real** sobre conteúdo dinâmico ou janelas atrás do widget.
- **Shaders ou efeitos por pixel** em área média/grande (ondas contínuas, distorção, ruído animado, iluminação dinâmica por quadro).
- **Mais de ~150–200 partículas/elementos animados** simultaneamente a 60–144 FPS em Python.
- **Composição GPU contínua** exigida em tela cheia ou em muitos cards animados ao mesmo tempo.

Quando isso acontecer, apresente ao usuário **antes de codar**:
1. Por que o `QtWidgets` (CPU raster) vai bater no teto de frame time na bateria/GPU integrada;
2. A alternativa recomendada apenas para aquela superfície — **Qt Quick / QML (Scene Graph RHI / Direct3D 11)** ou **DirectComposition / Win32 DWM** — sem propor reescrever o app inteiro sem necessidade.
