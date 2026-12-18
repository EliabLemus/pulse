"""Handler tests for the Compass-aware guided DSU modal flow."""

from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest
from src.core.state import UserSession
from src.modules.standup import handlers

TASKS = [{"key": "TECH-8", "title": "Despliegue Beta", "dueDate": "2026-10-09"}]


class AckRecorder:
    def __init__(self) -> None:
        self.calls: list[dict] = []

    def __call__(self, **kwargs) -> None:
        self.calls.append(kwargs)


class FakeApp:
    """Record the decorators Bolt would register, without Bolt itself."""

    def __init__(self) -> None:
        self.handlers: dict[tuple, object] = {}

    def __getattr__(self, name: str):  # noqa: ANN001
        def factory(*args, **kwargs):  # noqa: ANN002, ANN003
            def deco(fn):
                self.handlers[(name, args[0] if args else None)] = fn
                return fn

            return deco

        return factory


def _registered() -> dict:
    import src.modules.standup.quickstart as quickstart

    with patch.object(quickstart, "register", lambda *a, **k: None):
        app = FakeApp()
        handlers.register_handlers(app)
    return app.handlers


class MemoryStateStore:
    def __init__(self) -> None:
        self._sessions: dict[str, UserSession] = {}

    def get(self, cache_key: str) -> UserSession | None:
        return self._sessions.get(cache_key)

    def save(self, session: UserSession) -> UserSession:
        self._sessions[session.cache_key] = session
        return session

    def clear(self, cache_key: str) -> None:
        self._sessions.pop(cache_key, None)

    def guided_wizard_expired(self, cache_key: str, now=None) -> bool:
        session = self._sessions.get(cache_key)
        if session is None or not session.compass_tasks:
            return False
        from datetime import datetime as _dt
        from datetime import timezone as _tz

        now = now or _dt.now(_tz.utc)
        from src.core import state as _state

        return now - session.started_at >= _state.GUIDED_WIZARD_TTL

    def clear_guided_wizard_if_expired(self, cache_key: str, now=None) -> bool:
        if not self.guided_wizard_expired(cache_key, now=now):
            return False
        self.clear(cache_key)
        return True


@pytest.fixture(autouse=True)
def isolated_handler_state(monkeypatch):
    store = MemoryStateStore()
    monkeypatch.setattr(handlers, "state_store", store)
    return store


def _save(session: UserSession) -> None:
    handlers.state_store.save(session)


def _guided_session(**overrides) -> UserSession:
    defaults: dict = dict(
        cache_key="T1:U1",
        team_id="T1",
        channel="C1",
        standup_name="DSU TechOps",
        compass_tasks=[dict(task) for task in TASKS],
    )
    defaults.update(overrides)
    session = UserSession(**defaults)
    _save(session)
    return session


def _form_body() -> dict:
    return {
        "user": {"id": "U1", "team_id": "T1"},
        "team": {"id": "T1"},
        "trigger_id": "trig-1",
        "actions": [{}],
    }


def _view_body(values: dict) -> dict:
    return {
        "user": {"id": "U1", "team_id": "T1"},
        "team": {"id": "T1"},
        "view": {
            "id": "V-1",
            "callback_id": "guided_standup_modal",
            "private_metadata": "T1:U1",
            "state": {"values": values},
        },
    }


def _has_block(view: dict, block_id: str) -> bool:
    return any(block.get("block_id") == block_id for block in view["blocks"])


def test_fill_in_form_without_compass_tasks_opens_the_legacy_form():
    _guided_session(compass_tasks=[])
    client = MagicMock()

    registered = _registered()
    registered[("action", "fill_in_form")](AckRecorder(), _form_body(), client)

    kwargs = client.views_open.call_args.kwargs
    assert kwargs["view"]["callback_id"] == "standup_form_modal"
    assert kwargs["view"]["private_metadata"] == "T1:U1"


def test_fill_in_form_with_compass_tasks_opens_guided_modal_at_session_step():
    _guided_session(wizard_step=1, wizard_answers={"progress": {"TECH-8": "avance previo"}})
    client = MagicMock()

    registered = _registered()
    registered[("action", "fill_in_form")](AckRecorder(), _form_body(), client)

    view = client.views_open.call_args.kwargs["view"]
    assert view["callback_id"] == "guided_standup_modal"
    assert _has_block(view, "focus_primary_ticket")
    assert view["private_metadata"] == "T1:U1"


def test_step0_key_only_progress_is_rejected_on_the_exact_field():
    _guided_session(wizard_step=0)
    client = MagicMock()
    ack = AckRecorder()

    registered = _registered()
    registered[("view", "guided_standup_modal")](
        ack, _view_body({"progress_TECH-8": {"value": {"value": "TECH-8"}}}), client
    )

    assert len(ack.calls) == 1
    assert ack.calls[0]["response_action"] == "errors"
    assert set(ack.calls[0]["errors"]) == {"progress_TECH-8"}
    client.views_update.assert_not_called()
    session = handlers.state_store.get("T1:U1")
    assert session.wizard_step == 0
    assert "progress" not in session.wizard_answers


def test_step0_identity_only_text_with_no_progress_mark_records_the_mark():
    _guided_session(wizard_step=0)
    client = MagicMock()
    ack = AckRecorder()
    values = {
        "progress_TECH-8": {"value": {"value": "TECH-8"}},
        "sin_avances_TECH-8": {"value": {"selected_options": [{"value": "sin_avances"}]}},
    }

    registered = _registered()
    registered[("view", "guided_standup_modal")](ack, _view_body(values), client)

    assert ack.calls[0]["response_action"] == "update"
    assert _has_block(ack.calls[0]["view"], "focus_primary_ticket")
    client.views_update.assert_not_called()
    session = handlers.state_store.get("T1:U1")
    assert session is not None
    assert session.wizard_answers["progress"] == {}
    assert session.wizard_answers["sin_avances"] == ["TECH-8"]


def test_step0_all_blank_progress_requires_an_explicit_status():
    _guided_session(wizard_step=0)
    client = MagicMock()
    ack = AckRecorder()

    registered = _registered()
    registered[("view", "guided_standup_modal")](ack, _view_body({"progress_TECH-8": {"value": {"value": ""}}}), client)

    assert ack.calls == [
        {"response_action": "errors", "errors": {"progress_TECH-8": "Describe un avance o marca «Sin avances hoy»."}}
    ]
    assert handlers.state_store.get("T1:U1").wizard_step == 0


