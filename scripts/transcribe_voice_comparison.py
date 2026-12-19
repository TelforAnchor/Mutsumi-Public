"""Unprompted transcription includes quiet tails to expose unintended syllables."""
import json
import sys
from pathlib import Path

from faster_whisper import WhisperModel

ROOT=Path(__file__).resolve().parents[1] / "data"
folder=ROOT/"GPT-SoVITS-v5/voice-comparison"
files=[ROOT/"GPT-SoVITS-v5/voice-tests/11-shy-preview.wav",*sorted(folder.glob("*.wav"))]
if "--final" in sys.argv:
    files=sorted(folder.glob("*refined*.wav"))
model=WhisperModel(str(ROOT/"Models/faster-whisper-large-v3"),
                   device="cpu",compute_type="int8",cpu_threads=4)
rows=[]
for path in files:
    segments,info=model.transcribe(str(path),language=None,task="transcribe",
                                  vad_filter=False,beam_size=5,condition_on_previous_text=False)
    segments=list(segments)
    row=dict(file=path.name,language=info.language,text="".join(x.text for x in segments),
             segments=[dict(start=x.start,end=x.end,text=x.text,logprob=x.avg_logprob) for x in segments])
    rows.append(row)
    report="final-transcripts.json" if "--final" in sys.argv else "transcripts.json"
    (folder/report).write_text(json.dumps(rows,ensure_ascii=False,indent=2),encoding="utf-8")
    print(json.dumps(row,ensure_ascii=False),flush=True)
