"""User-enabled recurring agreements, fulfilled once per local day."""
from datetime import datetime, time, timedelta

from app.companion.state import contact_scene, message_scene
from app.core.logging import get_logger
from app.qq.sender import Recipient

GREET = "greet"
BEDTIME = "bedtime"
EVENING_START = time(18)
LEAD = timedelta(minutes=15)
log = get_logger("proactive.routines")


def key(world, kind, day):
    return f"routine:{world}:{kind}:{day}"


def enabled(settings, kind):
    return settings.proactive_enabled and (
        settings.proactive_greet_daily if kind == GREET else settings.proactive_bedtime_daily
    )


def bedtime_window(now, sleep_start):
    bedtime = datetime.combine(now.date(), sleep_start, tzinfo=now.tzinfo)
    if bedtime <= now:
        bedtime += timedelta(days=1)
    evening = bedtime.date() - timedelta(days=int(sleep_start < time(12)))
    return bedtime - LEAD, bedtime, datetime.combine(evening, EVENING_START, tzinfo=now.tzinfo)


def words(kind, hour):
    if kind == BEDTIME:
        return "晚安。"
    if hour < 5:
        return "夜深了。"
    if hour < 11:
        return "早。"
    if hour < 14:
        return "中午好。"
    if hour < 18:
        return "下午好。"
    return "晚上好。"


def user_contacted(db, world, conversation, start, end):
    return db.scalar(
        "SELECT 1 FROM inbox WHERE world_id=? AND conversation_id=? AND state!='ignored' "
        "AND COALESCE(json_extract(metadata_json,'$.source_epoch'),CAST(strftime('%s',received_at,'utc') AS REAL)) "
        "BETWEEN ? AND ? LIMIT 1",
        (world, conversation, start.timestamp(), end.timestamp()),
    ) or db.scalar(
        "SELECT 1 FROM messages WHERE world_id=? AND conversation_id=? AND role='user' "
        "AND epoch>=? AND epoch<=? LIMIT 1",
        (world, conversation, start.timestamp(), end.timestamp()),
    )


async def fulfill(context, kind, *, channel=None):
    if context._stopping or not enabled(context.settings, kind):
        return False
    owner = context.access.owner()
    if not owner:
        return False
    channels = getattr(context, "channels", None)
    if channel == "app":
        if not channels or not context.settings.client_channel_enabled:
            return False
    elif channel == "qq":
        if not context.settings.qq_channel_enabled or not context.client.connected:
            return False
    elif not context._can_deliver():
        return False

    now = context.clock.now()
    day = now.date()
    db = context.memory.db
    skipped = False

    def contacted(since, until):
        return bool(user_contacted(db, owner.world_id, owner.key, since, until)
                    or channels and channels.has_queued_chat(since.timestamp(), until.timestamp()))

    if kind == BEDTIME:
        start, end, evening = bedtime_window(now, context.settings.sleep_start)
        if not start <= now < end or context.clock.in_sleep_window(now):
            return False
        day = evening.date()
        since = min(evening, start)
        skipped = contacted(since, now)
    stack = context.memory.for_world(owner.world_id)
    incoming_scene = channels.scene.get() if channels and kind == GREET else None
    view = stack.role_snapshot(now) if hasattr(stack, "role_snapshot") else None
    from app.proactive.contact import care_state, expression_stamp, snapshot
    if hasattr(stack, "role_snapshot"):
        caring, blocked = care_state(stack, owner.key, snapshot(stack, owner.key), now)
        if blocked or caring or view.availability == "sleeping" or context.clock.moment(now).is_sleeping:
            return False
    draft = expression_stamp(stack, owner.key)
    recorded_scene = contact_scene(view, owner.key) if view else message_scene(incoming_scene)
    if recorded_scene == "together":
        if not channels or not context.settings.client_channel_enabled:
            return False
        channel = "app"
    coordinator = getattr(context, "coordinator", None)
    from contextlib import nullcontext
    scope = (coordinator.events.open("睡前晚安" if kind == BEDTIME else "上线问候", str(day))
             if coordinator and not skipped else nullcontext())
    with scope as event:
        if event and event.interrupted:
            return False
        ticket = None
        if kind == BEDTIME and not skipped and coordinator:
            ticket = coordinator.plan("睡前晚安", stack, owner.key, view)
            if not ticket.valid():
                return False
        record = key(owner.world_id, kind, day)
        claimed = db.execute("INSERT OR IGNORE INTO meta(key,value) VALUES(?,?)",
                             (record, "skipped" if skipped else "pending"))
        if not claimed.rowcount or skipped:
            return False

        body = words(kind, now.hour)
        route = channels.delivery_target.set(channel) if channels and channel else None
        scene = channels.scene.set(recorded_scene) if channels else None

        def preflight():
            nonlocal skipped
            if ticket and not ticket.valid():
                return False
            if expression_stamp(stack, owner.key) != draft:
                return False
            if view is not None and contact_scene(stack.role_snapshot(context.clock.now()), owner.key) != recorded_scene:
                return False
            if kind == BEDTIME:
                current = context.clock.now()
                skipped = contacted(since, current)
                return not skipped and current < end and enabled(context.settings, kind)
            return context.clock.now().date() == day and enabled(context.settings, kind)

        try:
            from app.companion.coordination import dispatch
            async with dispatch(ticket) as ready:
                if ready:
                    sent = await context.sender.send_text(Recipient.from_conversation_id(owner.key), body, typing=False,
                                                          preflight=preflight)
                status = getattr(context.sender, "delivery_status", "")
                if not ready or (ticket and not sent and (status == "cancelled" or status == "failed" and ticket.reason)):
                    db.execute("DELETE FROM meta WHERE key=? AND value='pending'", (record,))
                    return False
        except Exception:
            log.exception("重复约定的投递未确认")
            sent = False
        finally:
            if scene is not None:
                channels.scene.reset(scene)
            if route is not None:
                channels.delivery_target.reset(route)
        with db.write():
            db.set_meta(record, "sent" if sent else "skipped" if skipped else "unconfirmed")
            if sent:
                from app.proactive.contact import ensure_schema

                stack.record_message(owner.key, "assistant", body, is_proactive=True,
                                     meta={"source": "recurring_agreement", "routine": kind, "routine_day": str(day),
                                           "scene": recorded_scene})
                ensure_schema(db)
                db.execute("UPDATE contact_chain SET last_sent=MAX(last_sent,?) WHERE world_id=? AND conversation_id=?",
                           (now.timestamp(), owner.world_id, owner.key))
        if sent and coordinator:
            coordinator.events.checkpoint("已投递")
        return sent


def snapshot(context):
    owner = context.access.owner()
    now = context.clock.now()
    start, end, evening = bedtime_window(now, context.settings.sleep_start)
    db = context.memory.db
    return {
        "bedtimeEnabled": context.settings.proactive_bedtime_daily,
        "greetEnabled": context.settings.proactive_greet_daily,
        "bedtimeWindow": [start.isoformat(), end.isoformat()],
        "greetStatus": db.get_meta(key(owner.world_id, GREET, now.date())) if owner else None,
        "bedtimeStatus": db.get_meta(key(owner.world_id, BEDTIME, evening.date())) if owner else None,
    }