def test_step0_all_tickets_marked_without_progress_advances_and_persists_marks():
    _guided_session(
        wizard_step=0,
        compass_tasks=[
            {"key": "TECH-8", "title": "Despliegue Beta"},
            {"key": "TECH-9", "title": "Observabilidad"},
        ],
    )
    client = MagicMock()
    ack = AckRecorder()
    values = {
        "progress_TECH-8": {"value": {"value": ""}},
        "sin_avances_TECH-8": {"value": {"selected_options": [{"value": "sin_avances"}]}},
        "progress_TECH-9": {"value": {"value": ""}},
        "sin_avances_TECH-9": {"value": {"selected_options": [{"value": "sin_avances"}]}},
    }

    registered = _registered()
    registered[("view", "guided_standup_modal")](ack, _view_body(values), client)

    assert ack.calls[0]["response_action"] == "update"
    assert _has_block(ack.calls[0]["view"], "focus_primary_ticket")
    client.views_update.assert_not_called()
    session = handlers.state_store.get("T1:U1")
    assert session.wizard_step == 1
    assert session.wizard_answers["progress"] == {}
    assert session.wizard_answers["sin_avances"] == ["TECH-8", "TECH-9"]


def test_step0_requires_an_explicit_status_for_each_ticket():
    _guided_session(
        wizard_step=0,
        compass_tasks=[
            {"key": "TECH-8", "title": "Despliegue Beta"},
            {"key": "TECH-9", "title": "Observabilidad"},
        ],
    )
    client = MagicMock()
    ack = AckRecorder()
    values = {
        "progress_TECH-8": {"value": {"value": ""}},
        "sin_avances_TECH-8": {"value": {"selected_options": [{"value": "sin_avances"}]}},
        "progress_TECH-9": {"value": {"value": ""}},
        "sin_avances_TECH-9": {"value": {"selected_options": []}},
    }

    registered = _registered()
    registered[("view", "guided_standup_modal")](ack, _view_body(values), client)

    assert ack.calls == [
        {"response_action": "errors", "errors": {"progress_TECH-9": "Describe un avance o marca «Sin avances hoy»."}}
    ]
    session = handlers.state_store.get("T1:U1")
    assert session is not None
    assert session.wizard_step == 0


def test_step0_substantive_text_wins_over_the_no_progress_mark():
    _guided_session(
        wizard_step=0,
        compass_tasks=[
            {"key": "TECH-8", "title": "Despliegue Beta"},
            {"key": "TECH-9", "title": "Observabilidad"},
        ],
    )
    client = MagicMock()
    ack = AckRecorder()
    text = "Terminé la validación con Ada y Manuel."
    values = {
        "progress_TECH-8": {"value": {"value": text}},
        "sin_avances_TECH-8": {"value": {"selected_options": [{"value": "sin_avances"}]}},
        "progress_TECH-9": {"value": {"value": ""}},
        "sin_avances_TECH-9": {"value": {"selected_options": [{"value": "sin_avances"}]}},
    }

    registered = _registered()
    registered[("view", "guided_standup_modal")](ack, _view_body(values), client)

    assert ack.calls[0]["response_action"] == "update"
    assert _has_block(ack.calls[0]["view"], "focus_primary_ticket")
    client.views_update.assert_not_called()
    session = handlers.state_store.get("T1:U1")
    assert session is not None
    assert session.wizard_answers["progress"] == {"TECH-8": text}
    assert session.wizard_answers["sin_avances"] == ["TECH-9"]


def test_step0_valid_next_updates_to_step1_and_preserves_values():
    _guided_session(wizard_step=0)
    client = MagicMock()
    ack = AckRecorder()
    text = "TECH-8: terminé la validación del pipeline."

    registered = _registered()
    registered[("view", "guided_standup_modal")](
        ack, _view_body({"progress_TECH-8": {"value": {"value": text}}}), client
    )

    assert len(ack.calls) == 1
    assert ack.calls[0]["response_action"] == "update"
    modal = ack.calls[0]["view"]
    assert modal["callback_id"] == "guided_standup_modal"
    assert _has_block(modal, "focus_primary_ticket")
    client.views_update.assert_not_called()
    session = handlers.state_store.get("T1:U1")
    assert session.wizard_step == 1
    assert session.wizard_answers["progress"]["TECH-8"] == text
    client.chat_postMessage.assert_not_called()


def test_step1_persists_two_focus_items_and_shows_step2():
    from src.modules.standup.compass import CompassClient

    mcp = MagicMock()
    with patch.object(CompassClient, "_call_mcp", mcp):
        _guided_session(wizard_step=1, wizard_answers={"progress": {"TECH-8": "avance previo"}})
        client = MagicMock()
        ack = AckRecorder()
        values = {
            "focus_primary_ticket": {"value": {"selected_option": {"value": "TECH-8"}}},
            "focus_primary_goal": {"value": {"value": "Cerrar el despliegue a producción"}},
            "focus_secondary_ticket": {"value": {"selected_option": {"value": "TECH-9"}}},
            "focus_secondary_goal": {"value": {"value": "Documentar el monitoreo"}},
        }
        session = handlers.state_store.get("T1:U1")
        assert session is not None
        session.compass_tasks.append({"key": "TECH-9", "title": "Observabilidad"})

        registered = _registered()
        registered[("view", "guided_standup_modal")](ack, _view_body(values), client)

    assert len(ack.calls) == 1
    assert ack.calls[0]["response_action"] == "update"
    assert _has_block(ack.calls[0]["view"], "no_blockers")  # step 2 now defaults to the checked Sin bloqueos checkbox
    client.views_update.assert_not_called()
    session = handlers.state_store.get("T1:U1")
    assert session is not None
    assert session.wizard_step == 2
    assert session.wizard_answers["focus_items"] == [
        {"key": "TECH-8", "goal": "Cerrar el despliegue a producción"},
        {"key": "TECH-9", "goal": "Documentar el monitoreo"},
    ]
    assert session.wizard_answers["progress"]["TECH-8"] == "avance previo"
    mcp.assert_not_called()
    client.chat_postMessage.assert_not_called()


def _focus_body(values: dict) -> dict:
    return _view_body({"progress": {}, "sin_avances": [], **values})


def test_step1_secondary_equal_to_primary_is_rejected_and_nothing_is_persisted():
    _guided_session(wizard_step=1, wizard_answers={"progress": {"TECH-8": "avance previo"}})
    client = MagicMock()
    ack = AckRecorder()
    values = {
        "focus_primary_ticket": {"value": {"selected_option": {"value": "TECH-8"}}},
        "focus_primary_goal": {"value": {"value": "Cerrar el despliegue a producción"}},
        "focus_secondary_ticket": {"value": {"selected_option": {"value": "TECH-8"}}},
        "focus_secondary_goal": {"value": {"value": "Duplicado"}},
    }

    registered = _registered()
    registered[("view", "guided_standup_modal")](ack, _focus_body(values), client)

    assert len(ack.calls) == 1
    assert ack.calls[0]["response_action"] == "errors"
    assert ack.calls[0]["errors"] == {"focus_secondary_ticket": "El foco secundario debe ser distinto del principal."}
    client.views_update.assert_not_called()
    session = handlers.state_store.get("T1:U1")
    assert session is not None
    assert session.wizard_step == 1
    assert "focus_items" not in session.wizard_answers


