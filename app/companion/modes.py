"""Resolve the active shared activity without overwriting standalone preferences."""


def activity(settings):
    if getattr(settings, "companion_watch_enabled", False):
        return getattr(settings, "companion_watch_activity", "video")
    return ""


def game_budget(settings):
    current = activity(settings)
    return current == "game" if current else bool(getattr(settings, "resource_game_mode", False))


def video_voice(settings):
    return activity(settings) == "video" and getattr(settings, "companion_watch_video_voice", True)


def autoplay(settings):
    return video_voice(settings) and getattr(settings, "companion_watch_autoplay", True)


def cloud_only(settings):
    return bool(getattr(settings, "voice_cloud_only", False))


def voice_route(settings):
    if cloud_only(settings) or activity(settings) == "game":
        return "cloud"
    if game_budget(settings):
        return getattr(settings, "game_voice_input", "pause")
    return "auto"


def policy(settings):
    return {
        "activity": activity(settings),
        "videoVoice": video_voice(settings),
        "autoplay": autoplay(settings),
        "gameBudget": game_budget(settings),
        "voiceRoute": voice_route(settings),
        "cloudOnly": cloud_only(settings),
        "ttsIdleMinutes": getattr(settings, "tts_idle_minutes", 5),
        "voiceEnabled": bool(getattr(settings, "client_channel_enabled", False)
                             and getattr(settings, "companion_voice_enabled", False)),
        "ttsAllowed": not game_budget(settings) and bool(getattr(settings, "remote_tts_enabled", False)
                                                        or (not getattr(settings, "cloud_brain_mode", False)
                                                            and getattr(settings, "tts_enabled", False))),
    }
