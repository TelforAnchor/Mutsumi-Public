package app.mutsumi.community;

import java.util.HashSet;
import java.util.Set;
import org.json.JSONArray;
import org.json.JSONObject;

final class MobileToolSession {
    private static final String VERSION = "2025-11-25";
    private final MobileAgent agent;
    private final JSONArray catalog;
    private final Set<String> refs = new HashSet<>();
    private boolean ready;
    private int id;

    MobileToolSession(MobileAgent agent, JSONArray catalog) {
        this.agent = agent;
        this.catalog = catalog;
        for (int i = 0; i < agent.recalled.length(); i++) {
            JSONObject hit = agent.recalled.optJSONObject(i);
            if (hit != null && !hit.optString("kind").equals("meal")) refs.add(hit.optString("kind") + ":" + hit.optLong("id"));
        }
    }

    private JSONObject exchange(JSONObject msg) throws Exception {
        String method = msg.getString("method");
        JSONObject data = msg.optJSONObject("params");
        JSONObject result;
        if (method.equals("initialize")) {
            result = Peer.obj("protocolVersion", VERSION, "capabilities", Peer.obj("tools", new JSONObject()),
                "serverInfo", Peer.obj("name", "mutsumi-mobile", "version", "1"));
        } else if (method.equals("notifications/initialized")) {
            ready = true;
            return null;
        } else if (ready && method.equals("tools/list")) {
            JSONArray tools = new JSONArray();
            for (int n = 0; n < catalog.length(); n++) {
                JSONObject spec = catalog.getJSONObject(n).getJSONObject("function");
                tools.put(Peer.obj("name", spec.getString("name"), "description", spec.getString("description"),
                    "inputSchema", spec.getJSONObject("parameters")));
            }
            result = Peer.obj("tools", tools);
        } else if (ready && method.equals("tools/call")) {
            JSONObject outcome = execute(data.getString("name"), data.getJSONObject("arguments"));
            result = Peer.obj("content", new JSONArray().put(Peer.obj("type", "text", "text", outcome.toString())),
                "isError", !outcome.getBoolean("ok"));
        } else {
            return Peer.obj("jsonrpc", "2.0", "id", msg.getInt("id"), "error",
                Peer.obj("code", -32601, "message", "工具请求不可用"));
        }
        return Peer.obj("jsonrpc", "2.0", "id", msg.getInt("id"), "result", result);
    }

    private JSONObject request(String method, JSONObject params) throws Exception {
        JSONObject reply = exchange(Peer.obj("jsonrpc", "2.0", "id", ++id, "method", method, "params", params));
        return reply.getJSONObject("result");
    }

    JSONArray discover() throws Exception {
        request("initialize", Peer.obj("protocolVersion", VERSION, "capabilities", new JSONObject(),
            "clientInfo", Peer.obj("name", "mutsumi-mobile-host", "version", "1")));
        exchange(Peer.obj("jsonrpc", "2.0", "method", "notifications/initialized"));
        JSONArray tools = request("tools/list", new JSONObject()).getJSONArray("tools");
        JSONArray specs = new JSONArray();
        for (int n = 0; n < tools.length(); n++) {
            JSONObject spec = tools.getJSONObject(n);
            specs.put(Peer.obj("type", "function", "function", Peer.obj("name", spec.getString("name"),
                "description", spec.getString("description"), "parameters", spec.getJSONObject("inputSchema"))));
        }
        return specs;
    }

    JSONObject call(String name, JSONObject args) throws Exception {
        JSONObject result = request("tools/call", Peer.obj("name", name, "arguments", args));
        return new JSONObject(result.getJSONArray("content").getJSONObject(0).getString("text"));
    }

    private JSONObject execute(String name, JSONObject args) throws Exception {
        Object result;
        switch (name) {
            case "recall":
                String query = args.getString("query").trim();
                if (query.isEmpty() || query.length() > 500) return error("invalid_request", "查询为空或过长");
                JSONArray hits = agent.recollection.enabled()
                    ? agent.recollection.find(query, agent.memoryInput, true) : agent.recall(query);
                JSONArray citations = new JSONArray();
                for (int n = 0; n < hits.length(); n++) {
                    JSONObject hit = hits.getJSONObject(n);
                    String kind = hit.getString("kind");
                    long key = hit.getLong("id");
                    if (kind.equals("meal")) continue;
                    refs.add(kind + ":" + key);
                    citations.put(Peer.obj("kind", kind, "id", key));
                }
                result = Peer.obj("content", hits, "refs", citations, "source", "historical_evidence",
                    "status", hits.length() > 0 ? "found" : "insufficient_evidence");
                break;
            case "read_memory":
                String kind = args.getString("kind");
                long key = args.getLong("id");
                int offset = args.optInt("offset");
                if (offset < 0 || !refs.contains(kind + ":" + key)) return error("invalid_request", "请先查找这条记忆");
                boolean original = args.optBoolean("original") || offset > 0;
                boolean allowOriginal = !agent.recollection.enabled() || original && agent.recollection.wantsOriginal(agent.memoryInput);
                JSONObject entry = agent.memory.read(kind, key, offset, allowOriginal);
                if (kind.equals("episode")) {
                    String note = agent.recollection.feeling(key, agent.memoryInput, true);
                    if (!note.isEmpty()) entry.put("subjective_impression", note);
                }
                if (kind.equals("episode") && original && !allowOriginal) entry.put("original_status", "explicit_request_required");
                result = entry;
                break;
            case "current_life":
                result = agent.memory.life();
                if (!args.optString("day").isEmpty() &&
                    !((JSONObject) result).getString("as_of").startsWith(args.getString("day") + "T"))
                    return error("unavailable", "此设备只能确认今日已经同步的生活记录");
                break;
            default:
                return error("unavailable", "此设备没有开放该工具");
        }
        return Peer.obj("ok", true, "data", result);
    }

    static JSONObject error(String code, String detail) throws Exception {
        return Peer.obj("ok", false, "code", code, "error", detail);
    }
}