def test_step1_secondary_without_goal_is_rejected_and_nothing_is_persisted():
    _guided_session(wizard_step=1, wizard_answers={"progress": {"TECH-8": "avance previo"}})
    client = MagicMock()
    ack = AckRecorder()
    values = {
        "focus_primary_ticket": {"value": {"selected_option": {"value": "TECH-8"}}},
        "focus_primary_goal": {"value": {"value": "Cerrar el despliegue a producción"}},
        "focus_secondary_ticket": {"value": {"selected_option": {"value": "TECH-9"}}},
        "focus_secondary_goal": {"value": {"value": "   "}},
    }
    session = handlers.state_store.get("T1:U1")
    assert session is not None
    session.compass_tasks.append({"key": "TECH-9", "title": "Observabilidad"})

    registered = _registered()
    registered[("view", "guided_standup_modal")](ack, _focus_body(values), client)

    assert len(ack.calls) == 1
    assert ack.calls[0]["response_action"] == "errors"
    assert ack.calls[0]["errors"] == {"focus_secondary_goal": "Describe el objetivo del foco secundario."}
    client.views_update.assert_not_called()
    session = handlers.state_store.get("T1:U1")
    assert session is not None
    assert session.wizard_step == 1
    assert "focus_items" not in session.wizard_answers


def test_step1_secondary_other_is_rejected_and_missing_primary_reports_both_errors():
    _guided_session(wizard_step=1, wizard_answers={"progress": {"TECH-8": "avance previo"}})
    client = MagicMock()
    ack = AckRecorder()
    values = {
        "focus_primary_ticket": {"value": {}},
        "focus_primary_goal": {"value": {}},
        "focus_secondary_ticket": {"value": {"selected_option": {"value": "other"}}},
        "focus_secondary_goal": {"value": {"value": "Fuera del sprint"}},
    }

    registered = _registered()
    registered[("view", "guided_standup_modal")](ack, _focus_body(values), client)

    assert len(ack.calls) == 1
    assert ack.calls[0]["response_action"] == "errors"
    assert ack.calls[0]["errors"] == {
        "focus_primary_ticket": "Selecciona el foco principal.",
        "focus_primary_goal": "Describe el objetivo del foco principal.",
        "focus_secondary_ticket": "El foco secundario debe ser un ticket del sprint o Ninguno.",
    }
    client.views_update.assert_not_called()
    session = handlers.state_store.get("T1:U1")
    assert session is not None
    assert session.wizard_step == 1
    assert "focus_items" not in session.wizard_answers


def test_step1_secondary_unselected_is_treated_as_optional_none():
    """Slack serializes an untouched optional static_select as null."""
    _guided_session(wizard_step=1, wizard_answers={"progress": {"TECH-8": "avance previo"}})
    client = MagicMock()
    ack = AckRecorder()
    values = {
        "focus_primary_ticket": {"value": {"selected_option": {"value": "TECH-8"}}},
        "focus_primary_goal": {"value": {"value": "Cerrar el despliegue a producción"}},
        "focus_secondary_ticket": {"value": {"selected_option": None}},
        "focus_secondary_goal": {"value": {"value": None}},
    }

    registered = _registered()
    registered[("view", "guided_standup_modal")](ack, _focus_body(values), client)

    assert len(ack.calls) == 1
    assert ack.calls[0]["response_action"] == "update"
    assert _has_block(ack.calls[0]["view"], "no_blockers")  # step 2 now defaults to the checked Sin bloqueos checkbox
    session = handlers.state_store.get("T1:U1")
    assert session is not None
    assert session.wizard_step == 2
    assert session.wizard_answers["focus_items"] == [{"key": "TECH-8", "goal": "Cerrar el despliegue a producción"}]


def test_step1_secondary_none_persists_only_the_primary_focus():
    _guided_session(wizard_step=1, wizard_answers={"progress": {"TECH-8": "avance previo"}})
    client = MagicMock()
    ack = AckRecorder()
    values = {
        "focus_primary_ticket": {"value": {"selected_option": {"value": "TECH-8"}}},
        "focus_primary_goal": {"value": {"value": "Cerrar el despliegue a producción"}},
        "focus_secondary_ticket": {"value": {"selected_option": {"value": "none"}}},
        "focus_secondary_goal": {"value": {}},
    }

    registered = _registered()
    registered[("view", "guided_standup_modal")](ack, _focus_body(values), client)

    assert len(ack.calls) == 1
    assert ack.calls[0]["response_action"] == "update"
    assert _has_block(ack.calls[0]["view"], "no_blockers")  # step 2 now defaults to the checked Sin bloqueos checkbox
    client.views_update.assert_not_called()
    session = handlers.state_store.get("T1:U1")
    assert session is not None
    assert session.wizard_step == 2
    assert session.wizard_answers["focus_items"] == [{"key": "TECH-8", "goal": "Cerrar el despliegue a producción"}]


