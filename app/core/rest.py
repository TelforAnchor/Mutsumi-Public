"""One bedtime decision per night, shared by the clock, schedule and delivery."""
import json
from datetime import datetime, timedelta


def window(clock, now):
    start, end = clock.live_sleep_start, clock.live_sleep_end
    if start == end:
        return None
    bed = datetime.combine((now + timedelta(minutes=45)).date(), start, tzinfo=clock.tz)
    if now < bed - timedelta(minutes=45):
        bed -= timedelta(days=1)
    wake = datetime.combine(bed.date(), end, tzinfo=clock.tz)
    if wake <= bed:
        wake += timedelta(days=1)
    return bed, wake


class Night:
    def __init__(self, clock, db):
        self.clock, self.db = clock, db

    def status(self, now):
        pair = window(self.clock, now)
        if not pair or now >= pair[1]:
            return {"stage": "清醒", "asleep": False}
        start, wake = pair
        records = json.loads(self.db.get_meta("life:bedtimes") or "{}")
        record = records.get(start.isoformat(), {})
        until = min(wake.timestamp(), record.get("until", start.timestamp()))
        asleep = now.timestamp() >= until
        for a, b in record.get("wakes", []):
            if a <= now.timestamp() < b:
                asleep, until = False, b
        left = until - now.timestamp()
        stage = ("熟睡" if asleep else "准备入睡" if left <= 180 else
                 "困倦" if now >= start - timedelta(minutes=15) else "清醒")
        return dict(stage=stage, asleep=asleep, until=until,
                    extended=not asleep and now >= start, activity=record.get("activity", ""),
                    place=record.get("place", ""))

    def signal(self, now, kind, *, place="", tired=False):
        """Only actual interaction or a new watch sample can extend a still awake night."""
        pair = window(self.clock, now)
        if not pair or not pair[0] - timedelta(minutes=45) <= now < pair[1]:
            return
        start, wake = pair
        with self.db.write():
            state = self.status(now)
            rows = json.loads(self.db.get_meta("life:bedtimes") or "{}")
            record = rows.setdefault(start.isoformat(), {})
            stamp = now.timestamp()
            if kind == "wake":
                if not state["asleep"]:
                    return
                record["wakes"] = [*record.get("wakes", []), [stamp, min(wake.timestamp(), stamp + 600)]][-12:]
            elif state["asleep"] or state["until"] != record.get("until", start.timestamp()):
                return
            elif kind == "rest":
                record.update(until=min(state["until"], stamp + 120), retiring=True, activity="准备休息")
            else:
                if record.get("retiring"):
                    return
                limit = getattr(self.clock.settings, "night_grace_minutes", 75)
                if not limit:
                    return
                if tired:
                    limit = min(limit, 35)
                if kind == "game":
                    limit = min(limit, 30)
                # A pause in conversation gradually ends the extension. Repeated inputs
                # cannot move the hard end past the original bedtime plus the limit.
                hold = {"video": 23, "game": 17, "talk": 16, "continue": 25}.get(kind, 12)
                until = min(wake.timestamp(), start.timestamp() + 60 * limit, stamp + hold * 60)
                if until <= state["until"] + 45:
                    return
                label = {"video": "一起看视频", "game": "陪着玩游戏", "talk": "睡前交谈"}.get(kind)
                record.update(until=until, activity=label or record.get("activity") or "睡前休息",
                              place=place or record.get("place", ""))
            self.db.set_meta("life:bedtimes", json.dumps({k: rows[k] for k in sorted(rows)[-7:]}, ensure_ascii=False))


def signal(clock, kind, **kwargs):
    if night := getattr(clock, "night", None):
        night.signal(clock.now(), kind, **kwargs)
