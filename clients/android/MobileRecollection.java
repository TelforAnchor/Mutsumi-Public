package app.mutsumi.community;

import android.database.Cursor;
import java.text.Normalizer;
import java.time.*;
import java.util.*;
import java.util.regex.*;
import org.json.*;

final class MobileRecollection {
    private final MobileAgent agent;
    private final JSONObject policy;
    private final LocalDate today;
    private final Map<String, Pattern> patterns = new HashMap<>();

    MobileRecollection(MobileAgent agent) {
        this.agent = agent;
        policy = agent.memory.runtime.optJSONObject("recollection_policy");
        today = LocalDate.now(ZoneId.of(agent.memory.params.optString("timezone", "Asia/Shanghai")));
    }

    boolean enabled() {
        return policy != null && !agent.memory.params.optString("companion_memory_mode", "legacy").equals("legacy");
    }

    String guidance() { return policy.optString("guidance"); }

    boolean wantsOriginal(String text) { return matches("check_original", text); }

    boolean asksAboutPast(String text) {
        return matches("date", text) || matches("past", text) || matches("follow", text) || matches("named_follow", text) || feelingFollowup(text);
    }

    private Pattern pattern(String key) {
        return patterns.computeIfAbsent(key, k -> Pattern.compile(policy.optString(k, "(?!)")));
    }

    private boolean matches(String key, String text) { return pattern(key).matcher(text).find(); }

    private LocalDate[] days(String query) {
        Matcher m = pattern("date").matcher(query);
        if (!m.find()) return null;
        LocalDate day, last;
        try {
            if (m.group("iso") != null) {
                day = LocalDate.parse(m.group());
            } else if (m.group("md") != null) {
                String value = m.group();
                int split = value.indexOf('年');
                int year = today.getYear();
                if (split >= 0) {
                    String prefix = value.substring(0,split);
                    if (prefix.equals("去")) year--;
                    else if (prefix.equals("前")) year-=2;
                    else if (!prefix.equals("今")) year = Integer.parseInt(prefix);
                }
                String[] parts = value.substring(split+1).split("[月日号]");
                day = LocalDate.of(year, Integer.parseInt(parts[0]), Integer.parseInt(parts[1]));
                if (split < 0 && day.isAfter(today)) day = day.minusYears(1);
            } else if (m.group("week") != null) {
                String value = m.group();
                day = today.minusDays(today.getDayOfWeek().getValue() - 1)
                    .minusWeeks(value.startsWith("上上") ? 2 : value.startsWith("上") ? 1 : 0);
                if (value.endsWith("末")) {
                    last = day.plusDays(6);
                    return new LocalDate[]{day.plusDays(5), last.isAfter(today) ? today : last};
                }
                int index = "一二三四五六日".indexOf(value.replace('天', '日').charAt(value.length() - 1));
                if (index < 0) index = "1234567".indexOf(value.charAt(value.length() - 1));
                if (index >= 0) day = day.plusDays(index);
                else {
                    last = day.plusDays(6);
                    return new LocalDate[]{day, last.isAfter(today) ? today : last};
                }
            } else if (m.group("month") != null) {
                last = m.group().startsWith("上") ? today.withDayOfMonth(1).minusDays(1) : today;
                return new LocalDate[]{last.withDayOfMonth(1), last};
            } else {
                int delta = m.group("ago") != null ? Integer.parseInt(m.group().replace("天前", ""))
                    : m.group().equals("大前天") ? 3 : m.group().equals("前天") ? 2 : 1;
                day = today.minusDays(delta);
            }
            return new LocalDate[]{day, day};
        } catch (DateTimeException | NumberFormatException invalid) {
            return null;
        }
    }

    private Set<String> clues(String text) {
        for (String key : Arrays.asList("date", "past", "generic")) text = pattern(key).matcher(text).replaceAll(" ");
        return MobileMemory.grams(text);
    }

