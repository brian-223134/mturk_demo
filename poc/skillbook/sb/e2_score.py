"""Scores <folder>/pairs_*.jsonl with a claim-vs-document checker (models.local.json "checker"), batched. Runs in .venv-e2 (torch, transformers).

Same input and readout as the checker's official package: 'predict: ' + doc + '</s>' + claim,
one decoder step from token 0, softmax over token ids 3 (unsupported) and 209 (supported). Documents longer than
500 words are split into ~500-word chunks on sentence boundaries and the max is taken, as the package does.
Writes scores_<task>_<split>.jsonl next to each pairs file; already scored files are skipped, and a stopped run
resumes from scores_*.part (one line per scored chunk).

  .venv-e2/bin/python sb/e2_score.py runs/e2
"""
import json
import sys
import time
from pathlib import Path

import torch
from transformers import AutoModelForSeq2SeqLM, AutoTokenizer

CKPT = json.loads(((Path(__file__).resolve().parent.parent / "models.local.json")).read_text())["checker"]["checkpoint"]
CHUNK_WORDS = 500
BATCH = 32
TOKEN_BUDGET = 8192        # max tokens per batch (batch x longest input)


def split_doc(doc):
    words = doc.split()
    if len(words) <= CHUNK_WORDS:
        return [doc]
    import nltk
    sents, out, cur, n = nltk.sent_tokenize(doc), [], [], 0
    for s in sents:
        k = len(s.split())
        if cur and n + k > CHUNK_WORDS:
            out.append(" ".join(cur)); cur, n = [], 0
        cur.append(s); n += k
    if cur:
        out.append(" ".join(cur))
    return out


def main(folder):
    folder = Path(folder)
    dev = "mps" if torch.backends.mps.is_available() else "cpu"
    tok = AutoTokenizer.from_pretrained(CKPT)
    model = AutoModelForSeq2SeqLM.from_pretrained(CKPT).to(dev).eval()
    for pf in sorted(folder.glob("pairs_*.jsonl")):
        of = folder / pf.name.replace("pairs_", "scores_")
        if of.exists():
            print("skip", of.name, flush=True)
            continue
        rows = [json.loads(l) for l in pf.open()]
        items = [(i, ch, r["claim"]) for i, r in enumerate(rows) for ch in split_doc(r["doc"])]
        order = sorted(range(len(items)), key=lambda k: len(items[k][1]) + len(items[k][2]))  # less padding
        part = of.with_suffix(".part")
        done = {}
        if part.exists():                                   # resume: item index -> P(supported)
            for l in part.open():
                try:
                    d = json.loads(l)
                except ValueError:                      # a line cut off when the run was stopped
                    continue
                done[d["k"]] = d["p"]
        todo = [k for k in order if k not in done]
        t0 = time.time()
        with part.open("a") as pw:
            b = 0
            while b < len(todo):
                # token-budget batches: long inputs get small batches, so memory stays flat
                last = todo[min(b + BATCH, len(todo)) - 1]          # longest in the candidate batch (ascending order)
                n_tok = len(tok("predict: " + items[last][1] + items[last][2])["input_ids"])
                size = max(1, min(BATCH, TOKEN_BUDGET // max(n_tok, 1)))
                ks = todo[b:b + size]
                enc = tok(["predict: " + items[k][1] + tok.eos_token + items[k][2] for k in ks], max_length=2048,
                          truncation=True, padding=True, return_tensors="pt").to(dev)
                with torch.no_grad():
                    dec = torch.zeros((enc["input_ids"].size(0), 1), dtype=torch.long, device=dev)
                    logits = model(**enc, decoder_input_ids=dec).logits.squeeze(1)
                    p = torch.softmax(logits[:, [3, 209]].float(), dim=-1)[:, 1].cpu().tolist()
                del enc, dec, logits
                if dev == "mps":
                    torch.mps.empty_cache()
                for k, v in zip(ks, p):
                    done[k] = v
                    pw.write(json.dumps({"k": k, "p": v}) + "\n")
                pw.flush()
                b += len(ks)
                if len(done) % 1000 < len(ks) or b >= len(todo):
                    print(f"{pf.name}: {len(done)}/{len(items)} {time.time() - t0:.0f}s", flush=True)
        best = [0.0] * len(rows)
        for k, v in done.items():
            best[items[k][0]] = max(best[items[k][0]], v)
        with of.open("w") as f:
            for r, v in zip(rows, best):
                f.write(json.dumps({"uid": r["uid"], "p": v}) + "\n")
        print(f"done {of.name} {len(rows)} pairs {time.time() - t0:.0f}s", flush=True)


if __name__ == "__main__":
    main(sys.argv[1])