def test_step2_final_submission_queues_ticket_comments_and_posts_one_root_message():
    with (
        patch.object(handlers, "_persist_guided_submission", return_value=42) as persist,
        patch.object(
            handlers,
            "claim_guided_delivery",
            side_effect=lambda _standup_id: {
                "channel_id": "C1",
                "channel_text": persist.call_args.kwargs["channel_text"],
                "channel_blocks": persist.call_args.kwargs["channel_blocks"],
            },
        ),
        patch.object(handlers, "mark_guided_delivery_delivered") as mark_delivered,
    ):
        _guided_session(
            schedule_id=7,
            wizard_step=2,
            compass_tasks=[
                {"key": "TECH-8", "title": "Despliegue Beta", "url": "https://compass.zubale.com/tickets/TECH-8"},
                {
                    "key": "TECH-9",
                    "title": "Observabilidad",
                    "url": "https://compass.zubale.com/portal/tasks/1e2a76cd-29c7-4747-bebc-3e6474956540",
                },
            ],
            wizard_answers={
                "progress": {"TECH-8": "Terminé la validación del pipeline."},
                "sin_avances": ["TECH-9"],
                "focus_items": [
                    {"key": "TECH-8", "goal": "Cerrar el despliegue a producción"},
                    {"key": "TECH-9", "goal": "Documentar el monitoreo"},
                ],
            },
        )
        client = MagicMock()
        client.chat_postMessage.side_effect = [{"ts": "1791218007.640279"}, {}]
        ack = AckRecorder()

        registered = _registered()
        registered[("view", "guided_standup_modal")](
            ack, _view_body({"blockers": {"value": {"value": "Ninguno"}}}), client
        )

    assert ack.calls == [{}]
    assert persist.call_args.kwargs["answers"] == [
        "TECH-8: Terminé la validación del pipeline.\nTECH-9: Sin avances hoy",
        "TECH-8: Cerrar el despliegue a producción\nTECH-9: Documentar el monitoreo",
        "Ninguno",
    ]
    assert persist.call_args.kwargs["comments"] == [
        {"ticket_key": "TECH-8", "body": "Avance de U1:\nTerminé la validación del pipeline."}
    ]
    channel_post = client.chat_postMessage.call_args_list[0].kwargs
    assert channel_post["channel"] == "C1"
    assert channel_post["unfurl_links"] is False
    assert channel_post["unfurl_media"] is False
    assert channel_post["text"] == (
        "*<@U1>*\n"
        "*Avances*\n\n"
        "• <https://compass.zubale.com/portal/tasks/TECH-8|TECH-8> — *Despliegue Beta*\n"
        "  Terminé la validación del pipeline.\n"
        "• <https://compass.zubale.com/portal/tasks/1e2a76cd-29c7-4747-bebc-3e6474956540|TECH-9> — *Observabilidad*\n"
        "  _Sin avances hoy_\n\n"
        "*Foco de hoy*\n"
        "• TECH-8 — *Despliegue Beta*\n"
        "  Cerrar el despliegue a producción\n"
        "• <https://compass.zubale.com/portal/tasks/1e2a76cd-29c7-4747-bebc-3e6474956540|TECH-9> — *Observabilidad*\n"
        "  Documentar el monitoreo"
    )
    assert [block["type"] for block in channel_post["blocks"]] == [
        "header",
        "context",
        "section",  # *Avances*
        "section",  # TECH-8
        "divider",
        "section",  # TECH-9
        "divider",
        "section",  # *Foco de hoy*
    ]
    assert channel_post["blocks"][2]["text"]["text"] == "*Avances*"
    assert channel_post["blocks"][3]["text"]["text"].startswith(
        "<https://compass.zubale.com/portal/tasks/TECH-8|TECH-8>"
    )
    assert "TECH-55" not in str(channel_post["blocks"])
    assert "TECH-8" in str(channel_post["blocks"])
    assert "TECH-9" in str(channel_post["blocks"])
    mark_delivered.assert_called_once_with(42, "1791218007.640279")
    assert client.chat_postMessage.call_args_list[1].kwargs["channel"] == "U1"
    assert handlers.state_store.get("T1:U1") is None


def test_guided_channel_post_never_links_a_non_compass_task_url():
    text = handlers._format_guided_channel_post(
        "U1",
        [{"key": "TECH-8", "title": "Deploy", "url": "https://example.com/keep"}],
        {"progress": {"TECH-8": "Listo"}},
    )

    assert "• <https://compass.zubale.com/portal/tasks/TECH-8|TECH-8> — *Deploy*" in text
    assert "https://example.com/keep" not in text


def test_guided_channel_post_with_stale_or_freeform_focus_key_stays_plain():
    import json

    answers = {
        "progress": {"TECH-8": "Listo"},
        "focus_items": [
            {"key": "TECH-99", "goal": "Ticket que ya no está en el snapshot"},
            {"key": "other", "goal": "Investigar la alerta de Cloud Run"},
        ],
    }
    text = handlers._format_guided_channel_post("U1", [{"key": "TECH-8", "title": "Deploy"}], answers)
    blocks = handlers.build_guided_channel_message("U1", [{"key": "TECH-8", "title": "Deploy"}], answers)["blocks"]

    assert "TECH-99" not in text
    assert "• Prioridad no asociada a ticket" in text
    assert "Investigar la alerta de Cloud Run" in text
    assert str(blocks).count("Prioridad no asociada a ticket") == 2
    assert "https://" not in json.dumps(blocks[-1], ensure_ascii=False)


def test_step2_claims_legacy_priority_answers_and_posts_historical_delivery_text_only():
    with (
        patch.object(handlers, "_persist_guided_submission", return_value=42) as persist,
        patch.object(
            handlers,
            "claim_guided_delivery",
            side_effect=lambda _standup_id: {
                "channel_id": "C1",
                "channel_text": persist.call_args.kwargs["channel_text"],
                "channel_blocks": None,
            },
        ),
        patch.object(handlers, "mark_guided_delivery_delivered") as mark_delivered,
    ):
        _guided_session(
            schedule_id=7,
            wizard_step=2,
            wizard_answers={
                "progress": {"TECH-8": "Terminé la validación del pipeline."},
                "priority_key": "TECH-8",
                "priority_goal": "Cerrar el despliegue a producción",
            },
        )
        client = MagicMock()
        client.chat_postMessage.side_effect = [{"ts": "1791218007.640279"}, {}]
        ack = AckRecorder()

        registered = _registered()
        registered[("view", "guided_standup_modal")](
            ack, _view_body({"blockers": {"value": {"value": "Ninguno"}}}), client
        )

    assert ack.calls == [{}]
    assert persist.call_args.kwargs["answers"][1] == "TECH-8: Cerrar el despliegue a producción"
    channel_post = client.chat_postMessage.call_args_list[0].kwargs
    assert channel_post["channel"] == "C1"
    assert "blocks" not in channel_post
    assert "*Foco de hoy*" in channel_post["text"]
    mark_delivered.assert_called_once_with(42, "1791218007.640279")
    assert handlers.state_store.get("T1:U1") is None


def test_step1_modal_restores_a_legacy_single_focus_session():
    _guided_session(
        wizard_step=1,
        wizard_answers={
            "progress": {"TECH-8": "avance previo"},
            "priority_key": "TECH-8",
            "priority_goal": "Cerrar el despliegue a producción",
        },
    )
    client = MagicMock()

    registered = _registered()
    registered[("action", "fill_in_form")](AckRecorder(), _form_body(), client)

    blocks = client.views_open.call_args.kwargs["view"]["blocks"]
    primary = next(block for block in blocks if block.get("block_id") == "focus_primary_ticket")
    secondary = next(block for block in blocks if block.get("block_id") == "focus_secondary_ticket")
    assert primary["element"]["initial_option"]["value"] == "TECH-8"
    goal = next(block for block in blocks if block.get("block_id") == "focus_primary_goal")
    assert goal["element"]["initial_value"] == "Cerrar el despliegue a producción"
    assert "initial_option" not in secondary["element"]