    private String slot(String text) {
        JSONObject meals = policy.optJSONObject("meals");
        for (String name : Arrays.asList("早餐", "午餐", "晚餐")) {
            JSONArray aliases = meals.optJSONArray(name);
            for (int i = 0; aliases != null && i < aliases.length(); i++) if (text.contains(aliases.optString(i))) return name;
        }
        return "";
    }

    private static final class Episode {
        final long id;
        final String day, title, summary, archive;
        final String sensory;
        final double score, importance;

        Episode(long id, String day, String title, String summary, String archive, String sensory, double score, double importance) {
            this.id = id;
            this.day = day;
            this.title = title;
            this.summary = summary;
            this.archive = archive;
            this.sensory = sensory;
            this.score = score;
            this.importance = importance;
        }
    }

    private boolean related(Episode first, Episode second) {
        if (!first.day.equals(second.day)) return false;
        if (first.archive.isEmpty() || !first.archive.equals(second.archive)) return false;
        Set<String> title = clues(first.title);
        title.retainAll(clues(second.title));
        if (!title.isEmpty()) return true;
        Set<String> summary = clues(first.summary);
        summary.retainAll(clues(second.summary));
        return summary.size() >= 5;
    }

    private boolean feelingFollowup(String input) {
        if (policy == null || !policy.has("experience_feel") || input.length() > 42
                || !(matches("experience_feel", input) || matches("experience_now", input))) return false;
        String rest = pattern("experience_feel").matcher(input).replaceAll("");
        return pattern("experience_bridge").matcher(rest).replaceAll("").isEmpty();
    }

    String feeling(long id, String query, boolean detailed) {
        if (policy == null || !policy.has("experience_feel") || matches("experience_fact", query)) return "";
        boolean now = matches("experience_now", query);
        boolean wants = now || matches("experience_feel", query);
        try (Cursor row = agent.memory.db.rawQuery(
                "SELECT thoughts,compression_level,importance FROM episodes WHERE world_id=? AND id=? AND archived=0",
                new String[]{agent.memory.world, Long.toString(id)})) {
            if (!row.moveToFirst() || row.isNull(0) || (!wants && row.getDouble(2) < .70)) return "";
            boolean compressed = row.getInt(1) > 0;
            if (compressed && !now) return "";
            String note = pattern("money").matcher(row.getString(0).trim()).replaceAll("〔金额未展开〕");
            if (note.isEmpty()) return "";
            int limit = wants ? (detailed ? 500 : 220) : 70;
            return " · " + (compressed ? "合并时的回想" : "当时的我") + "（主观感受，未必说过）："
                + (note.length() > limit ? note.substring(0, limit - 1) + "…" : note);
        }
    }

    private JSONObject impression(Episode episode, String query, boolean detailed, boolean primary) throws Exception {
        String text = episode.summary;
        if (!detailed) text = pattern("money").matcher(text).replaceAll("〔金额未展开〕");
        text = text.substring(0, Math.min(detailed ? 450 : 240, text.length()));
        if (!detailed && matches("amount", query)) {
            for (String part : episode.summary.split("[。！？\n]")) {
                if (matches("money", part) && matches("salient", part)) {
                    text += " · 当时特别提到 " + part.substring(0, Math.min(140, part.length()));
                    break;
                }
            }
        }
        if (!matches("amount", query) && !episode.sensory.trim().isEmpty() && episode.importance >= .70
            && !text.contains(episode.sensory)) {
            String detail = pattern("money").matcher(episode.sensory).replaceAll("〔金额未展开〕");
            text += " · 留下的细节 " + detail.substring(0, Math.min(110, detail.length()));
        }
        if (primary) text += feeling(episode.id, query, detailed);
        String title = detailed ? episode.title : pattern("money").matcher(episode.title).replaceAll("〔金额未展开〕");
        return Peer.obj("kind", "episode", "id", episode.id, "date", episode.day, "text", title + " · " + text);
    }

