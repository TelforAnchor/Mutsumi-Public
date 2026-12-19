"""Inventory and locally transcribe Japanese references; original files stay intact."""
import hashlib
import json
import shutil
import wave
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1] / "data"
MATERIALS = ROOT / "voice_materials_v5"
CATEGORIES = {"平静、日常说话":"normal","轻微高兴":"happy","疑问、迟疑":"doubt","低落、担心或疲惫":"tired"}


def main():
    from faster_whisper import WhisperModel
    model = WhisperModel(str(ROOT/"Models/faster-whisper-large-v3"),
                         device="cpu",compute_type="int8",cpu_threads=4)
    results = []
    for source in sorted((MATERIALS/"incoming").rglob("*.wav")):
        with wave.open(str(source)) as audio:
            duration = audio.getnframes()/audio.getframerate()
            rate, channels = audio.getframerate(), audio.getnchannels()
        identity = hashlib.sha256(source.read_bytes()).hexdigest()
        category = CATEGORIES.get(source.parent.name,"normal")
        destination = MATERIALS/"references"/category/(identity[:16]+".wav")
        destination.parent.mkdir(parents=True,exist_ok=True)
        shutil.copy2(source,destination)
        transcript_file = destination.with_suffix(".json")
        if transcript_file.exists():
            recognition = json.loads(transcript_file.read_text(encoding="utf-8"))
        else:
            segments, info = model.transcribe(str(source),language="ja",task="transcribe",
                                             vad_filter=False,beam_size=5,condition_on_previous_text=False)
            segments = list(segments)
            recognition = dict(text="".join(s.text for s in segments).strip(),language="ja",
                               segments=[dict(start=s.start,end=s.end,text=s.text,avg_logprob=s.avg_logprob)
                                         for s in segments],transcription_source="faster-whisper-large-v3")
            transcript_file.write_text(json.dumps(recognition,ensure_ascii=False,indent=2),encoding="utf-8")
        entry = dict(id=identity[:16],sha256=identity,source=str(source),reference=str(destination),
                     category=category,chinese_description=source.stem,duration=round(duration,3),
                     sample_rate=rate,channels=channels,**recognition,
                     eligible=3 <= duration <= 10 and bool(recognition["text"]),
                     review="machine_transcript")
        results.append(entry)
        (MATERIALS/"manifest.json").write_text(
            json.dumps(dict(updated_at=datetime.now().isoformat(),items=results),ensure_ascii=False,indent=2),
            encoding="utf-8")
        print(json.dumps({k:entry[k] for k in ("category","chinese_description","duration","text","eligible")},
                         ensure_ascii=False),flush=True)


if __name__=="__main__":
    main()