def test_guided_channel_failure_marks_delivery_unknown_and_keeps_the_session():
    delivery = {"channel_id": "C1", "channel_text": "*<@U1>*\nAvance"}
    with (
        patch.object(handlers, "_persist_guided_submission", return_value=42),
        patch.object(handlers, "claim_guided_delivery", return_value=delivery),
        patch.object(handlers, "mark_guided_delivery_unknown") as mark_unknown,
    ):
        _guided_session(
            schedule_id=7,
            wizard_step=2,
            wizard_answers={"progress": {"TECH-8": "Listo"}, "priority_goal": "Cerrar despliegue"},
        )
        client = MagicMock()
        client.chat_postMessage.side_effect = RuntimeError("request outcome unknown")
        ack = AckRecorder()

        registered = _registered()
        registered[("view", "guided_standup_modal")](
            ack, _view_body({"blockers": {"value": {"value": "Ninguno"}}}), client
        )

    mark_unknown.assert_called_once()
    assert mark_unknown.call_args.args[0] == 42
    assert handlers.state_store.get("T1:U1") is not None


def test_step2_final_submission_does_not_call_compass_from_the_daemon():
    from src.modules.standup.compass import CompassClient

    mcp = MagicMock()
    delivery = {"channel_id": "C1", "channel_text": "*<@U1>*\nAvance"}
    with (
        patch.object(CompassClient, "_call_mcp", mcp),
        patch.object(handlers, "_persist_guided_submission", return_value=42),
        patch.object(handlers, "claim_guided_delivery", return_value=delivery),
        patch.object(handlers, "mark_guided_delivery_delivered"),
    ):
        _guided_session(
            schedule_id=7,
            wizard_step=2,
            wizard_answers={
                "progress": {"TECH-8": "Terminé la validación del pipeline."},
                "priority_key": "TECH-8",
                "priority_goal": "Cerrar el despliegue a producción",
            },
        )
        client = MagicMock()
        client.chat_postMessage.side_effect = [{"ts": "1791218007.640279"}, {}]
        ack = AckRecorder()

        registered = _registered()
        registered[("view", "guided_standup_modal")](
            ack, _view_body({"blockers": {"value": {"value": "Necesito acceso a staging"}}}), client
        )

    assert ack.calls == [{}]
    assert [call.kwargs["channel"] for call in client.chat_postMessage.call_args_list] == ["C1", "U1"]
    client.views_update.assert_not_called()
    mcp.assert_not_called()
    assert handlers.state_store.get("T1:U1") is None


def test_step2_persistence_failure_keeps_session_for_retry_and_never_confirms_success():
    _guided_session(
        schedule_id=7,
        wizard_step=2,
        wizard_answers={
            "progress": {"TECH-8": "Terminé la validación del pipeline."},
            "priority_goal": "Cerrar el despliegue a producción",
        },
    )
    client = MagicMock()
    ack = AckRecorder()

    with patch.object(handlers, "_persist_guided_submission", return_value=None):
        registered = _registered()
        registered[("view", "guided_standup_modal")](
            ack, _view_body({"blockers": {"value": {"value": "Necesito acceso a staging"}}}), client
        )

    assert ack.calls == [{}]
    session = handlers.state_store.get("T1:U1")
    assert session is not None
    assert session.wizard_step == 2
    assert session.wizard_answers["blockers"] == "Necesito acceso a staging"
    assert client.chat_postMessage.call_args.kwargs["channel"] == "U1"
    assert "No pude guardar" in client.chat_postMessage.call_args.kwargs["text"]
    assert "✅" not in client.chat_postMessage.call_args.kwargs["text"]


def test_guided_back_restores_no_progress_marks():
    _guided_session(wizard_step=1, wizard_answers={"progress": {}, "sin_avances": ["TECH-8"]})
    client = MagicMock()
    ack = AckRecorder()
    body = _view_body(
        {
            "focus_primary_ticket": {"value": {"selected_option": {"value": "TECH-8"}}},
            "focus_primary_goal": {"value": {"value": "Cerrar el despliegue a producción"}},
        }
    )

    registered = _registered()
    registered[("action", "guided_back")](ack, body, client)

    view = client.views_update.call_args.kwargs["view"]
    marked = next(block for block in view["blocks"] if block.get("block_id") == "sin_avances_TECH-8")
    assert marked["element"]["initial_options"][0]["value"] == "sin_avances"


def test_guided_back_from_priority_preserves_values_and_returns_to_progress():
    _guided_session(wizard_step=1, wizard_answers={"progress": {"TECH-8": "avance previo"}})
    client = MagicMock()
    ack = AckRecorder()
    body = _view_body(
        {
            "focus_primary_ticket": {"value": {"selected_option": {"value": "TECH-8"}}},
            "focus_primary_goal": {"value": {"value": "Cerrar el despliegue a producción"}},
        }
    )

    registered = _registered()
    registered[("action", "guided_back")](ack, body, client)

    assert ack.calls == [{}]
    assert client.views_update.call_args.kwargs["view_id"] == "V-1"
    assert _has_block(client.views_update.call_args.kwargs["view"], "progress_TECH-8")
    session = handlers.state_store.get("T1:U1")
    assert session.wizard_step == 0
    assert session.wizard_answers["focus_items"] == [{"key": "TECH-8", "goal": "Cerrar el despliegue a producción"}]


def _toggle_body(*, checked: bool, blockers_value: str | None = None) -> dict:
    values: dict = {
        "no_blockers": {"no_blockers_toggle": {"selected_options": [{"value": "no_blockers"}] if checked else []}}
    }
    if blockers_value is not None:
        values["blockers"] = {"value": {"value": blockers_value}}
    return {
        "user": {"id": "U1", "team_id": "T1"},
        "team": {"id": "T1"},
        "trigger_id": "trig-1",
        "actions": [
            {
                "action_id": "no_blockers_toggle",
                "block_id": "no_blockers",
                "selected_options": [{"value": "no_blockers"}] if checked else [],
            }
        ],
        "view": {
            "id": "V-1",
            "callback_id": "guided_standup_modal",
            "private_metadata": "T1:U1",
            "state": {"values": values},
        },
    }


def _submit_values(*, checked: bool | None, blockers_value: str | None = None) -> dict:
    values: dict = {}
    if checked is not None:
        values["no_blockers"] = {
            "no_blockers_toggle": {"selected_options": [{"value": "no_blockers"}] if checked else []}
        }
    if blockers_value is not None:
        values["blockers"] = {"value": {"value": blockers_value}}
    return values


