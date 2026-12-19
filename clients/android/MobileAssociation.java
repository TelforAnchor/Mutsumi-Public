package app.mutsumi.community;

import android.database.Cursor;
import java.io.IOException;
import java.util.*;
import java.util.regex.*;
import org.json.*;

final class MobileAssociation {
    final long id;
    final String day, title, summary;
    final double semantic;
    double score;

    private MobileAssociation(Cursor row, double semantic) {
        id = row.getLong(0);
        day = row.getString(1);
        title = row.getString(2);
        summary = row.getString(3);
        this.semantic = semantic;
    }

    String prompt() {
        return "往事（" + day + "）" + title + "：" + summary.substring(0, Math.min(180, summary.length()));
    }

    private static Set<String> terms(Pattern token, String text) {
        Set<String> found = new HashSet<>();
        Matcher match = token.matcher(text.toLowerCase(Locale.ROOT));
        while (match.find()) {
            String word = match.group();
            if (word.charAt(0) < 128) found.add(word);
            else for (int width = 2; width <= 3; width++) {
                for (int i = 0; i + width <= word.length(); i++) found.add(word.substring(i, i + width));
            }
        }
        return found;
    }

    static MobileAssociation find(MobileAgent agent, String query) throws Exception {
        MobileMemory memory = agent.memory;
        JSONObject policy = memory.runtime.optJSONObject("association_policy");
        if (policy == null) return null;
        query = java.text.Normalizer.normalize(query, java.text.Normalizer.Form.NFKC).replaceAll("\\s+", " ").trim();
        query = query.substring(0, Math.min(query.length(), 400));
        boolean explicit = Pattern.compile(policy.getString("past")).matcher(query).find();
        if (!explicit && Pattern.compile(policy.getString("meal_question")).matcher(query).find()) return null;
        Pattern generic = Pattern.compile(policy.getString("generic")), token = Pattern.compile(policy.getString("token"));
        Set<String> clues = terms(token, generic.matcher(query).replaceAll(" "));
        if (clues.size() < (explicit ? 6 : 12)) return null;
        double[] vector;
        try { vector = agent.embedding(query, true); }
        catch (IOException | JSONException unavailable) { return null; }
        if (vector == null) return null;
        double threshold = policy.getDouble(explicit ? "past_min" : "implicit_min");
        PriorityQueue<MobileAssociation> pool = new PriorityQueue<>(Comparator.comparingDouble((MobileAssociation h) -> h.semantic).thenComparingLong(h -> -h.id));
        try (Cursor rows = memory.db.rawQuery("SELECT id,day,title,summary,embedding FROM episodes WHERE world_id=? AND archived=0 AND embedding IS NOT NULL", new String[]{memory.world})) {
            while (rows.moveToNext()) {
                double semantic = MobileMemory.cosine(rows.getBlob(4), vector);
                if (semantic < threshold) continue;
                pool.add(new MobileAssociation(rows, semantic));
                if (pool.size() > policy.getInt("candidate_limit")) pool.remove();
            }
        }
        List<MobileAssociation> ranked = new ArrayList<>();
        for (MobileAssociation hit : pool) {
            Set<String> overlap = terms(token, generic.matcher(hit.title + " " + hit.summary).replaceAll(" "));
            overlap.retainAll(clues);
            if (!explicit && overlap.size() < 3) continue;
            hit.score = hit.semantic + 0.015 * Math.min(4, overlap.size());
            ranked.add(hit);
        }
        if (ranked.isEmpty()) return null;
        ranked.sort(Comparator.comparingDouble((MobileAssociation h) -> h.score).thenComparingLong(h -> h.id).reversed());
        MobileAssociation best = ranked.get(0);
        if (ranked.size() > 1 && best.score - ranked.get(1).score < policy.getDouble("min_gap")) return null;
        return recentlyMentioned(agent, best, policy.getInt("recent_turns")) ? null : best;
    }

    private static boolean mentioned(String title, String summary, String text) {
        if (!title.isEmpty() && text.contains(title)) return true;
        for (String phrase : summary.substring(0, Math.min(180, summary.length())).split("[，。！？、；,:;\\s]+")) {
            if (phrase.length() >= 6 && text.contains(phrase)) return true;
        }
        return false;
    }

    private static boolean recentlyMentioned(MobileAgent agent, MobileAssociation hit, int limit) throws Exception {
        return recentlyMentioned(agent, hit.id, hit.title, hit.summary, limit);
    }

    static boolean recentlyMentioned(MobileAgent agent, long id, String title, String summary, int limit) throws Exception {
        String count = String.valueOf(limit);
        try (Cursor rows = agent.memory.db.rawQuery("SELECT content,meta_json FROM messages WHERE world_id=? AND role='assistant' ORDER BY id DESC LIMIT ?", new String[]{agent.memory.world, count})) {
            while (rows.moveToNext()) {
                if (mentioned(title, summary, rows.getString(0))) return true;
                try {
                    if (!rows.isNull(1) && new JSONObject(rows.getString(1)).optLong("association_id") == id) return true;
                } catch (JSONException invalid) { /* Earlier records may have no metadata. */ }
            }
        }
        try (Cursor rows = agent.peer.db.rawQuery("SELECT body FROM journal WHERE state='done' AND local=1 ORDER BY rowid DESC LIMIT ?", new String[]{String.valueOf(2 * limit)})) {
            while (rows.moveToNext()) {
                JSONObject entry = new JSONObject(rows.getString(0));
                if ("assistant".equals(entry.optString("role")) &&
                    (entry.optLong("association_id") == id || mentioned(title, summary, entry.optString("text")))) return true;
            }
        }
        return false;
    }
}
