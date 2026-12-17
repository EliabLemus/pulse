# TASK-002 — Cierre de tickets: "¿Cerraste algún ticket ayer?" con selector

## Objective
Hoy, si un contribuidor terminó un ticket después del DSU de ayer, hoy no puede reportarlo: los tickets `done` se excluyen del DM y Pulse nunca comenta en trabajo done. Cubrirlo SIN texto libre enrutando tickets (el owner rechaza el free-text por typos): el ticket se elige de un selector cerrado.

## Decisión del owner (2026-12-17)
- Picker (static_select) con los tickets `done` DEL USUARIO en el sprint activo, no texto libre para el key.
- Comentario de cierre en ticket done = excepción explícita aprobada por owner a la regla "nunca comentar en done". Única excepción, solo desde esta captura.

## Blast radius (Graphify, verificado)
- `app/src/modules/standup/compass.py:171 active_sprint_assignments` — consumidores: `compass_context.py:77`, `context_worker.py:29`, tests `test_compass_dsu.py`, `test_compass_context.py`, `test_compass_context_worker.py`, `test_scheduler_compass_context.py`.
- `core/db.py replace_compass_task_snapshots` — consumido por context_worker + `test_compass_task_snapshots.py`.
- Modal/handlers: `blocks.py`, `handlers.py` (wizard guiado — muchos tests pinned: `test_guided_dsu_navigation.py`, `test_guided_dsu_handlers.py`, `test_guided_comment_jobs.py`).
- Comment jobs: `comment_worker.py` importa compass.py; `test_guided_comment_jobs.py` pinna el rechazo de done — la excepción NUEVA debe ser aditiva (no relajar el rechazo existente para rutas viejas).

## Tasks
1. **Cliente Compass**: método nuevo `done_sprint_assignments(emails, team)` en `compass.py` (misma llamada MCP `get_active_sprint`, filtra `statusCategory == "done"` por assignee email normalizado case-insensitive, devuelve `{email: [{"key","title","status","statusCategory"}, ...]}`). NO tocar `active_sprint_assignments` (su filtro de done está pinned).
2. **Snapshot**: nueva columna `done_tasks JSONB` en `compass_task_snapshots` vía migración **076_compass_snapshot_done_tasks.sql** (verifica que 076 esté libre en `app/src/modules/standup/migrations/`). Extender `replace_compass_task_snapshots` para escribir ambas columnas (backfill vacío para compatibilidad), y una función de lectura `get_done_compass_tasks(team_id, email)`. Actualizar el worker `context_worker.refresh_compass_task_snapshots` para poblarla. La columna vacía NO es error (fail-open igual que compass_tasks).
3. **Modal (wizard guiado)**: paso nuevo DESPUÉS de capturar avances de tickets activos, ANTES del foco de hoy:
   - `static_select` opcional (placeholder "Ninguno") con los tickets done del usuario del snapshot (`done_tasks` del snapshot del usuario). Opciones: `<KEY> — <title truncado 60>`.
   - `plain_text_input` opcional "¿Qué avance cerró el ticket?" — SIN campo de key; el key viene del select.
   - Si el snapshot no tiene done_tasks → omitir el paso completo (los usuarios sin cierres no ven nada nuevo).
   - Validación: si hay texto y no hay select → error "Elige el ticket de la lista"; si hay select sin texto → error "Escribe qué cerraste" (o aceptar cierre vacío con texto default "Cerrado" — decide el más simple y documéntalo).
   - Reglas de modal existentes APLICAN: `ack(response_action="update", view=...)` para transiciones, optional:true en inputs condicionalmente vacíos, type-check de `selected_option: null`, `Atrás` después del contenido, labels que describen la decisión (ej. "¿Cerraste este ticket ayer?" encima del select). Restaurar valores al volver con Atrás.
   - Responder el STEP con el paso siguiente existente (foco de hoy) — no inventar flujo nuevo al final.
4. **Persistencia**: respuestas en wizard answers como `closure_ticket` (key) y `closure_note` (texto). Serialización Redis compatible con sesiones viejas (ausencia = None).
5. **Finalización**: si `closure_ticket` presente:
   - Canal/reporte: sección `*Cierres*` con `• <KEY> — <title>: <note>` (link por `portal_task_url_for_key` igual que avances) — en fallback text Y blocks, y en el renderer durable. Si no hay cierre, cero rastro de la sección.
   - Compass comment job para ese ticket con el texto del usuario (body sin prefijo "Avance de" si tiene per-user key, mismo helper `_ticket_comment_body`). ESTA es la única ruta que permite comentario en done — déjala explícita (param/ej. `allow_done=True` en el job), el rechazo de done para jobs normales queda intacto.
6. **Copy**: español, vocabulario "avance" (nunca "update"), sin "Pulse"/"Compass" en el cuerpo. Pregunta: "¿Cerraste algún ticket ayer?".
7. **Tests** (TDD, mismos estilos del repo):
   - Cliente: done_sprint_assignments filtra done + assignee, case-insensitive.
   - Snapshot: replace escribe done_tasks; lectura con columna vacía no rompe.
   - Modal: builder del paso (select + input + labels exactos), Back restaura, sin done_tasks el paso no existe (navegación pasa de avances a foco).
   - Handlers: texto sin select → error; select sin texto → comportamiento documentado; cierre fluye al reporte y genera job con allow_done; sesión vieja sin closure_* no rompe.
   - Comment worker: job con allow_done=True comenta en done; job normal en done sigue rechazado (regression).
   - Renderer: sección Cierres en text+blocks con cierre; sin cierre no aparece.

## Constraints
- Python/Flask/slack_bolt, estilo repo, ruff verde repo-wide.
- NO refactorizar el wizard más allá del paso nuevo. NO tocar el filtro de avances activos.
- NO pushear. Commit en la rama `feat/closure-capture` (crearla desde `main`). Gates: `env -u PULSE_COMPASS_WRITE_MODE .venv/bin/python -m pytest app/tests -q` (baseline: 75 fallos pre-existentes, solo importa el delta), `deploy/tests`, `.venv/bin/ruff check .` + `.venv/bin/ruff format . --check`, `bash -n deploy/*.sh`.

## Acceptance
- Delta de suite verde (mismos 75 baseline), ruff/format verde, migrations número único sin colisión.
- El dueño puede reportar el cierre de ayer eligiendo el ticket de una lista — cero escritura manual de keys.
