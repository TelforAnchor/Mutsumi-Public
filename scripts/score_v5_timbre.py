"""Compare cross-language speaker embeddings as an aid to reference selection."""
import json
import sys
from pathlib import Path

import torch
import torch.nn.functional as F
import torchaudio

ROOT=Path(__file__).resolve().parents[1] / "data"
sys.path.insert(0,str(ROOT/"GPT-SoVITS-v5/GPT_SoVITS"))
from sv import SV  # noqa: E402

torch.set_num_threads(4)
model=SV("cpu",False)


def embedding(path):
    audio,sr=torchaudio.load(str(path))
    audio=audio.mean(dim=0,keepdim=True)
    audio=torchaudio.functional.resample(audio,sr,16000)
    return F.normalize(model.compute_embedding3(audio),dim=-1)


items=json.loads((ROOT/"voice_materials_v5/manifest.json").read_text(encoding="utf-8"))["items"]
reference=torch.cat([embedding(x["reference"]) for x in items if x["category"]=="normal" and x["eligible"]])
scores=[]
for path in sorted((ROOT/"GPT-SoVITS-v5/voice-comparison").glob("safe-*.wav")):
    value=(embedding(path)@reference.T).mean().item()
    scores.append(dict(file=path.name,mean_speaker_cosine=round(value,4)))
print(json.dumps(scores,ensure_ascii=False,indent=2))
(ROOT/"GPT-SoVITS-v5/voice-comparison/timbre-scores.json").write_text(json.dumps(scores,indent=2),encoding="utf-8")