    private JSONArray lastAnchors() throws Exception {
        long cutoff = Instant.now().getEpochSecond() - 1800;
        try (Cursor local = agent.peer.db.rawQuery("SELECT body FROM journal WHERE state='done' AND role='assistant' ORDER BY rowid DESC LIMIT 1", null);
             Cursor synced = agent.memory.db.rawQuery("SELECT epoch,meta_json FROM messages WHERE world_id=? AND role='assistant' ORDER BY id DESC LIMIT 1", new String[]{agent.memory.world})) {
            boolean hasSynced = synced.moveToFirst();
            if (local.moveToFirst()) {
                JSONObject item = new JSONObject(local.getString(0));
                long at = item.optLong("at");
                if (at >= cutoff && (!hasSynced || at >= synced.getDouble(0))) return item.optJSONArray("memory_anchor_ids");
            }
            if (hasSynced && synced.getDouble(0) >= cutoff) return new JSONObject(synced.getString(1)).optJSONArray("memory_anchor_ids");
        } catch (JSONException invalid) {
            return null;
        }
        return null;
    }

    JSONArray find(String query, String input, boolean detailed) throws Exception {
        JSONArray hits = new JSONArray();
        query = Normalizer.normalize(query, Normalizer.Form.NFKC).trim();
        input = Normalizer.normalize(input.trim().isEmpty() ? query : input, Normalizer.Form.NFKC).trim();
        LocalDate[] range = days(input);
        if (range == null) range = days(query);
        if (range == null && (matches("date", input) || matches("date", query))) return hits;
        Matcher named = pattern("named_follow").matcher(input);
        String subject = named.matches() ? named.group(1) : null;
        boolean follow = range == null && (subject != null || feelingFollowup(input) || matches("follow", input)
            && (input.length() <= 16 || matches("amount", input) || matches("check_original", input)));
        if (follow) {
            JSONArray ids = agent.anchorIds.length() == 0 ? lastAnchors() : agent.anchorIds;
            JSONArray matched = new JSONArray();
            for (int i = 0; ids != null && i < Math.min(3, ids.length()); i++) {
                try (Cursor row = agent.memory.db.rawQuery(
                    "SELECT id,day,title,summary,raw_archive_ref,sensory,importance FROM episodes WHERE world_id=? AND id=?",
                    new String[]{agent.memory.world, ids.optString(i)})) {
                    if (!row.moveToFirst()) continue;
                    if (subject != null && !row.getString(2).contains(subject) && !row.getString(3).contains(subject)) continue;
                    matched.put(row.getLong(0));
                    hits.put(impression(new Episode(row.getLong(0), row.getString(1), row.getString(2),
                        row.getString(3), row.getString(4), row.getString(5), 0, row.getDouble(6)), input, detailed, hits.length() == 0));
                }
            }
            if (hits.length() > 0) {
                agent.anchorIds = matched;
                return hits;
            }
        }
        boolean meal = matches("meal_question", input) || matches("meal_question", query)
            || (!slot(input).isEmpty() && matches("amount",input)) || (!slot(query).isEmpty() && matches("amount",query));
        boolean explicit = matches("past", input) || matches("past", query);
        Set<String> clues = clues(query);
        if (range == null && ((!detailed && clues.size() < (explicit ? 3 : 7)) || (meal && !explicit && clues.size() < 7))) return hits;
        if (range != null && range[0].isAfter(today)) return hits;
        String topic = pattern("date").matcher(query).replaceAll(" ").trim();
        double[] vector = null;
        if (!topic.isEmpty()) {
            try { vector = agent.embedding(topic, true); }
            catch (JSONException invalid) { /* Use the lexical index when a provider response is incomplete. */ }
        }
        String slot = slot(input);
        if (slot.isEmpty()) slot = slot(query);
        if (range != null && range[0].equals(range[1]) && meal) {
            for (String name : Arrays.asList("早餐", "午餐", "晚餐")) {
                if (!slot.isEmpty() && !slot.equals(name)) continue;
                try (Cursor row = agent.memory.db.rawQuery("SELECT id,note FROM life_events WHERE event_key=? AND kind='meal_detail'",
                    new String[]{"meal:" + agent.memory.world + ":" + range[0] + ":" + name})) {
                    if (!row.moveToFirst()) continue;
                    String text = row.getString(1);
                    if (range[0].isBefore(today.minusDays(3)) && !memorable(text)) continue;
                    hits.put(Peer.obj("kind", "meal", "id", row.getLong(0), "date", range[0].toString(), "text",
                        detailed ? text : pattern("money").matcher(text).replaceAll("〔金额未展开〕")));
                }
            }
        }
        String sql = "SELECT id,day,title,summary,raw_archive_ref,embedding,importance,time_of_day,tags_json,sensory FROM episodes"
            + " WHERE world_id=? AND archived=0 AND source NOT IN ('screen','screen_auto')";
        String[] params = range == null ? new String[]{agent.memory.world}
            : new String[]{agent.memory.world, range[0].toString(), range[1].toString()};
        if (range != null) sql += " AND day BETWEEN ? AND ?";
        List<Episode> ranked = new ArrayList<>();
        try (Cursor row = agent.memory.db.rawQuery(sql, params)) {
            while (row.moveToNext()) {
                String text = row.getString(2) + " " + row.getString(3) + " " + row.getString(8);
                Set<String> overlap = clues(text);
                overlap.retainAll(clues);
                double sem = MobileMemory.cosine(row.getBlob(5), vector);
                double importance = row.getDouble(6);
                String recordedSlot = slot(text);
                if (recordedSlot.isEmpty()) recordedSlot = slot(row.getString(7));
                double score = .72 * sem + .24 * overlap.size() / Math.max(1, clues.size()) + .025 * importance
                    + .012 * Math.min(6, overlap.size());
                if (range != null && meal) {
                    if (!slot.isEmpty() && !slot.equals(recordedSlot)
                        || !matches("meal_record", text) || matches("incomplete", text)) continue;
                    if (row.getString(1).compareTo(today.minusDays(3).toString()) < 0 && importance < .68 && !memorable(text)) continue;
                    if (!slot.isEmpty() && slot.equals(recordedSlot)) score += .12;
                } else if (overlap.size() < (detailed ? 1 : 3) && sem < (explicit || detailed || range != null ? .53 : .70)) continue;
                if (!detailed && !explicit && range == null && (overlap.size() < 3 || sem != 0 && sem < .66)) continue;
                ranked.add(new Episode(row.getLong(0), row.getString(1), row.getString(2), row.getString(3),
                    row.getString(4), row.getString(9), score, importance));
            }
        }
        ranked.sort(Comparator.comparingDouble((Episode item) -> item.score).thenComparingLong(item -> item.id).reversed());
        if (ranked.isEmpty()) return addFacts(hits, topic, vector, detailed && range == null);
        Episode first = ranked.get(0);
        Episode competitor = ranked.stream().skip(1).filter(item -> !related(first, item)).findFirst().orElse(null);
        boolean close = competitor != null && first.score - competitor.score < .023;
        if (!detailed && (close || range == null && !explicit && MobileAssociation.recentlyMentioned(agent, first.id, first.title, first.summary, 12)))
            return hits;
        JSONArray ids = new JSONArray();
        Set<String> seen = new HashSet<>();
        for (Episode item : ranked) {
            if (ids.length() >= 3) break;
            if (first.id != item.id && (!related(first, item) || first.score - item.score > .13)) continue;
            if (!seen.add(item.summary.trim())) continue;
            ids.put(item.id);
            hits.put(impression(item, input, detailed, hits.length() == 0));
        }
        if (!close) agent.anchorIds = ids;
        return addFacts(hits, topic, vector, detailed && range == null);
    }

    private JSONArray addFacts(JSONArray hits, String query, double[] vector, boolean include) throws Exception {
        if (include) {
            JSONArray facts = agent.memory.search(query, vector, true);
            for (int i = 0; i < facts.length(); i++) hits.put(facts.getJSONObject(i));
        }
        return hits;
    }

    private static boolean memorable(String text) {
        return Pattern.compile("疯狂星期四|纪念|庆祝|第一次|难忘|特意|聚餐").matcher(text).find();
    }
}
