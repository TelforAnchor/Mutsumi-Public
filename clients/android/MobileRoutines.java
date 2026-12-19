package app.mutsumi.community;

import android.database.Cursor;
import java.nio.charset.StandardCharsets;
import java.time.*;
import java.util.UUID;
import java.util.function.BooleanSupplier;
import org.json.JSONObject;

final class MobileRoutines {
    static void run(Peer peer, MobileMemory memory, String opened, BooleanSupplier owns) throws Exception {
        if (!memory.params.optBoolean("proactive_enabled", true)) return;
        ZoneId zone = ZoneId.of(memory.params.optString("timezone", "Asia/Shanghai"));
        ZonedDateTime now = ZonedDateTime.now(zone);
        if (opened != null && memory.params.optBoolean("proactive_greet_daily")) {
            send(peer, memory, "greet", now.toLocalDate(), now, opened, greeting(now.getHour()), owns);
        }
        if (!memory.params.optBoolean("proactive_bedtime_daily", true)) return;
        LocalTime bedtime = LocalTime.parse(memory.params.optString("sleep_start", "00:30"));
        LocalTime wake = LocalTime.parse(memory.params.optString("sleep_end", "07:30"));
        if (LinkSessionService.asleep(now.toLocalTime(), bedtime, wake)) return;
        ZonedDateTime sleep = now.toLocalDate().atTime(bedtime).atZone(zone);
        if (!sleep.isAfter(now)) sleep = sleep.plusDays(1);
        ZonedDateTime lead = sleep.minusMinutes(15);
        if (now.isBefore(lead)) return;
        LocalDate evening = sleep.toLocalDate().minusDays(bedtime.isBefore(LocalTime.NOON) ? 1 : 0);
        ZonedDateTime start = evening.atTime(18, 0).atZone(zone);
        if (start.isAfter(lead)) start = lead;
        if (!contacted(peer, memory, start.toEpochSecond(), now.toEpochSecond())) {
            send(peer, memory, "bedtime", evening, now, memory.contactScene(peer), "晚安。", owns);
        }
    }

    static String greeting(int hour) {
        if (hour < 5) return "夜深了。";
        if (hour < 11) return "早。";
        if (hour < 14) return "中午好。";
        if (hour < 18) return "下午好。";
        return "晚上好。";
    }

    private static boolean contacted(Peer peer, MobileMemory memory, long start, long end) throws Exception {
        try (Cursor rows = memory.db.rawQuery("SELECT 1 FROM messages WHERE world_id=? AND role='user' " +
                "AND epoch BETWEEN CAST(? AS REAL) AND CAST(? AS REAL) LIMIT 1",
                new String[]{memory.world, Long.toString(start), Long.toString(end)})) {
            if (rows.moveToFirst()) return true;
        }
        try (Cursor rows = peer.db.rawQuery("SELECT body FROM journal WHERE local=1 AND state IN ('queued','done')", null)) {
            while (rows.moveToNext()) {
                JSONObject item = new JSONObject(rows.getString(0));
                long at = item.optLong("at");
                if ("user".equals(item.optString("role")) && at >= start && at <= end) return true;
            }
        }
        return false;
    }

    private static void send(Peer peer, MobileMemory memory, String kind, LocalDate day, ZonedDateTime now,
                             String scene, String text, BooleanSupplier owns) throws Exception {
        String key = "routine:" + memory.world + ":" + kind + ":" + day;
        try (Cursor rows = memory.db.rawQuery("SELECT 1 FROM meta WHERE key=?", new String[]{key})) {
            if (rows.moveToFirst()) return;
        }
        if (!owns.getAsBoolean()) return;
        String id = "reply-" + UUID.nameUUIDFromBytes(key.getBytes(StandardCharsets.UTF_8));
        JSONObject body = Peer.obj("role", "assistant", "text", text, "scene", scene, "at", now.toEpochSecond(),
            "source", "recurring_agreement", "routine", kind, "routine_day", day.toString());
        peer.db.execSQL("INSERT OR IGNORE INTO journal(id,body,state,local,role) VALUES(?,?,'done',1,'assistant')",
                new Object[]{id, body.toString()});
    }
}
