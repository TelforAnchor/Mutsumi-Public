package app.mutsumi.community;

import android.app.AlertDialog;
import android.content.Intent;
import android.provider.AlarmClock;
import java.time.*;
import java.time.temporal.TemporalAdjusters;
import java.util.ArrayList;
import org.json.*;

/** Only a deliberate foreground tap hands off to the system clock. */
final class DayClock {
    private final CompanionActivity app;
    private boolean loading;
    private String latest = "", prompted = "";
    DayClock(CompanionActivity a) { app = a; }

    void received(String id) {
        if (id.equals(latest)) return;
        latest = id;
        show(false);
    }

    private JSONObject request(JSONObject body) throws Exception {
        Peer.ConsoleResponse r = app.peer.proxyConsole(body == null ? "GET" : "POST",
            body == null ? "/api/desk?phone=true" : "/api/desk/device", "application/json",
            body == null ? null : body.toString().getBytes("UTF-8"));
        if (r.status != 200) throw new IllegalStateException();
        return new JSONObject(new String(r.body, "UTF-8"));
    }

    void show(boolean manual) {
        if (!app.peer.pref.contains("token")) { if (manual) app.notice("请先配对"); return; }
        if (loading || !app.foregroundVisible) return;
        loading = true;
        app.executor.execute(() -> {
            try {
                JSONArray arr = request(null).getJSONArray("items");
                app.runOnUiThread(() -> { loading = false; if (app.foregroundVisible && !app.isFinishing()) choose(arr, manual); });
            } catch (Exception e) {
                app.runOnUiThread(() -> { loading = false; if (manual) app.notice("未取得闹钟清单，请检查连接与版本"); });
            }
        });
    }

    private static String label(JSONObject t) {
        String kind = t.optString("kind");
        String repeat = t.optString("repeat");
        String suffix = "daily".equals(repeat) ? "每天" : "weekdays".equals(repeat) ? "周一至周五" :
                        "weekly".equals(repeat) ? "每周" : "单次";
        String at = t.optString("at");
        return t.optString("title") + " · " + ("timer".equals(kind) ? "倒计时至" : suffix) +
               (at.isEmpty() ? "" : " " + local(t).toLocalDateTime().toString().replace('T',' '));
    }

    private static ZonedDateTime local(JSONObject t) {
        return OffsetDateTime.parse(t.optString("at")).atZoneSameInstant(ZoneId.systemDefault());
    }

    private void choose(JSONArray rows, boolean manual) {
        ArrayList<String> labels = new ArrayList<>();
        ArrayList<JSONObject> actions = new ArrayList<>();
        for (int i=0;i<rows.length();i++) {
            JSONObject t = rows.optJSONObject(i);
            String state = t.optString("device");
            if (t.optBoolean("check_clock")) {
                if (manual) { labels.add("请核对旧闹钟 · " + t.optString("title")); actions.add(t); }
                continue;
            }
            boolean sent = "requested".equals(state);
            if ("confirmed".equals(state) || (!manual && !"pending".equals(state))) continue;
            labels.add((sent ? "核实是否保存 · " : "待设置 · ") + label(t));
            actions.add(t);
        }
        if (!manual) {
            if (!actions.isEmpty()) {
                String id = actions.get(0).optString("id") + ":" + actions.get(0).optInt("revision");
                if (!id.equals(prompted)) { prompted=id; app.notice("有待设置的响铃，请点「手机闹钟」确认"); }
            }
            return;
        }
        labels.add("打开事务 · 新建或修改");
        new AlertDialog.Builder(app).setTitle("手机闹钟")
            .setItems(labels.toArray(new String[0]), (d,i) -> {
                if (i == actions.size()) { app.openConsole("desk"); return; }
                JSONObject row = actions.get(i);
                if (row.optBoolean("check_clock")) {
                    try { app.startActivity(new Intent(AlarmClock.ACTION_SHOW_ALARMS)); }
                    catch (Exception e) { app.notice("请手动打开系统时钟核对，再在事务页标记已处理"); }
                } else if ("requested".equals(row.optString("device"))) {
                    new AlertDialog.Builder(app).setMessage(label(row)+"\n系统时钟中已经保存了吗？")
                        .setPositiveButton("已核实保存",(a,b)->update(row,"confirmed"))
                        .setNegativeButton("没有设置",(a,b)->update(row,"failed"))
                        .setNeutralButton("稍后",null).show();
                } else {
                    try { build(row); update(row,"requested"); }
                    catch (Exception e) { app.notice("请在临近响铃时再设置。系统时钟只能设置下一次对应时间，或手动指定日期。"); }
                }
            }).setNegativeButton("返回",null).show();
    }

    private Intent build(JSONObject t) {
        ZonedDateTime now = ZonedDateTime.now(), at = local(t);
        long secs = Duration.between(now,at).getSeconds();
        if (secs <= 0) throw new IllegalArgumentException();
        boolean timer = "timer".equals(t.optString("kind"));
        Intent i = new Intent(timer ? AlarmClock.ACTION_SET_TIMER : AlarmClock.ACTION_SET_ALARM);
        i.putExtra(AlarmClock.EXTRA_MESSAGE,t.optString("title")).putExtra(AlarmClock.EXTRA_SKIP_UI,false);
        if (timer) return i.putExtra(AlarmClock.EXTRA_LENGTH,(int)secs);
        String repeat = t.optString("repeat");
        ZonedDateTime next = now.withHour(at.getHour()).withMinute(at.getMinute()).withSecond(0).withNano(0);
        if (!next.isAfter(now)) next = next.plusDays(1);
        ArrayList<Integer> days = new ArrayList<>();
        if ("weekly".equals(repeat)) {
            next = next.with(TemporalAdjusters.nextOrSame(at.getDayOfWeek()));
            days.add(at.getDayOfWeek().getValue()%7+1);
        } else if ("daily".equals(repeat) || "weekdays".equals(repeat)) {
            boolean work = "weekdays".equals(repeat);
            for (int n=work?2:1;n<=(work?6:7);n++) days.add(n);
            if (work) while (next.getDayOfWeek().getValue()>5) next=next.plusDays(1);
        }
        if (!at.toInstant().equals(next.toInstant())) throw new IllegalArgumentException();
        if (!days.isEmpty()) i.putIntegerArrayListExtra(AlarmClock.EXTRA_DAYS,days);
        return i.putExtra(AlarmClock.EXTRA_HOUR,at.getHour()).putExtra(AlarmClock.EXTRA_MINUTES,at.getMinute());
    }

    private void update(JSONObject row,String state) {
        app.executor.execute(() -> {
            try {
                JSONObject t = request(new JSONObject().put("id",row.getString("id"))
                    .put("revision",row.getInt("revision")).put("state",state));
                app.runOnUiThread(() -> {
                    if (!"requested".equals(state)) { app.notice("已更新事务状态"); return; }
                    try {
                        if (!app.foregroundVisible || app.isFinishing()) throw new IllegalStateException();
                        app.startActivity(build(t));
                    } catch (Exception e) {
                        update(t,"failed");
                        app.notice("未打开系统时钟，请手动设置");
                    }
                });
            } catch (Exception e) { app.notice("状态未确认，请刷新事务，核对后再试"); }
        });
    }
}
