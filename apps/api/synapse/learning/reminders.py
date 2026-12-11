"""Review reminders: one email when reviews are due, at the learner's reminder hour, at most one a
local day; and the settings and the one-click unsubscribe that go with it.

The hourly sweep reads only the `due_reminders` id view under `system_tx`. For each learner it
decides, in one `user_tx`, whether a reminder is due (local hour, gap, reviews due) and queues a
`reminder_sends` row keyed on the local date. The email goes out after that transaction has
committed, and the row is then settled `sent` or `failed`. A queued or settled row is never sent
again: a retried or repeated sweep finds the row and does nothing, so a reminder is at most once.
A send that dies between the commit and the settle leaves its row `queued` and sends nothing; the
learner gets no reminder that day rather than a second one.
"""

from dataclasses import dataclass
from datetime import datetime
from uuid import UUID

import structlog
from opentelemetry import trace

from synapse.errors import NotFoundError
from synapse.identity import service as identity
from synapse.learning import reminder_mail, reviews
from synapse.learning import reminder_rows as rows
from synapse.learning.core import reminders as rules
from synapse.learning.errors import ReminderLinkError, ReminderSettingsError
from synapse.platform.db import Database, SchedDatabase, UnitOfWork
from synapse.platform.email import Mailer
from synapse.platform.ids import new_id
from synapse.platform.telemetry import report_exception

log = structlog.get_logger("synapse.learning")
tracer = trace.get_tracer("synapse.learning")

SWEEP_BATCH = 500


@dataclass(frozen=True, slots=True)
class Prefs:
    enabled: bool
    hour: int
    timezone: str


@dataclass(frozen=True, slots=True)
class _Queued:
    user_id: UUID
    send_id: UUID
    email: str
    due: int


def _of(found: rows.Prefs) -> Prefs:
    return Prefs(enabled=found.enabled, hour=found.hour, timezone=found.zone)


async def prefs(uow: UnitOfWork) -> Prefs:
    """The learner's reminder settings."""
    found = await rows.prefs(uow.session, uow.scope.user_id)
    if found is None:
        raise NotFoundError
    return _of(found)


async def save_prefs(
    uow: UnitOfWork,
    *,
    now: datetime,
    enabled: bool | None = None,
    hour: int | None = None,
    timezone: str | None = None,
) -> Prefs:
    """Save the fields given and keep the rest. The hour is checked by the caller (0 to 23); the
    zone must be one the runtime knows, or `reminder_settings_invalid`."""
    with tracer.start_as_current_span("learning.reminder_settings"):
        await identity.require_active(uow)
        if timezone is not None and not rules.valid_zone(timezone):
            raise ReminderSettingsError
        found = await rows.save_prefs(
            uow.session,
            uow.scope.user_id,
            enabled=enabled,
            hour=hour,
            zone=timezone,
            now=now,
        )
        if found is None:
            raise NotFoundError
        log.info("reminder_settings_saved", enabled=found.enabled)
        return _of(found)


async def unsubscribe(database: Database, *, secret: bytes, token: str, now: datetime) -> None:
    """Turn reminders off for the learner the signed token names. No sign-in: the token is the
    proof. `reminder_link_invalid` when the token is not one this instance made."""
    with tracer.start_as_current_span("learning.reminder_unsubscribe"):
        user_id = rules.read_unsubscribe_token(secret, token)
        if user_id is None:
            raise ReminderLinkError
        async with database.user_tx(user_id) as uow:
            if not await rows.turn_off(uow.session, user_id, now=now):
                raise ReminderLinkError
        log.info("reminders_turned_off")


async def sweep(
    *,
    sched_db: SchedDatabase,
    database: Database,
    mailer: Mailer,
    web_base_url: str,
    secret: bytes,
    now: datetime,
    limit: int = SWEEP_BATCH,
) -> int:
    """Queue and send the reminders that are due now. Returns how many emails were accepted.
    One failing learner never stops the others."""
    with tracer.start_as_current_span("learning.reminder_sweep"):
        sent = 0
        after: UUID | None = None
        while True:
            async with sched_db.system_tx() as system:
                page = await rows.candidate_ids(system.session, limit, after)
            for user_id in page:
                try:
                    queued = await _queue(database, user_id, now)
                except Exception as error:
                    log.warning("reminder_queue_failed", error_type=type(error).__name__)
                    continue
                if queued is None:
                    continue
                if await _deliver(database, mailer, queued, web_base_url, secret, now):
                    sent += 1
            if len(page) < limit:
                break
            after = page[-1]
        if sent:
            log.info("reminders_sent", count=sent)
        return sent


async def _queue(database: Database, user_id: UUID, now: datetime) -> _Queued | None:
    """Decide and queue one learner's reminder in one transaction. None: nothing to send."""
    async with database.user_tx(user_id) as uow:
        session = uow.session
        recipient = await rows.recipient(session, user_id)
        if recipient is None or not _may_be_reminded(recipient):
            return None
        local = rules.local_time(now, recipient.zone)
        if not rules.is_reminder_time(local, recipient.reminder_hour):
            return None
        if not rules.may_send(now, await rows.last_queued_at(session, user_id)):
            return None
        summary = await reviews.summary(uow, now=now)
        if summary.due == 0:
            return None
        send_id = new_id()
        queued = await rows.insert_queued(
            session,
            send_id=send_id,
            user_id=user_id,
            local_date=local.day,
            due_count=summary.due,
            now=now,
        )
        if not queued:  # this local date already has its row
            return None
        return _Queued(user_id, send_id, recipient.email, summary.due)


def _may_be_reminded(recipient: rows.Recipient) -> bool:
    return (
        recipient.status == "active"
        and not recipient.is_demo
        and recipient.confirmed
        and recipient.reminders_on
    )


async def _deliver(
    database: Database,
    mailer: Mailer,
    queued: _Queued,
    web_base_url: str,
    secret: bytes,
    now: datetime,
) -> bool:
    """Send the queued email, then settle its row. True when the provider accepted it."""
    links = reminder_mail.Links(
        web_base_url=web_base_url,
        unsubscribe_token=rules.unsubscribe_token(secret, queued.user_id),
    )
    message = reminder_mail.reminder(queued.email, queued.due, links)
    status = "sent"
    try:
        await mailer.send(message)
    except Exception as error:  # the row settles as failed; it is not sent again
        status = "failed"
        log.error("reminder_send_failed", error_type=type(error).__name__)
        report_exception(error)
    async with database.user_tx(queued.user_id) as uow:
        await rows.settle(uow.session, queued.user_id, queued.send_id, status=status, now=now)
    return status == "sent"