class TestNoBlockersToggle:
    """The `Sin bloqueos` checkbox on step 2: UI, state and submission rules."""

    def _step2_session(self, **answer_overrides) -> None:
        answers = {
            "progress": {"TECH-8": "Terminé la validación del pipeline."},
            "focus_items": [{"key": "TECH-8", "goal": "Cerrar el despliegue a producción"}],
        }
        answers.update(answer_overrides)
        _guided_session(wizard_step=2, wizard_answers=answers)

    def test_uncheck_rerenders_the_same_modal_with_the_field(self):
        self._step2_session()
        client = MagicMock()
        ack = AckRecorder()

        registered = _registered()
        registered[("action", "no_blockers_toggle")](ack, _toggle_body(checked=False), client)

        assert ack.calls == [{}]
        kwargs = client.views_update.call_args.kwargs
        assert kwargs["view_id"] == "V-1"
        view = kwargs["view"]
        assert _has_block(view, "blockers")
        session = handlers.state_store.get("T1:U1")
        assert session.wizard_answers["no_blockers"] is False
        # Other answers survive the toggle.
        assert session.wizard_answers["progress"] == {"TECH-8": "Terminé la validación del pipeline."}

    def test_recheck_collapses_the_field_and_keeps_the_typed_draft(self):
        self._step2_session()
        client = MagicMock()
        ack = AckRecorder()
        registered = _registered()
        toggle = registered[("action", "no_blockers_toggle")]

        toggle(AckRecorder(), _toggle_body(checked=False, blockers_value="Necesito acceso a staging"), client)
        toggle(ack, _toggle_body(checked=True, blockers_value="Necesito acceso a staging"), client)

        assert ack.calls == [{}]
        view = client.views_update.call_args.kwargs["view"]
        assert not _has_block(view, "blockers")
        session = handlers.state_store.get("T1:U1")
        assert session.wizard_answers["no_blockers"] is True
        # Draft preserved for a later uncheck.
        assert session.wizard_answers["blockers"] == "Necesito acceso a staging"

    def test_checked_submission_stores_exactly_the_canonical_phrase(self):
        from src.modules.standup.blockers import reports_a_blocker

        self._step2_session()
        client = MagicMock()
        client.chat_postMessage.side_effect = [{"ts": "1.1"}, {}]
        ack = AckRecorder()

        with (
            patch.object(handlers, "_persist_guided_submission", return_value=42) as persist,
            patch.object(
                handlers,
                "claim_guided_delivery",
                return_value={"channel_id": "C1", "channel_text": "t", "channel_blocks": None},
            ),
            patch.object(handlers, "mark_guided_delivery_delivered"),
        ):
            registered = _registered()
            registered[("view", "guided_standup_modal")](ack, _view_body(_submit_values(checked=True)), client)

        assert persist.call_args.kwargs["answers"][2] == "Sin bloqueos"
        assert reports_a_blocker(persist.call_args.kwargs["answers"][2]) is False
        assert "*Bloqueos*" not in persist.call_args.kwargs["channel_text"]
        # The Sin bloqueos badge lives in the context block of the Block Kit body.
        assert "Sin bloqueos" in str(persist.call_args.kwargs["channel_blocks"])

    def test_unchecked_submission_with_whitespace_is_rejected_on_the_field(self):
        self._step2_session()
        client = MagicMock()
        ack = AckRecorder()

        registered = _registered()
        registered[("view", "guided_standup_modal")](
            ack, _view_body(_submit_values(checked=False, blockers_value="   ")), client
        )

        assert ack.calls == [
            {"response_action": "errors", "errors": {"blockers": "Describe el bloqueo o marca «Sin bloqueos»."}}
        ]
        client.views_update.assert_not_called()
        session = handlers.state_store.get("T1:U1")
        assert session.wizard_step == 2

    def test_unchecked_submission_with_substantive_text_persists_it(self):
        self._step2_session()
        client = MagicMock()
        client.chat_postMessage.side_effect = [{"ts": "1.1"}, {}]
        ack = AckRecorder()

        with (
            patch.object(handlers, "_persist_guided_submission", return_value=42) as persist,
            patch.object(
                handlers,
                "claim_guided_delivery",
                return_value={"channel_id": "C1", "channel_text": "t", "channel_blocks": None},
            ),
            patch.object(handlers, "mark_guided_delivery_delivered"),
        ):
            registered = _registered()
            registered[("view", "guided_standup_modal")](
                ack, _view_body(_submit_values(checked=False, blockers_value="Necesito acceso a staging")), client
            )

        assert persist.call_args.kwargs["answers"][2] == "Necesito acceso a staging"

    def test_back_from_step2_keeps_check_state_and_draft_then_forward_restores_them(self):
        self._step2_session(no_blockers=False, blockers="Necesito acceso a staging")
        client = MagicMock()
        ack = AckRecorder()
        registered = _registered()

        # Back from step 2 with the field visible saves draft + check state.
        registered[("action", "guided_back")](
            ack, _toggle_body(checked=False, blockers_value="Necesito acceso a staging"), client
        )
        session = handlers.state_store.get("T1:U1")
        assert session.wizard_step == 1
        assert session.wizard_answers["no_blockers"] is False
        assert session.wizard_answers["blockers"] == "Necesito acceso a staging"

        # Forward again: step 2 rerenders unchecked with the draft, so a real
        # blocker never silently becomes "no blockers".
        registered[("view", "guided_standup_modal")](
            ack,
            _view_body(
                {
                    "focus_primary_ticket": {"value": {"selected_option": {"value": "TECH-8"}}},
                    "focus_primary_goal": {"value": {"value": "Cerrar el despliegue a producción"}},
                }
            ),
            client,
        )
        view = ack.calls[-1]["view"]
        assert view["callback_id"] == "guided_standup_modal"
        assert _has_block(view, "blockers")
        assert "Necesito acceso a staging" in str(view["blocks"])
        toggle = next(block for block in view["blocks"] if block.get("block_id") == "no_blockers")
        assert "initial_options" not in toggle["element"]

    def test_back_from_checked_step2_then_forward_stays_checked(self):
        self._step2_session(no_blockers=True)
        client = MagicMock()
        ack = AckRecorder()
        registered = _registered()

        registered[("action", "guided_back")](ack, _toggle_body(checked=True), client)
        session = handlers.state_store.get("T1:U1")
        assert session.wizard_answers["no_blockers"] is True

        registered[("view", "guided_standup_modal")](
            ack,
            _view_body(
                {
                    "focus_primary_ticket": {"value": {"selected_option": {"value": "TECH-8"}}},
                    "focus_primary_goal": {"value": {"value": "Cerrar el despliegue a producción"}},
                }
            ),
            client,
        )
        view = ack.calls[-1]["view"]
        assert not _has_block(view, "blockers")
        toggle = next(block for block in view["blocks"] if block.get("block_id") == "no_blockers")
        assert toggle["element"]["initial_options"][0]["value"] == "no_blockers"


