---
name: motion-mockup-lab
description: Standard template and interactive controls for Aimedget HTML motion mockups ("Motion Lab"). Use whenever the user asks for a mockup, animation prototype, or motion comparison before coding Qt animations.
---

# Aimedget Motion Mockup Lab

Whenever the user asks for a motion/animation mockup, start directly with this interactive Motion Lab structure so they can compare styles and dial in exact timings without re-specifying controls.

## Layout & Delivery

- Build a **self-contained HTML artifact** (using `https://www.gstatic.com/antigravity/web/dev/tailwindcss.min.js` and inline JS, with `UserFacing: true` in `ArtifactMetadata`).
- **Two-column desktop layout** (collapsing cleanly on narrow screens):
  - **Left sidebar**: Numbered list (`01`–`10`) of **~10 unmistakably distinct animation styles** with short feel subtitles. Clicking a style or pressing `↑`/`↓` switches styles **and immediately replays** the animation from a clean state.
  - **Right stage**:
    1. **Manual trigger bar** (quick buttons to fire individual states on demand + current phase pill).
    2. **Live Aimedget preview stage** with **Claro / Escuro / OLED** theme switcher using the exact `app/hub/theme.py` palettes (`#F7F6F3`, `#191919`, `#000000`, accent `#E58A18` / `#FFA336`), plus full manual interactivity on the mocked component itself.
    3. **Technical specs footer** showing the active style's easing/physics formula, description, and 4 key metrics.

## Required Controls (Top Toolbar)

1. **Looping & Scenario**:
   - `⏸ Looping / ▶ Paused` toggle button (pauses automatically when the user interacts manually).
   - Scenario dropdown (e.g., focused sub-flows + full cycle).
2. **Animation Duration Slider (`120ms`–`600ms`)**:
   - Range input `min="120" max="600" step="10"` with live `ms` readout and quick preset pills (`160ms`, `280ms`, `420ms`, `500ms`).
   - **Slow-Mo (`0.33×`)** toggle button that multiplies the active `ms` duration by `3×` for frame-by-frame visual inspection.
3. **Loop Pause & Visual Aids**:
   - **Loop Pause** slider (`0.30s`–`1.80s`) controlling the rest time between loop steps.
   - **Height Guide** checkbox (subtle accent hairline at the container's bottom edge to spot height jumps/jitter).
   - **Reset** button.

## Style Design Rules

- Make all 10 styles **visibly distinct** (vary easing curves, spatial direction, optical blur, 3D hinge, clip-path curtain wipes, shared-element flight, overshoot springs, and height-lock synchronization — never 10 minor variations of the same fade).
- Ensure container `overflow` never clips 3D rotation, scale overshoot, or blur halos once settled.
- When mocking enter + delete/exit animations, always pair them cleanly (e.g. **Velvet Curtain Wipe** L→R on enter, R→L reverse wipe on delete).
