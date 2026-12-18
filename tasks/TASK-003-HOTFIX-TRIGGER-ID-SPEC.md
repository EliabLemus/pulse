# TASK-003 — Hotfix: expired_trigger_id por refresco síncrono antes de views.open

## Symptom (producción, 2026-12-18 00:25 GT)
Tocar el botón del DM → banner "We had some trouble connecting. Try again?" y `views.open` falla con `expired_trigger_id`. Log: `Synchronous Compass refresh timed out after 2s for TD9UTSD8V; using existing snapshot` inmediatamente antes.

## Root cause
Desde el commit `7366151` el contenedor tiene la key MCP real, así que el refresco síncrono en `handlers.py` (dos sitios: ~815 y ~888) ahora SÍ llama a Compass y tarda >2s. Esa espera se come la ventana de 3s del `trigger_id` → `views.open` expira. Antes fallaba al instante con el sentinel (no-op).

## Fix (mínimo)
En AMBOS sitios de refresco síncrono dentro del flujo del modal:
1. **Abrir el modal PRIMERO** (`views.open` / `ack(view=...)` con el snapshot de la sesión actual, sin esperar red de Compass).
2. **Refrescar DESPUÉS en background** (ThreadPoolExecutor existente, `submit` SIN `.result()` / sin wait — fire-and-forget con shutdown(wait=False)). El snapshot se actualiza en su sitio (`_refresh_session_compass_tasks` ya lo hace in-place para re-render); el siguiente paso del wizard se renderiza con el snapshot fresco si el refresco terminó, o con el existente si no. Nada bloquea el render del siguiente paso.
3. El refresco del worker launchd (600s) sigue siendo la red de seguridad.

## Constraints
- NO tocar `refresh_snapshots_now` ni el worker.
- Los sitios: el que precede a `handle_fill_in_form`'s `views.open` (~2055) y el otro sitio de refresco (~888). Identifícalos por la espera `future.result(timeout=...)`.
- Mantener fail-open: si el refresco async lanza, solo log warning (ya existe el patrón).
- Comentarios `ponytail:` NO necesarios; documenta en el docstring por qué es post-open.
- Tests: (a) `views.open` ocurre ANTES de que el refresco resuelva (mock del executor/cliente que bloquea y assert de orden), (b) failure del refresco no rompe el render, (c) regression: modal abre con snapshot existente cuando Compass está lento (simular >3s).

## Gates
`env -u PULSE_COMPASS_WRITE_MODE .venv/bin/python -m pytest app/tests -q` (baseline 75 fallos, solo delta), ruff check+format, commit en `fix/hotfix-trigger-id` desde `main`. NO push, NO deploy.
