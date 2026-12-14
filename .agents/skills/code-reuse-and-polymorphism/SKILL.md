---
name: code-reuse-and-polymorphism
description: >-
  Diretrizes profissionais de reuso de código, herança (Template Method), polimorfismo
  e contratos compartilhados no Aimedget. Use sempre que criar um novo widget, adicionar
  novas skins, mexer em controllers, `AnchorManager`, `ConfigManager`, `skin_lifecycle`,
  ou sempre que dois módulos precisarem de comportamentos parecidos.
---

# Reuso de Código, Herança e Polimorfismo · Aimedget

Esta skill estabelece o padrão de engenharia do Aimedget para **reduzir código duplicado**, evitar correções repetidas em widgets irmãos e garantir que **qualquer widget ou skin futuro herde comportamentos comuns automaticamente**.

---

## 1. Regra de Ouro: Polimorfismo antes de `if/elif`

- **Proibido** ramificar lógica em módulos centrais (`app/core/`) por nome ou classe concreta de widget:
  - ❌ `if ref_key == "music": ... elif ref_key == "timer": ...`
  - ❌ Cadeias de `if hasattr(w, "set_square_side"): ... elif hasattr(w, "_card_w"): ... elif hasattr(w, "canvas_w"): ...`
- **Obrigatório**: definir **um único método polimórfico** no contrato da janela/controlador e deixar o módulo central chamar apenas esse método.
  - ✅ `AnchorManager.match_widget_size` delega para `w.match_card_size(target_w, target_h, animate=animate)`.
  - ✅ `AnchorManager.align_widgets` delega o lado da stack para `w.set_group_side(side)`.

---

## 2. Herança Real (Template Method) em Controladores

Todo widget com múltiplas skins **deve herdar de `BaseSkinController`** (`app/core/skin_lifecycle.py`).

O que a base já entrega por herança (nunca reescrever em subclasses):
- `set_skin(skin_name)` — fluxo completo: assentar overlay anterior (anti-spam), capturar `card_origin` e `screen_area_of` (multi-monitor), trocar janela sem piscar, aplicar `keep_on_screen` (incluindo pontas/figurinhas via `visual_overhang`) e emitir `skin_changed`.
- `set_desktop_mode(enabled)` e `is_desktop_mode()`.
- `group_side()` — lê o lado imposto por stack ancorada com auto-resize e limpa automaticamente quando o widget sai do grupo.
- Conexão/desconexão dos sinais comuns (`configure_requested`, `skin_switch_requested`, `desktop_mode_changed`, `close_requested`).

O que a subclasse sobrescreve (apenas o específico do seu domínio):
- Atributos de classe: `WIDGET_CONFIG_KEY`, `ANCHOR_KEY`, `DEFAULT_SKIN`.
- Hooks necessários: `_resolve_skin_class`, `_snapshot_old_skin`, `_create_skin`, `_connect_skin` / `_disconnect_skin` (chamando `super()`), `_restore_new_skin`, `_prepare_skin_transition`, `_place_initial_skin`, `_is_position_remembered`, `_save_current_position`.

---

## 3. Contrato Único de Janelas de Widget

Toda família de janela de widget (`FloatingCard`, `BaseMusicSkin`, `BaseTimerSkin` e qualquer base futura) deve falar o **mesmo vocabulário geométrico e de ancoragem**:

| Método | Responsabilidade |
|---|---|
| `card_rect() -> QRectF` | Superfície visível do cartão em coordenadas da janela (sem sombra/margem de arte). |
| `card_origin() -> QPoint` | Canto superior esquerdo do cartão visível na tela (em repouso, sem offset de animação). |
| `move_card_to(x: int, y: int)` | Posiciona o cartão visível exatamente em `(x, y)` na tela. |
| `anchor_card_radius() -> float` | Raio dos cantos para brilho/rede de ancoragem. |
| `anchor_card_path() -> QPainterPath \| None` | Opcional: contorno real quando a skin tem pontas/forma não retangular (incluído automaticamente no `visual_overhang` e no `EdgeFit`). |
| `match_card_size(target_w, target_h, animate)` | Ajusta o tamanho do widget ao igualar uma stack ancorada, respeitando limites `MIN`/`MAX` e sem apagar memória individual de skin. |
| `set_group_side(side)` | Persiste/limpa o lado imposto pelo grupo (obrigatório em widgets com memória de tamanho por skin). |
| `ResizeCursorMixin` (`app/ui_components/resize_grip.py`) | **Obrigatório em toda base de janela flutuante**: sincroniza `WM_SETCURSOR (HTCLIENT)` no Windows, avalia hover/cursor no `enterEvent` via `_sync_enter_hover` → `_on_hover_point(pos)` e limpa estado de hover (`hovered_btn`, `_resize_hovered`) no `leaveEvent` para nunca falhar ao entrar de fora direto na alça. |

Nunca introduzir nomes paralelos (`get_card_rect` vs `card_rect`, `square_origin` vs `card_origin`) nem duplicar tratamento de `WM_SETCURSOR` ou hover por widget.

---

## 4. `ConfigManager` Genérico por Seção (`widget_id`)

Preferências comuns a múltiplos widgets **não devem duplicar lógica de leitura/escrita por prefixo**:
- Use sempre as APIs genéricas em `app/core/config_manager.py`:
  - `get_widget_active_skin(section, default)` / `set_widget_active_skin(section, skin_name)`
  - `get_widget_group_side(section)` / `set_widget_group_side(section, side)`
  - `get_widget_skin_size(section, skin_id)` / `save_widget_skin_size(section, w, h, skin_id=...)`
  - `get_widget_desktop_mode(section)` / `set_widget_desktop_mode(section, enabled)`
- Métodos antigos (`get_music_group_side`, `get_timer_active_skin`, etc.) existem apenas como *aliases* de 1 linha para retrocompatibilidade — nunca copie a lógica deles para um novo widget.

---

## 5. Regra dos Dois & Checklist Obrigatório

**Regra dos Dois**: assim que um 2º widget precisar de um comportamento que já existe no 1º (proteção de borda, memória por skin, transição animada, camada de desktop, ajuste de grupo), **extraia para a classe base ou contrato polimórfico imediatamente** — nunca copie e cole deixando dívida técnica.

Antes de concluir qualquer implementação ou refatoração, valide:
1. **Zero `if` por nome de widget** em `app/core/` (`anchor_manager.py`, `skin_lifecycle.py`, `skin_switch.py`, `widget_animator.py`).
2. **Menos código, mais reuso**: a mudança reduziu duplicação ou criou um ponto único de verdade?
3. **Teste do 3º widget**: se criarmos um novo widget multi-skin amanhã herdando `BaseSkinController` e implementando o contrato da janela, ele já ganha a feature **sem editar `app/core/`**?
4. **Testes de contrato**: validar que as classes base implementam o contrato polimórfico esperado (`test_polymorphic_contract_on_all_widget_window_bases`) e rodar a suíte de regressão completa.