class TestFillInFormRefreshesCompassContext:
    """Open from the current snapshot, then refresh for subsequent renders."""

    @pytest.fixture
    def inline_refresh(self):
        with patch("concurrent.futures.ThreadPoolExecutor") as executor:
            executor.return_value.submit.side_effect = lambda fn, *args: fn(*args)
            yield

    _ENV = {"COMPASS_API_KEY": "k", "COMPASS_TEAM": "TECH"}

    def test_fresh_empty_session_opens_legacy_before_refresh(self, inline_refresh):
        _guided_session(compass_tasks=[], compass_context_state="fresh_empty")
        client = MagicMock()
        new_tasks = [{"key": "TECH-12", "title": "nueva", "statusCategory": "active"}]

        with (
            patch("src.core.db.get_member_email", lambda t, u: "u1@zubale.com", create=True),
            patch("src.modules.standup.context_worker.refresh_snapshots_now", return_value=True) as refresh,
            patch(
                "src.modules.standup.compass_context.compass_context_for_members",
                return_value={"U1": new_tasks},
            ),
            patch("src.modules.standup.handlers.os.environ", self._ENV),
        ):
            registered = _registered()
            registered[("action", "fill_in_form")](AckRecorder(), _form_body(), client)

        refresh.assert_called_once()
        view = client.views_open.call_args.kwargs["view"]
        assert view["callback_id"] == "standup_form_modal"
        assert handlers.state_store.get("T1:U1").compass_tasks == new_tasks
        assert view["private_metadata"] == "T1:U1"

    def test_still_empty_session_opens_the_legacy_form(self, inline_refresh):
        _guided_session(compass_tasks=[], compass_context_state="fresh_empty")
        client = MagicMock()

        with (
            patch("src.core.db.get_member_email", lambda t, u: "u1@zubale.com", create=True),
            patch("src.modules.standup.context_worker.refresh_snapshots_now", return_value=True),
            patch("src.modules.standup.compass_context.compass_context_for_members", return_value={"U1": []}),
            patch("src.modules.standup.handlers.os.environ", self._ENV),
        ):
            registered = _registered()
            registered[("action", "fill_in_form")](AckRecorder(), _form_body(), client)

        assert client.views_open.call_args.kwargs["view"]["callback_id"] == "standup_form_modal"

    def test_session_without_compass_context_never_refreshes(self):
        _guided_session(compass_tasks=[], compass_context_state="unavailable")
        client = MagicMock()

        with (
            patch("src.modules.standup.handlers.os.environ", self._ENV),
            patch.object(
                handlers,
                "_queue_compass_refresh",
                side_effect=AssertionError("legacy sessions must not refresh"),
            ),
        ):
            registered = _registered()
            registered[("action", "fill_in_form")](AckRecorder(), _form_body(), client)

        assert client.views_open.call_args.kwargs["view"]["callback_id"] == "standup_form_modal"

    def test_modal_opens_before_a_slow_refresh(self):
        """The trigger_id window is short: a hanging refresh must not eat it."""
        import time
        from threading import Event

        refreshed = Event()
        order = []
        _guided_session(compass_tasks=[{"key": "TECH-8", "title": "old"}])
        client = MagicMock()

        client.views_open.side_effect = lambda **kwargs: order.append("open")

        def hanging_refresh(team_id):  # noqa: ANN001
            order.append("refresh")
            time.sleep(3.1)
            return True

        with (
            patch("src.core.db.get_member_email", lambda t, u: "u1@zubale.com", create=True),
            patch("src.modules.standup.context_worker.refresh_snapshots_now", hanging_refresh),
            patch(
                "src.modules.standup.compass_context.compass_context_for_members",
                return_value={"U1": [{"key": "TECH-12"}]},
            ),
            patch("src.modules.standup.handlers.os.environ", self._ENV),
        ):
            save = handlers.state_store.save
            with patch.object(handlers.state_store, "save", side_effect=lambda s: (save(s), refreshed.set())):
                started = time.monotonic()
                registered = _registered()
                registered[("action", "fill_in_form")](AckRecorder(), _form_body(), client)
                elapsed = time.monotonic() - started
                assert refreshed.wait(5)

        assert order == ["open", "refresh"]
        assert handlers.state_store.get("T1:U1").compass_tasks == [{"key": "TECH-12"}]
        assert elapsed < 3
        assert _has_block(client.views_open.call_args.kwargs["view"], "progress_TECH-8")

    def test_refresh_failure_from_fill_in_form_still_opens_the_modal(self, inline_refresh, caplog):
        _guided_session(compass_tasks=[{"key": "TECH-8", "title": "old"}])
        client = MagicMock()

        with (
            patch("src.core.db.get_member_email", lambda t, u: "u1@zubale.com", create=True),
            patch("src.modules.standup.context_worker.refresh_snapshots_now", side_effect=RuntimeError("down")),
            patch("src.modules.standup.handlers.os.environ", self._ENV),
        ):
            registered = _registered()
            registered[("action", "fill_in_form")](AckRecorder(), _form_body(), client)

        assert _has_block(client.views_open.call_args.kwargs["view"], "progress_TECH-8")
        assert "Could not refresh Compass tasks for T1/U1: down" in caplog.text

    def test_empty_to_nonempty_transition_resets_the_wizard_ttl(self, inline_refresh):
        """A stale fresh-empty session must not TTL-expire on first submission."""
        from datetime import datetime, timedelta, timezone

        _guided_session(compass_tasks=[], compass_context_state="fresh_empty")
        session = handlers.state_store.get("T1:U1")
        assert session is not None
        stale_start = datetime.now(timezone.utc) - timedelta(hours=21)
        session.started_at = stale_start
        handlers.state_store.save(session)
        client = MagicMock()

        with (
            patch("src.core.db.get_member_email", lambda t, u: "u1@zubale.com", create=True),
            patch("src.modules.standup.context_worker.refresh_snapshots_now", return_value=True),
            patch(
                "src.modules.standup.compass_context.compass_context_for_members",
                return_value={"U1": [{"key": "TECH-12", "title": "nueva"}]},
            ),
            patch("src.modules.standup.handlers.os.environ", self._ENV),
        ):
            registered = _registered()
            registered[("action", "fill_in_form")](AckRecorder(), _form_body(), client)

        assert client.views_open.call_args.kwargs["view"]["callback_id"] == "standup_form_modal"
        session = handlers.state_store.get("T1:U1")
        assert session is not None
        assert session.compass_tasks
        assert session.started_at > stale_start
        assert not handlers.state_store.clear_guided_wizard_if_expired("T1:U1")


class TestRefreshSessionCompassTasks:
    """The respond button must show tasks moved to in-progress after the morning DM."""

    def _session(self):
        return _guided_session(compass_tasks=[{"key": "TECH-8", "title": "old", "statusCategory": "active"}])

    def test_updates_compass_tasks_after_refresh(self):
        session = self._session()
        session.compass_tasks = [{"key": "TECH-8", "title": "old", "statusCategory": "active"}]
        db_mock = MagicMock()
        db_mock.get_member_email.return_value = "u1@zubale.com"

        new_tasks = [
            {"key": "TECH-8", "title": "old", "statusCategory": "active"},
            {"key": "TECH-12", "title": "nueva", "statusCategory": "active"},
        ]

        with (
            patch("src.core.db.get_member_email", db_mock.get_member_email, create=True),
            patch("src.modules.standup.context_worker.refresh_snapshots_now", return_value=True),
            patch(
                "src.modules.standup.compass_context.compass_context_for_members",
                return_value={"U1": new_tasks},
            ),
            patch("src.modules.standup.handlers.os.environ", {"COMPASS_API_KEY": "k", "COMPASS_TEAM": "TECH"}),
        ):
            handlers._refresh_session_compass_tasks("T1", "U1", session)

        assert [t["key"] for t in session.compass_tasks] == ["TECH-8", "TECH-12"]

    def test_unavailable_context_keeps_existing_snapshot(self):
        session = self._session()
        session.compass_tasks = [{"key": "TECH-8", "title": "old", "statusCategory": "active"}]
        db_mock = MagicMock()
        db_mock.get_member_email.return_value = "u1@zubale.com"

        with (
            patch("src.core.db.get_member_email", db_mock.get_member_email, create=True),
            patch("src.modules.standup.context_worker.refresh_snapshots_now", return_value=True),
            patch(
                "src.modules.standup.compass_context.compass_context_for_members",
                return_value={"U1": None},
            ),
            patch("src.modules.standup.handlers.os.environ", {"COMPASS_API_KEY": "k", "COMPASS_TEAM": "TECH"}),
        ):
            handlers._refresh_session_compass_tasks("T1", "U1", session)

        assert [t["key"] for t in session.compass_tasks] == ["TECH-8"]

    def test_missing_env_is_a_noop(self):
        session = self._session()
        session.compass_tasks = [{"key": "TECH-8", "title": "old", "statusCategory": "active"}]

        with patch("src.modules.standup.handlers.os.environ", {}):
            handlers._queue_compass_refresh("T1", "U1", session)

        assert [t["key"] for t in session.compass_tasks] == ["TECH-8"]


@pytest.mark.parametrize(
    ("key", "note", "errors"),
    [
        (None, "Lo terminé", {"closure_ticket": "Elige el ticket de la lista"}),
        ("TECH-9", " ", {"closure_note": "Escribe qué cerraste"}),
        ("TECH-404", "Lo terminé", {"closure_ticket": "Elige el ticket de la lista"}),
    ],
)
def test_closure_requires_listed_ticket_and_note(key, note, errors):
    _guided_session(done_tasks=[{"key": "TECH-9", "title": "Migración"}], wizard_step=1)
    ack = AckRecorder()
    _registered()[("view", "guided_standup_modal")](
        ack,
        _view_body(
            {
                "closure_ticket": {"value": {"selected_option": {"value": key} if key else None}},
                "closure_note": {"value": {"value": note}},
            }
        ),
        MagicMock(),
    )
    assert ack.calls == [{"response_action": "errors", "errors": errors}]


def test_closure_navigation_and_durable_delivery(monkeypatch):
    from src.modules.standup import user_keys

    monkeypatch.setattr(user_keys, "active_key_for_user", lambda _: "cmp_user")
    session = _guided_session(done_tasks=[{"key": "TECH-9", "title": "Migración"}], schedule_id=1)
    registered = _registered()
    submit = registered[("view", "guided_standup_modal")]
    client = MagicMock()
    ack = AckRecorder()
    submit(
        ack,
        _view_body({"sin_avances_resto": {"value": {"selected_options": [{"value": "sin_avances_resto"}]}}}),
        client,
    )
    modal = ack.calls[-1]["view"]
    select, note, back = modal["blocks"][-3:]
    assert select["optional"] and note["optional"]
    assert select["label"]["text"] == "¿Cerraste algún ticket ayer?"
    assert select["element"]["type"] == "static_select"
    assert select["element"]["placeholder"]["text"] == "Ninguno"
    assert select["element"]["options"][0]["text"]["text"] == "TECH-9 — Migración"
    assert note["label"]["text"] == "¿Qué avance cerró el ticket?"
    assert note["element"]["type"] == "plain_text_input"
    assert back["block_id"] == "guided_nav"
    values = {
        "closure_ticket": {"value": {"selected_option": {"value": "TECH-9"}}},
        "closure_note": {"value": {"value": "Validé el traslado"}},
    }
    submit(ack, _view_body(values), client)
    assert _has_block(ack.calls[-1]["view"], "focus_primary_ticket")
    registered[("action", "guided_back")](ack, _view_body({}), client)
    select, note, _ = client.views_update.call_args.kwargs["view"]["blocks"][-3:]
    assert select["element"]["initial_option"]["value"] == "TECH-9"
    assert note["element"]["initial_value"] == "Validé el traslado"
    submit(ack, _view_body(values), client)
    assert session.wizard_answers["closure_ticket"] == "TECH-9"
    session.wizard_step = 3
    with (
        patch.object(handlers, "_persist_guided_submission", return_value=9) as saved,
        patch.object(handlers, "claim_guided_delivery", return_value=None),
    ):
        submit(ack, _view_body({}), client)
    payload = saved.call_args.kwargs
    expected = "*Cierres*\n• <https://compass.zubale.com/portal/tasks/TECH-9|TECH-9> — Migración: Validé el traslado"
    assert expected in payload["channel_text"]
    assert any(block.get("text", {}).get("text") == expected for block in payload["channel_blocks"])
    assert payload["comments"] == [{"ticket_key": "TECH-9", "body": "Validé el traslado", "allow_done": True}]


def test_done_only_snapshot_opens_closure_first_and_can_skip_to_focus(monkeypatch):
    import src.core.db as db
    from src.core.state import _deserialize, _serialize

    monkeypatch.setattr(db, "get_member_email", lambda *args: "ana@example.com")
    monkeypatch.setattr(db, "get_done_compass_tasks", lambda *args: [{"key": "OPS-9", "title": "Migración"}])
    session = _guided_session(compass_tasks=[], compass_context_state="fresh_empty")
    client = MagicMock()
    ack = AckRecorder()
    registered = _registered()
    registered[("action", "fill_in_form")](ack, _form_body(), client)
    assert _has_block(client.views_open.call_args.kwargs["view"], "closure_ticket")
    registered[("view", "guided_standup_modal")](ack, _view_body({}), client)
    assert _has_block(ack.calls[-1]["view"], "focus_primary_ticket")
    assert _deserialize(_serialize(session)).done_tasks == session.done_tasks
    legacy = _deserialize({"cache_key": "T1:U1", "wizard_step": 1})
    assert legacy.done_tasks == [] and legacy.wizard_answers.get("closure_ticket") is None
    message = handlers.build_guided_channel_message("U1", [], session.wizard_answers)
    assert "*Cierres*" not in str(message)
