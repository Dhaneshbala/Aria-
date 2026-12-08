#!/usr/bin/env python3
"""Curate the raw 10 GB research pool into a small Qwen chat SFT set.

The pool is for coverage, not for dumping every row into a 4B LoRA.  This
script keeps the highest-value rows, caps long SVG/HTML outputs, and writes
MLX-LM chat JSONL plus sidecar metadata for the held-out evaluation.

Output:
  ~/.aria_data/training/datasets/aria-pool-v1/{train,valid,test}.jsonl
  ~/.aria_data/training/datasets/aria-pool-v1/{train,valid,test}.meta.jsonl
"""

from __future__ import annotations

import csv
import hashlib
import json
import os
import random
import re
from pathlib import Path

import ijson
import pyarrow.parquet as pq

HOME = Path.home()
POOL = HOME / ".aria_data" / "training" / "pool"
OUT = HOME / ".aria_data" / "training" / "datasets" / "aria-pool-v1"
OLD = HOME / ".aria_data" / "training" / "datasets" / "aria-image-v1"
BASE_MODEL = HOME / ".aria_data" / "training" / "models" / "Qwen3.5-4B-4bit"

SYSTEM = (
    "You are ARIA. Use FLUX only for unlabelled illustrations; use valid "
    "SVG/Mermaid for labelled or technical visuals. Return runnable code and "
    "concise study cards."
)

records: list[dict] = []
seen: set[str] = set()

MAX_OUTPUT = 8000
MAX_INPUT = 1600
# Keep whole examples only. MLX-LM silently truncates longer rows, which would
# teach unfinished SVG/code; the exact tokenizer check below is authoritative.
MAX_ASSISTANT = 2400
MAX_SEQ_TOKENS = int(os.environ.get("ARIA_MAX_SEQ_TOKENS", "384"))
_TOKENIZER = None


def clean(text: object, limit: int = MAX_OUTPUT) -> str:
    if not isinstance(text, str):
        return ""
    text = text.replace("\x00", "").strip()
    if len(text) > limit:
        text = text[:limit].rstrip() + "\n…[truncated]"
    return text


def _fits_context(messages: list[dict]) -> bool:
    global _TOKENIZER
    if _TOKENIZER is None:
        from transformers import AutoTokenizer

        _TOKENIZER = AutoTokenizer.from_pretrained(str(BASE_MODEL))
    ids = _TOKENIZER.apply_chat_template(
        messages,
        tokenize=True,
        add_generation_prompt=False,
        enable_thinking=False,
        return_dict=False,
    )
    return len(ids) <= MAX_SEQ_TOKENS


def add(user: str, assistant: str, source: str) -> None:
    user = clean(user, MAX_INPUT)
    assistant = clean(assistant)
    if len(user) < 8 or len(assistant) < 8:
        return
    if len(assistant) > MAX_ASSISTANT:
        return
    messages = [
        {"role": "system", "content": SYSTEM},
        {"role": "user", "content": user},
        {"role": "assistant", "content": assistant},
    ]
    if not _fits_context(messages):
        return
    key = hashlib.sha256(
        json.dumps(messages, ensure_ascii=False, sort_keys=True).encode()
    ).hexdigest()
    if key in seen:
        return
    seen.add(key)
    records.append({"source": source, "messages": messages})


def add_existing() -> None:
    for split in ("train", "valid"):
        path = OLD / f"{split}.jsonl"
        if not path.exists():
            continue
        for line in path.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            item = json.loads(line)
            msgs = item.get("messages") or []
            if len(msgs) >= 3:
                add(
                    msgs[1].get("content", ""),
                    msgs[2].get("content", ""),
                    f"aria-{split}",
                )


def _add_svgx_file(path: Path, limit: int, source: str) -> int:
    if not path.exists():
        print(f"skip {source}: missing {path}")
        return 0
    n = 0
    with path.open("rb") as fh:
        for row in ijson.items(fh, "item"):
            instr = clean(row.get("instruction", ""), 300)
            inp = clean(row.get("input", ""), 900)
            out = clean(row.get("output", ""))
            if "<svg" not in out.lower() or len(out) < 120:
                continue
            # Whitespace between tags costs tokens without changing the SVG.
            out = re.sub(r">\s+<", "><", out).strip()
            user = f"{instr}\n\nDescription: {inp}".strip()
            assistant = f"```svg\n{out}\n```"
            add(user, assistant, source)
            n += 1
            if n >= limit:
                break
    print(f"{source} {n}")
    return n


def add_svgx(limit: int = 500) -> None:
    _add_svgx_file(
        POOL / "xingxm__SVGX-SFT-1M" / "SVGX_SFT_GEN_51k_int.json",
        limit,
        "svgx-sft",
    )


def add_svgx_un(limit: int = 300) -> None:
    _add_svgx_file(
        POOL / "xingxm__SVGX-SFT-1M" / "SVGX_SFT_UN_25k_int.json",
        limit,
        "svgx-un",
    )


def add_code_search(limit: int = 350) -> None:
    files = sorted((POOL / "Nan-Do__code-search-net-python" / "data").glob("*.parquet"))
    n = 0
    for path in files:
        pf = pq.ParquetFile(path)
        for batch in pf.iter_batches(batch_size=64):
            for row in batch.to_pylist():
                summary = clean(row.get("summary") or row.get("docstring") or "", 400)
                code = clean(row.get("code") or "", 6000)
                if len(summary) < 20 or len(code) < 60:
                    continue
                if not re.search(r"\b(def|class)\b", code):
                    continue
                user = (
                    "Write a clean Python implementation from this description. "
                    "Include a concise docstring and handle the stated inputs.\n\n"
                    f"{summary}"
                )
                add(user, f"```python\n{code}\n```", "code-search-net")
                n += 1
                if n >= limit:
                    return
    print(f"code-search {n}")


def code_lang(code: str) -> str:
    low = code.lower()
    if "console.writeline" in low or "using system" in low or "namespace " in low:
        return "csharp"
    if "public class" in low or "public static void main" in low:
        return "java"
    if "function " in low or "=>" in code or "document." in low:
        return "javascript"
    if "select " in low and " from " in low:
        return "sql"
    if "<html" in low or "<div" in low:
        return "html"
    if re.search(r"\b(def|import|from)\b", code) or "print(" in low:
        return "python"
    return "text"


def add_code_instructions(limit: int = 250) -> None:
    path = (
        POOL
        / "TokenBender__code_instructions_122k_alpaca_style"
        / "code_instructions_120k.json"
    )
    if not path.exists():
        print("skip code instructions: missing", path)
        return
    n = 0
    with path.open("rb") as fh:
        for row in ijson.items(fh, "item"):
            instr = clean(row.get("instruction", ""), 900)
            inp = clean(row.get("input", ""), 900)
            out = clean(row.get("output", ""), 6000)
            if len(out) < 40:
                continue
            user = f"{instr}\n\n{inp}".strip()
            add(user, f"```{code_lang(out)}\n{out}\n```", "code-instructions")
            n += 1
            if n >= limit:
                break
    print(f"code-instructions {n}")


def add_webui(limit: int = 150) -> None:
    path = POOL / "Reubencf__webui-react-htmlcssjs-8740" / "train" / "metadata.jsonl"
    if not path.exists():
        print("skip webui: missing", path)
        return
    n = 0
    with path.open("r", encoding="utf-8", errors="replace") as fh:
        for line in fh:
            try:
                row = json.loads(line)
            except json.JSONDecodeError:
                continue
            desc = clean(row.get("description", ""), 700)
            html = clean(row.get("html", ""), 5000)
            css = clean(row.get("css", ""), 3000)
            if len(desc) < 30 or len(html) < 100:
                continue
            assistant = f"```html\n{html}\n```"
            if css:
                assistant += f"\n\n```css\n{css}\n```"
            user = (
                "Build a responsive UI that matches this description. Return "
                "semantic HTML and, when useful, scoped CSS. Keep the layout "
                "usable on mobile and desktop.\n\n"
                f"{desc}"
            )
            add(user, assistant, "webui-react")
            n += 1
            if n >= limit:
                break
    print(f"webui {n}")


def add_flux_prompts(limit: int = 200) -> None:
    path = (
        POOL
        / "k-mktr__improved-flux-prompts"
        / "20240927_flux_improved_prompts_final_cleaned.jsonl"
    )
    if path.exists():
        n = 0
        with path.open("r", encoding="utf-8", errors="replace") as fh:
            for line in fh:
                try:
                    row = json.loads(line)
                except json.JSONDecodeError:
                    continue
                prompt = clean(row.get("prompt", ""), 1800)
                if len(prompt) < 80:
                    continue
                concept = " ".join(prompt.split()[:14]).rstrip(".,;:")
                add(
                    "Write a detailed FLUX.2 image prompt for this concept. "
                    "Describe subject, composition, lighting and palette. "
                    "Do not rely on negative prompts.\n\n"
                    f"Concept: {concept}",
                    prompt,
                    "flux-prompts",
                )
                n += 1
                if n >= limit:
                    break
        print(f"flux-prompts {n}")

    path = POOL / "Aconexx__CivitAI-Flux-Prompts" / "Flux_Prompts_Dataset_v1.1.0.jsonl"
    if not path.exists():
        return
    n = 0
    with path.open("r", encoding="utf-8", errors="replace") as fh:
        for line in fh:
            try:
                row = json.loads(line)
            except json.JSONDecodeError:
                continue
            instr = clean(row.get("instruction", ""), 300)
            inp = clean(row.get("input", ""), 700)
            out = clean(row.get("output", ""), 1200)
            if len(out) < 30:
                continue
            add(f"{instr}\n\n{inp}".strip(), out, "civitai-prompts")
            n += 1
            if n >= 100:
                break
    print(f"civitai-prompts {n}")


def add_flashcards(limit: int = 250) -> None:
    path = POOL / "dpeelen9__academic-flashcards" / "flashcards_all.csv"
    n = 0
    if path.exists():
        with path.open(newline="", encoding="utf-8", errors="replace") as fh:
            for row in csv.DictReader(fh):
                q = clean(row.get("prompt", ""), 700)
                a = clean(row.get("completion", ""), 700)
                if a in {"", "['[]']", "[]"} or len(a) < 3:
                    continue
                add(
                    f"Make a concise study flashcard from this question:\n\n{q}",
                    f"**Q:** {q}\n\n**A:** {a}",
                    "academic-flashcards",
                )
                n += 1
                if n >= limit:
                    break
    print(f"academic-flashcards {n}")

    path = (
        POOL
        / "medalpaca__medical_meadow_medical_flashcards"
        / "medical_meadow_wikidoc_medical_flashcards.json"
    )
    if not path.exists():
        return
    n = 0
    with path.open("rb") as fh:
        for row in ijson.items(fh, "item"):
            q = clean(row.get("input", ""), 600)
            a = clean(row.get("output", ""), 600)
            if len(q) < 10 or len(a) < 3:
                continue
            add(
                f"Make a concise study flashcard from this question:\n\n{q}",
                f"**Q:** {q}\n\n**A:** {a}",
                "medical-flashcards",
            )
            n += 1
            if n >= 100:
                break
    print(f"medical-flashcards {n}")


def add_app_layouts() -> None:
    examples = [
        (
            "Make a clean flashcards study screen.",
            """```jsx
export default function Flashcards() {
  return (
    <main className="min-h-screen bg-slate-50 p-6 text-slate-900">
      <div className="mx-auto max-w-2xl space-y-4">
        <h1 className="text-2xl font-semibold">Flashcards</h1>
        <div className="rounded-2xl border bg-white p-8 shadow-sm">
          <p className="text-sm text-slate-500">Question 1 of 8</p>
          <p className="mt-4 text-xl font-medium">What is photosynthesis?</p>
        </div>
        <div className="flex gap-3">
          <button className="rounded-xl bg-slate-900 px-5 py-3 text-white">Show answer</button>
          <button className="rounded-xl border px-5 py-3">Next</button>
        </div>
      </div>
    </main>
  );
}
```""",
        ),
        (
            "Build an image-generation job card.",
            """```jsx
export function ImageJob({ job, onCancel, onRetry }) {
  return (
    <article className="rounded-2xl border bg-white p-4 shadow-sm">
      <div className="flex items-center justify-between gap-4">
        <div>
          <p className="font-medium">{job.prompt}</p>
          <p className="text-sm text-slate-500">Status: {job.status}</p>
        </div>
        {job.status === "running" && (
          <button onClick={() => onCancel(job.id)} className="rounded-lg border px-3 py-2">Cancel</button>
        )}
        {job.status === "error" && (
          <button onClick={() => onRetry(job.id)} className="rounded-lg bg-slate-900 px-3 py-2 text-white">Retry</button>
        )}
      </div>
    </article>
  );
}
```""",
        ),
        (
            "Make a diagram viewer for a labelled science diagram.",
            """```jsx
export function DiagramViewer({ svg, title }) {
  return (
    <section className="rounded-2xl border bg-white p-4">
      <h2 className="mb-3 text-lg font-semibold">{title}</h2>
      <div className="overflow-auto rounded-xl bg-slate-50 p-3" dangerouslySetInnerHTML={{ __html: svg }} />
      <p className="mt-3 text-sm text-slate-500">Labels are SVG text, so they stay editable and searchable.</p>
    </section>
  );
}
```""",
        ),
        (
            "Build a quiz result summary card.",
            """```jsx
export function Result({ correct, total, onRetry }) {
  const pct = Math.round((correct / total) * 100);
  return (
    <div className="mx-auto max-w-md rounded-2xl border bg-white p-6 text-center shadow-sm">
      <p className="text-sm text-slate-500">Quiz complete</p>
      <p className="mt-2 text-4xl font-bold">{pct}%</p>
      <p className="mt-1 text-slate-600">{correct} of {total} correct</p>
      <button onClick={onRetry} className="mt-5 rounded-xl bg-slate-900 px-5 py-3 text-white">Try again</button>
    </div>
  );
}
```""",
        ),
        (
            "Make a study dashboard with progress and next actions.",
            """```jsx
export function Dashboard({ streak, cardsDue, onStudy }) {
  return (
    <main className="min-h-screen bg-slate-50 p-6">
      <div className="mx-auto grid max-w-4xl gap-4 md:grid-cols-3">
        <div className="rounded-2xl bg-slate-900 p-5 text-white">
          <p className="text-sm opacity-70">Streak</p>
          <p className="text-3xl font-bold">{streak} days</p>
        </div>
        <div className="rounded-2xl border bg-white p-5">
          <p className="text-sm text-slate-500">Cards due</p>
          <p className="text-3xl font-bold">{cardsDue}</p>
        </div>
        <button onClick={onStudy} className="rounded-2xl bg-emerald-600 p-5 text-left text-white">
          Start today’s session
        </button>
      </div>
    </main>
  );
}
```""",
        ),
        (
            "Build a citation list with source links.",
            """```jsx
export function Citations({ items }) {
  return (
    <ol className="space-y-2 text-sm">
      {items.map((item, i) => (
        <li key={item.url} className="rounded-lg border bg-white p-3">
          <span className="mr-2 font-semibold">[{i + 1}]</span>
          <a className="underline" href={item.url} target="_blank" rel="noreferrer">{item.title}</a>
          <span className="ml-2 text-slate-500">{item.site}</span>
        </li>
      ))}
    </ol>
  );
}
```""",
        ),
        (
            "Make a drag-and-drop image upload panel.",
            """```jsx
export function Upload({ onFile }) {
  return (
    <label className="flex min-h-40 cursor-pointer flex-col items-center justify-center rounded-2xl border-2 border-dashed p-6 text-center">
      <span className="font-medium">Drop an image here</span>
      <span className="mt-1 text-sm text-slate-500">PNG, JPG or WebP · used for analysis, not regeneration</span>
      <input className="sr-only" type="file" accept="image/*" onChange={(e) => onFile(e.target.files?.[0])} />
    </label>
  );
}
```""",
        ),
        (
            "Make a local model picker with memory warnings.",
            """```jsx
export function ModelPicker({ value, onChange }) {
  return (
    <label className="block space-y-2">
      <span className="text-sm font-medium">Answer model</span>
      <select value={value} onChange={(e) => onChange(e.target.value)} className="w-full rounded-xl border p-3">
        <option value="qwen3.5-4b">Qwen3.5 4B · fast</option>
        <option value="qwen3.5-9b">Qwen3.5 9B · deeper</option>
      </select>
      <span className="block text-xs text-amber-700">Only one generation model stays resident under the 10 GB cap.</span>
    </label>
  );
}
```""",
        ),
        (
            "Build a chat composer with image attach and send buttons.",
            """```jsx
export function Composer({ value, onChange, onSend, onAttach }) {
  return (
    <form onSubmit={(e) => { e.preventDefault(); onSend(); }} className="flex items-end gap-2 rounded-2xl border bg-white p-2">
      <button type="button" onClick={onAttach} className="rounded-xl px-3 py-2" aria-label="Attach image">+</button>
      <textarea value={value} onChange={(e) => onChange(e.target.value)} rows={1} placeholder="Ask ARIA…" className="max-h-40 flex-1 resize-none bg-transparent p-2 outline-none" />
      <button className="rounded-xl bg-slate-900 px-4 py-2 text-white">Send</button>
    </form>
  );
}
```""",
        ),
        (
            "Make an image result gallery with download actions.",
            """```jsx
export function Gallery({ images, onDownload }) {
  return (
    <div className="grid grid-cols-2 gap-3">
      {images.map((image) => (
        <figure key={image.id} className="overflow-hidden rounded-xl border bg-white">
          <img src={image.url} alt={image.alt} className="aspect-square w-full object-cover" />
          <figcaption className="flex items-center justify-between gap-2 p-2 text-xs">
            <span className="truncate">{image.prompt}</span>
            <button onClick={() => onDownload(image)} className="shrink-0 underline">Save</button>
          </figcaption>
        </figure>
      ))}
    </div>
  );
}
```""",
        ),
        (
            "Build a settings panel for the memory cap.",
            """```jsx
export function MemorySetting({ gb, onChange }) {
  return (
    <section className="rounded-2xl border bg-white p-5">
      <h2 className="font-semibold">Memory limit</h2>
      <p className="mt-1 text-sm text-slate-500">ARIA unloads the other generation model before switching.</p>
      <input type="range" min="6" max="12" step="0.5" value={gb} onChange={(e) => onChange(Number(e.target.value))} className="mt-4 w-full" />
      <p className="mt-2 text-sm font-medium">{gb.toFixed(1)} GB</p>
    </section>
  );
}
```""",
        ),
        (
            "Make an empty state for a new study set.",
            """```jsx
export function EmptySet({ onCreate }) {
  return (
    <div className="mx-auto max-w-md rounded-2xl border border-dashed p-10 text-center">
      <h2 className="text-xl font-semibold">No study set yet</h2>
      <p className="mt-2 text-sm text-slate-500">Add notes or upload a PDF and ARIA will make text-only flashcards.</p>
      <button onClick={onCreate} className="mt-5 rounded-xl bg-slate-900 px-5 py-3 text-white">Create study set</button>
    </div>
  );
}
```""",
        ),
    ]
    for user, assistant in examples:
        add(user, assistant, "app-layout")


def add_short_svgs() -> None:
    """Small labelled SVGs that fit the 384-token QLoRA context."""

    def wrap(body: str, w: int = 220, h: int = 160) -> str:
        return (
            f'```svg\n<svg xmlns="http://www.w3.org/2000/svg" '
            f'viewBox="0 0 {w} {h}" role="img">{body}</svg>\n```'
        )

    items = [
        (
            "Make a labelled red circle.",
            wrap(
                '<circle cx="110" cy="80" r="48" fill="#ef4444"/><text x="110" y="146" text-anchor="middle" font-size="14">red circle</text>'
            ),
        ),
        (
            "Draw a labelled blue square.",
            wrap(
                '<rect x="62" y="32" width="96" height="96" fill="#3b82f6"/><text x="110" y="150" text-anchor="middle" font-size="14">blue square</text>'
            ),
        ),
        (
            "Draw a labelled triangle.",
            wrap(
                '<path d="M110 30 L180 130 H40 Z" fill="#22c55e"/><text x="110" y="150" text-anchor="middle" font-size="14">triangle</text>'
            ),
        ),
        (
            "Make labelled x and y axes.",
            wrap(
                '<path d="M30 130H195M30 130V20" fill="none" stroke="#0f172a" stroke-width="2"/><text x="200" y="134" font-size="13">x</text><text x="22" y="18" font-size="13">y</text><text x="24" y="145" font-size="12">0</text>'
            ),
        ),
        (
            "Draw a labelled arrow pointing right.",
            wrap(
                '<defs><marker id="m" markerWidth="8" markerHeight="8" refX="6" refY="3" orient="auto"><path d="M0,0L6,3L0,6" fill="#0f172a"/></marker></defs><path d="M30 80H180" stroke="#0f172a" stroke-width="3" marker-end="url(#m)"/><text x="105" y="110" text-anchor="middle" font-size="14">direction</text>'
            ),
        ),
        (
            "Make a labelled two-bar chart.",
            wrap(
                '<path d="M40 130H190M40 130V25" stroke="#334155"/><rect x="65" y="70" width="34" height="60" fill="#2563eb"/><rect x="125" y="45" width="34" height="85" fill="#0d9488"/><text x="82" y="150" text-anchor="middle" font-size="12">A</text><text x="142" y="150" text-anchor="middle" font-size="12">B</text>'
            ),
        ),
        (
            "Make a labelled two-step flowchart.",
            wrap(
                '<defs><marker id="m" markerWidth="8" markerHeight="8" refX="6" refY="3" orient="auto"><path d="M0,0L6,3L0,6" fill="#334155"/></marker></defs><rect x="20" y="45" width="75" height="40" rx="6" fill="#dbeafe" stroke="#2563eb"/><text x="57" y="70" text-anchor="middle" font-size="12">Start</text><rect x="125" y="45" width="75" height="40" rx="6" fill="#dcfce7" stroke="#16a34a"/><text x="162" y="70" text-anchor="middle" font-size="12">Finish</text><path d="M95 65H122" stroke="#334155" marker-end="url(#m)"/>'
            ),
        ),
        (
            "Make a labelled two-set Venn diagram.",
            wrap(
                '<circle cx="90" cy="75" r="42" fill="#3b82f6" fill-opacity=".35"/><circle cx="130" cy="75" r="42" fill="#f59e0b" fill-opacity=".35"/><text x="65" y="80" text-anchor="middle" font-size="12">A</text><text x="155" y="80" text-anchor="middle" font-size="12">B</text><text x="110" y="140" text-anchor="middle" font-size="13">shared</text>'
            ),
        ),
        (
            "Draw a labelled timeline with two events.",
            wrap(
                '<path d="M25 80H195" stroke="#334155" stroke-width="2"/><circle cx="70" cy="80" r="5" fill="#2563eb"/><circle cx="150" cy="80" r="5" fill="#d97706"/><text x="70" y="60" text-anchor="middle" font-size="12">1900</text><text x="70" y="105" text-anchor="middle" font-size="11">Event A</text><text x="150" y="60" text-anchor="middle" font-size="12">1950</text><text x="150" y="105" text-anchor="middle" font-size="11">Event B</text>'
            ),
        ),
        (
            "Draw a labelled atom model.",
            wrap(
                '<circle cx="110" cy="75" r="12" fill="#ef4444"/><ellipse cx="110" cy="75" rx="62" ry="24" fill="none" stroke="#2563eb"/><ellipse cx="110" cy="75" rx="62" ry="24" fill="none" stroke="#0d9488" transform="rotate(60 110 75)"/><text x="110" y="145" text-anchor="middle" font-size="13">atom</text>'
            ),
        ),
        (
            "Make a labelled water droplet.",
            wrap(
                '<path d="M110 25 C70 80 55 105 80 125 C100 142 120 142 140 125 C165 105 150 80 110 25Z" fill="#38bdf8"/><text x="110" y="150" text-anchor="middle" font-size="13">water</text>'
            ),
        ),
        (
            "Make a labelled sun.",
            wrap(
                '<circle cx="110" cy="75" r="28" fill="#facc15"/><g stroke="#f59e0b" stroke-width="3"><path d="M110 30V15M110 135V120M65 75H50M170 75H155M78 43L67 32M153 118L142 107M142 43L153 32M67 118L78 107"/></g><text x="110" y="152" text-anchor="middle" font-size="13">sun</text>'
            ),
        ),
        (
            "Draw a labelled cloud.",
            wrap(
                '<path d="M55 110 Q45 90 65 85 Q70 60 95 65 Q110 45 130 65 Q155 60 160 85 Q180 95 165 110Z" fill="#cbd5e1" stroke="#64748b"/><text x="110" y="145" text-anchor="middle" font-size="13">cloud</text>'
            ),
        ),
        (
            "Make a labelled tree icon.",
            wrap(
                '<rect x="103" y="95" width="14" height="40" fill="#92400e"/><circle cx="110" cy="65" r="42" fill="#16a34a"/><text x="110" y="152" text-anchor="middle" font-size="13">tree</text>'
            ),
        ),
        (
            "Draw a labelled battery symbol.",
            wrap(
                '<path d="M50 70V95M65 60V105M80 70V95" stroke="#0f172a" stroke-width="3"/><text x="65" y="130" text-anchor="middle" font-size="13">battery</text><text x="65" y="148" text-anchor="middle" font-size="11">long + / short −</text>'
            ),
        ),
        (
            "Draw a labelled force arrow on a box.",
            wrap(
                '<rect x="55" y="55" width="70" height="55" fill="#e2e8f0" stroke="#475569"/><defs><marker id="f" markerWidth="8" markerHeight="8" refX="6" refY="3" orient="auto"><path d="M0,0L6,3L0,6" fill="#dc2626"/></marker></defs><path d="M130 82H195" stroke="#dc2626" stroke-width="3" marker-end="url(#f)"/><text x="162" y="70" text-anchor="middle" font-size="12">force</text><text x="90" y="130" text-anchor="middle" font-size="12">mass</text>'
            ),
        ),
        (
            "Make a labelled three-layer stack.",
            wrap(
                '<rect x="45" y="30" width="130" height="30" fill="#dbeafe"/><rect x="45" y="65" width="130" height="30" fill="#dcfce7"/><rect x="45" y="100" width="130" height="30" fill="#fef3c7"/><text x="110" y="50" text-anchor="middle" font-size="12">UI</text><text x="110" y="85" text-anchor="middle" font-size="12">API</text><text x="110" y="120" text-anchor="middle" font-size="12">data</text>'
            ),
        ),
        (
            "Make a labelled two-circle cell outline.",
            wrap(
                '<ellipse cx="110" cy="75" rx="75" ry="48" fill="#ecfdf5" stroke="#15803d" stroke-width="4"/><circle cx="90" cy="75" r="16" fill="#bfdbfe" stroke="#2563eb"/><text x="90" y="80" text-anchor="middle" font-size="10">nucleus</text><text x="110" y="140" text-anchor="middle" font-size="12">cell</text>'
            ),
        ),
        (
            "Make a labelled bar chart with one bar.",
            wrap(
                '<path d="M40 125H180M40 125V25" stroke="#334155"/><rect x="85" y="55" width="45" height="70" fill="#2563eb"/><text x="108" y="45" text-anchor="middle" font-size="12">70</text><text x="108" y="145" text-anchor="middle" font-size="12">score</text>'
            ),
        ),
    ]
    for user, assistant in items:
        add(user, assistant, "short-svg")


def add_compact_visuals() -> None:
    """Short, complete diagrams that fit a 256-token training row."""

    def svg(body: str, w: int = 220, h: int = 160) -> str:
        return (
            f'```svg\n<svg xmlns="http://www.w3.org/2000/svg" '
            f'viewBox="0 0 {w} {h}" role="img">{body}</svg>\n```'
        )

    items = [
        (
            "Draw the water cycle as a simple loop.",
            """```mermaid
graph TD
  A[Sun] --> B[Evaporation]
  B --> C[Condensation]
  C --> D[Precipitation]
  D --> E[Collection]
  E --> B
```""",
        ),
        (
            "Draw photosynthesis as a flow of inputs and outputs.",
            """```mermaid
graph LR
  A[Sunlight] --> B[Chlorophyll]
  C[Water] --> B
  D[CO2] --> B
  B --> E[Glucose]
  B --> F[Oxygen]
```""",
        ),
        (
            "Draw a simple grassland food chain.",
            """```mermaid
graph LR
  A[Grass] --> B[Rabbit]
  B --> C[Fox]
  C --> D[Decomposers]
  D --> A
```""",
        ),
        (
            "Show the rock cycle as a loop.",
            """```mermaid
graph TD
  A[Magma] --> B[Igneous rock]
  B --> C[Weathering]
  C --> D[Sediment]
  D --> E[Sedimentary rock]
  E --> F[Heat and pressure]
  F --> G[Metamorphic rock]
  G --> A
```""",
        ),
        (
            "Draw the water treatment process in order.",
            """```mermaid
graph LR
  A[Screening] --> B[Coagulation]
  B --> C[Sedimentation]
  C --> D[Filtration]
  D --> E[Disinfection]
  E --> F[Storage]
```""",
        ),
        (
            "Draw the human digestive path.",
            """```mermaid
graph TD
  A[Mouth] --> B[Oesophagus]
  B --> C[Stomach]
  C --> D[Small intestine]
  D --> E[Large intestine]
  E --> F[Rectum]
```""",
        ),
        (
            "Draw a three-step revision loop.",
            """```mermaid
graph LR
  A[Read] --> B[Recall]
  B --> C[Check gaps]
  C --> A
```""",
        ),
        (
            "Make a labelled plant cell with three parts.",
            svg(
                '<ellipse cx="110" cy="80" rx="92" ry="62" fill="#ecfdf5" stroke="#15803d" stroke-width="4"/>'
                '<ellipse cx="82" cy="76" rx="18" ry="14" fill="#bfdbfe" stroke="#2563eb"/>'
                '<ellipse cx="138" cy="60" rx="14" ry="8" fill="#bbf7d0" stroke="#15803d"/>'
                '<text x="82" y="108" text-anchor="middle" font-size="10">nucleus</text>'
                '<text x="138" y="82" text-anchor="middle" font-size="10">chloroplast</text>'
                '<text x="110" y="152" text-anchor="middle" font-size="12">plant cell</text>'
            ),
        ),
        (
            "Draw a labelled simple circuit.",
            svg(
                '<rect x="45" y="35" width="130" height="80" fill="none" stroke="#334155" stroke-width="2"/>'
                '<path d="M85 75V55M95 68V62" stroke="#334155" stroke-width="4"/>'
                '<circle cx="145" cy="75" r="14" fill="#fef3c7" stroke="#d97706" stroke-width="2"/>'
                '<path d="M136 66L154 84M154 66L136 84" stroke="#d97706"/>'
                '<text x="90" y="132" text-anchor="middle" font-size="11">battery</text>'
                '<text x="145" y="132" text-anchor="middle" font-size="11">bulb</text>'
            ),
        ),
        (
            "Make a labelled bar chart for three scores.",
            svg(
                '<path d="M35 125H195M35 125V20" stroke="#334155"/>'
                '<rect x="60" y="80" width="26" height="45" fill="#2563eb"/>'
                '<rect x="105" y="55" width="26" height="70" fill="#0d9488"/>'
                '<rect x="150" y="95" width="26" height="30" fill="#f59e0b"/>'
                '<text x="73" y="145" text-anchor="middle" font-size="10">A</text>'
                '<text x="118" y="145" text-anchor="middle" font-size="10">B</text>'
                '<text x="163" y="145" text-anchor="middle" font-size="10">C</text>'
            ),
        ),
        (
            "Draw a labelled coordinate plane with one point.",
            svg(
                '<path d="M30 125H195M55 145V15" stroke="#334155"/>'
                '<path d="M55 125L150 30" stroke="#dc2626" stroke-width="2"/>'
                '<circle cx="110" cy="72" r="4" fill="#dc2626"/>'
                '<text x="118" y="68" font-size="10">(2, 2)</text>'
                '<text x="200" y="128" font-size="11">x</text>'
                '<text x="48" y="14" font-size="11">y</text>'
            ),
        ),
        (
            "Make a labelled two-set Venn diagram.",
            svg(
                '<circle cx="85" cy="75" r="45" fill="#3b82f6" fill-opacity=".35" stroke="#2563eb"/>'
                '<circle cx="135" cy="75" r="45" fill="#f59e0b" fill-opacity=".35" stroke="#d97706"/>'
                '<text x="65" y="80" text-anchor="middle" font-size="11">A</text>'
                '<text x="155" y="80" text-anchor="middle" font-size="11">B</text>'
                '<text x="110" y="140" text-anchor="middle" font-size="11">shared</text>'
            ),
        ),
        (
            "Draw a labelled timeline with two events.",
            svg(
                '<path d="M20 80H200" stroke="#334155" stroke-width="2"/>'
                '<circle cx="70" cy="80" r="5" fill="#2563eb"/>'
                '<circle cx="150" cy="80" r="5" fill="#d97706"/>'
                '<text x="70" y="60" text-anchor="middle" font-size="10">1900</text>'
                '<text x="70" y="105" text-anchor="middle" font-size="10">Event A</text>'
                '<text x="150" y="60" text-anchor="middle" font-size="10">1950</text>'
                '<text x="150" y="105" text-anchor="middle" font-size="10">Event B</text>'
            ),
        ),
        (
            "Make a labelled three-layer technology stack.",
            svg(
                '<rect x="45" y="25" width="130" height="30" fill="#dbeafe" stroke="#2563eb"/>'
                '<rect x="45" y="60" width="130" height="30" fill="#dcfce7" stroke="#16a34a"/>'
                '<rect x="45" y="95" width="130" height="30" fill="#fef3c7" stroke="#d97706"/>'
                '<text x="110" y="45" text-anchor="middle" font-size="11">UI</text>'
                '<text x="110" y="80" text-anchor="middle" font-size="11">API</text>'
                '<text x="110" y="115" text-anchor="middle" font-size="11">data</text>'
            ),
        ),
        (
            "Make a labelled two-step flowchart.",
            svg(
                '<defs><marker id="m" markerWidth="8" markerHeight="8" refX="6" refY="3" orient="auto"><path d="M0,0L6,3L0,6" fill="#334155"/></marker></defs>'
                '<rect x="20" y="45" width="75" height="40" rx="6" fill="#dbeafe" stroke="#2563eb"/>'
                '<text x="57" y="70" text-anchor="middle" font-size="11">Start</text>'
                '<rect x="125" y="45" width="75" height="40" rx="6" fill="#dcfce7" stroke="#16a34a"/>'
                '<text x="162" y="70" text-anchor="middle" font-size="11">Finish</text>'
                '<path d="M95 65H122" stroke="#334155" marker-end="url(#m)"/>'
            ),
        ),
        (
            "Draw a labelled atom model.",
            svg(
                '<circle cx="110" cy="75" r="10" fill="#ef4444"/>'
                '<ellipse cx="110" cy="75" rx="62" ry="24" fill="none" stroke="#2563eb"/>'
                '<ellipse cx="110" cy="75" rx="62" ry="24" fill="none" stroke="#0d9488" transform="rotate(60 110 75)"/>'
                '<text x="110" y="145" text-anchor="middle" font-size="11">atom</text>'
            ),
        ),
    ]
    for user, assistant in items:
        add(user, assistant, "compact-visual")


def add_manual_diagrams() -> None:
    examples = [
        (
            "Draw a labelled bar chart comparing three study sessions.",
            """```svg
<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 320 200" role="img" aria-label="Study minutes by session">
  <rect width="320" height="200" fill="#f8fafc"/>
  <text x="160" y="22" text-anchor="middle" font-size="14" font-weight="700">Study minutes</text>
  <line x1="42" y1="160" x2="292" y2="160" stroke="#334155"/>
  <line x1="42" y1="160" x2="42" y2="40" stroke="#334155"/>
  <rect x="70" y="92" width="42" height="68" fill="#2563eb"/>
  <text x="91" y="82" text-anchor="middle" font-size="12">68</text>
  <text x="91" y="178" text-anchor="middle" font-size="11">Mon</text>
  <rect x="145" y="64" width="42" height="96" fill="#0d9488"/>
  <text x="166" y="54" text-anchor="middle" font-size="12">96</text>
  <text x="166" y="178" text-anchor="middle" font-size="11">Tue</text>
  <rect x="220" y="116" width="42" height="44" fill="#f59e0b"/>
  <text x="241" y="106" text-anchor="middle" font-size="12">44</text>
  <text x="241" y="178" text-anchor="middle" font-size="11">Wed</text>
</svg>
```""",
        ),
        (
            "Create a labelled flowchart for a three-step revision loop.",
            """```svg
<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 360 180" role="img" aria-label="Revision loop">
  <defs><marker id="a" markerWidth="8" markerHeight="8" refX="6" refY="3" orient="auto"><path d="M0,0 L6,3 L0,6" fill="#334155"/></marker></defs>
  <rect x="20" y="60" width="90" height="44" rx="8" fill="#dbeafe" stroke="#2563eb"/>
  <text x="65" y="87" text-anchor="middle" font-size="12">Read notes</text>
  <rect x="135" y="60" width="90" height="44" rx="8" fill="#dcfce7" stroke="#16a34a"/>
  <text x="180" y="87" text-anchor="middle" font-size="12">Recall</text>
  <rect x="250" y="60" width="90" height="44" rx="8" fill="#fef3c7" stroke="#d97706"/>
  <text x="295" y="87" text-anchor="middle" font-size="12">Check gaps</text>
  <line x1="110" y1="82" x2="132" y2="82" stroke="#334155" marker-end="url(#a)"/>
  <line x1="225" y1="82" x2="247" y2="82" stroke="#334155" marker-end="url(#a)"/>
  <path d="M295 106 C295 145 65 145 65 107" fill="none" stroke="#334155" stroke-dasharray="4 4" marker-end="url(#a)"/>
  <text x="180" y="158" text-anchor="middle" font-size="11">repeat until confident</text>
</svg>
```""",
        ),
        (
            "Make a labelled Venn diagram of two study topics.",
            """```svg
<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 320 200" role="img" aria-label="Venn diagram">
  <rect width="320" height="200" fill="#f8fafc"/>
  <circle cx="125" cy="100" r="62" fill="#3b82f6" fill-opacity=".35" stroke="#2563eb"/>
  <circle cx="195" cy="100" r="62" fill="#f59e0b" fill-opacity=".35" stroke="#d97706"/>
  <text x="88" y="96" text-anchor="middle" font-size="12">Algebra</text>
  <text x="232" y="96" text-anchor="middle" font-size="12">Geometry</text>
  <text x="160" y="104" text-anchor="middle" font-size="11">Graphs</text>
  <text x="160" y="28" text-anchor="middle" font-size="13" font-weight="700">Shared ideas</text>
</svg>
```""",
        ),
        (
            "Draw a labelled coordinate plane with a line.",
            """```svg
<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 260 220" role="img" aria-label="Coordinate plane">
  <rect width="260" height="220" fill="#fff"/>
  <g stroke="#cbd5e1"><path d="M40 40H220M40 80H220M40 120H220M40 160H220M40 200H220"/><path d="M60 20V200M100 20V200M140 20V200M180 20V200"/></g>
  <line x1="40" y1="180" x2="230" y2="180" stroke="#0f172a" stroke-width="1.5"/>
  <line x1="60" y1="200" x2="60" y2="20" stroke="#0f172a" stroke-width="1.5"/>
  <text x="238" y="184" font-size="12">x</text>
  <text x="52" y="16" font-size="12">y</text>
  <line x1="60" y1="180" x2="180" y2="60" stroke="#dc2626" stroke-width="2"/>
  <circle cx="140" cy="100" r="4" fill="#dc2626"/>
  <text x="148" y="96" font-size="11">(2, 2)</text>
  <text x="30" y="184" font-size="11">0</text>
</svg>
```""",
        ),
        (
            "Make a labelled diagram of a plant cell.",
            """```svg
<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 320 200" role="img" aria-label="Plant cell">
  <rect x="30" y="35" width="260" height="130" rx="16" fill="#ecfdf5" stroke="#15803d" stroke-width="5"/>
  <rect x="46" y="51" width="228" height="98" rx="10" fill="none" stroke="#86efac"/>
  <ellipse cx="120" cy="100" rx="38" ry="30" fill="#bfdbfe" stroke="#2563eb"/>
  <circle cx="120" cy="100" r="10" fill="#1d4ed8"/>
  <ellipse cx="220" cy="78" rx="26" ry="15" fill="#bbf7d0" stroke="#15803d"/>
  <ellipse cx="220" cy="124" rx="26" ry="15" fill="#bbf7d0" stroke="#15803d"/>
  <path d="M60 140 Q80 110 100 140" fill="none" stroke="#ca8a04" stroke-width="2"/>
  <text x="120" y="174" text-anchor="middle" font-size="11">nucleus</text>
  <text x="220" y="166" text-anchor="middle" font-size="11">chloroplast</text>
  <text x="70" y="30" font-size="11">cell wall</text>
</svg>
```""",
        ),
        (
            "Create a labelled water-cycle diagram without a generated image.",
            """```svg
<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 360 220" role="img" aria-label="Water cycle">
  <rect width="360" height="220" fill="#f0f9ff"/>
  <path d="M0 160 Q60 145 120 160 T240 160 T360 160 V220 H0Z" fill="#0ea5e9" opacity=".5"/>
  <path d="M30 55 Q90 25 150 55 T270 55" fill="none" stroke="#334155" stroke-width="2" marker-end="url(#b)"/>
  <defs><marker id="b" markerWidth="8" markerHeight="8" refX="6" refY="3" orient="auto"><path d="M0,0 L6,3 L0,6" fill="#334155"/></marker></defs>
  <circle cx="70" cy="46" r="18" fill="#e2e8f0" stroke="#64748b"/>
  <circle cx="100" cy="38" r="22" fill="#e2e8f0" stroke="#64748b"/>
  <text x="70" y="88" font-size="12">evaporation</text>
  <path d="M250 100 L250 140" stroke="#2563eb" stroke-width="2" marker-end="url(#b)"/>
  <text x="258" y="125" font-size="12">precipitation</text>
  <text x="180" y="205" text-anchor="middle" font-size="12">collection</text>
  <text x="175" y="40" text-anchor="middle" font-size="12">condensation</text>
</svg>
```""",
        ),
        (
            "Draw a labelled simple circuit with a battery and bulb.",
            """```svg
<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 300 180" role="img" aria-label="Simple circuit">
  <rect width="300" height="180" fill="#fff"/>
  <rect x="60" y="45" width="180" height="90" rx="6" fill="none" stroke="#334155" stroke-width="2"/>
  <line x1="105" y1="90" x2="105" y2="60" stroke="#334155" stroke-width="2"/>
  <line x1="115" y1="80" x2="115" y2="70" stroke="#334155" stroke-width="4"/>
  <text x="110" y="125" text-anchor="middle" font-size="12">battery</text>
  <circle cx="210" cy="90" r="15" fill="#fef3c7" stroke="#d97706" stroke-width="2"/>
  <path d="M198 78 L222 102 M222 78 L198 102" stroke="#d97706"/>
  <text x="210" y="125" text-anchor="middle" font-size="12">bulb</text>
  <text x="150" y="36" text-anchor="middle" font-size="12">wire</text>
</svg>
```""",
        ),
        (
            "Create a labelled timeline for three historical events.",
            """```svg
<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 360 170" role="img" aria-label="Timeline">
  <rect width="360" height="170" fill="#f8fafc"/>
  <line x1="30" y1="85" x2="330" y2="85" stroke="#334155" stroke-width="2"/>
  <circle cx="80" cy="85" r="6" fill="#2563eb"/>
  <circle cx="180" cy="85" r="6" fill="#0d9488"/>
  <circle cx="280" cy="85" r="6" fill="#d97706"/>
  <text x="80" y="65" text-anchor="middle" font-size="12">1859</text>
  <text x="80" y="108" text-anchor="middle" font-size="11">Origin</text>
  <text x="180" y="65" text-anchor="middle" font-size="12">1905</text>
  <text x="180" y="108" text-anchor="middle" font-size="11">Relativity</text>
  <text x="280" y="65" text-anchor="middle" font-size="12">1969</text>
  <text x="280" y="108" text-anchor="middle" font-size="11">Moon landing</text>
</svg>
```""",
        ),
        (
            "Make a labelled three-layer technology stack.",
            """```svg
<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 300 190" role="img" aria-label="Three-layer stack">
  <rect width="300" height="190" fill="#fff"/>
  <rect x="45" y="30" width="210" height="38" rx="6" fill="#dbeafe" stroke="#2563eb"/>
  <text x="150" y="54" text-anchor="middle" font-size="13">UI · React</text>
  <rect x="45" y="76" width="210" height="38" rx="6" fill="#dcfce7" stroke="#16a34a"/>
  <text x="150" y="100" text-anchor="middle" font-size="13">API · FastAPI</text>
  <rect x="45" y="122" width="210" height="38" rx="6" fill="#fef3c7" stroke="#d97706"/>
  <text x="150" y="146" text-anchor="middle" font-size="13">Data · SQLite</text>
</svg>
```""",
        ),
        (
            "Draw a labelled pie chart for a study-time split.",
            """```svg
<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 280 200" role="img" aria-label="Study time pie chart">
  <rect width="280" height="200" fill="#fff"/>
  <path d="M110 100 L110 35 A65 65 0 0 1 166 132 Z" fill="#2563eb"/>
  <path d="M110 100 L166 132 A65 65 0 0 1 58 145 Z" fill="#0d9488"/>
  <path d="M110 100 L58 145 A65 65 0 0 1 110 35 Z" fill="#f59e0b"/>
  <text x="110" y="100" text-anchor="middle" font-size="11">time</text>
  <text x="210" y="66" font-size="12">■ Reading 40%</text>
  <text x="210" y="92" font-size="12" fill="#0d9488">■ Practice 35%</text>
  <text x="210" y="118" font-size="12" fill="#b45309">■ Review 25%</text>
</svg>
```""",
        ),
    ]
    for user, assistant in examples:
        add(user, assistant, "manual-svg")


def safe(name: str, fn) -> None:
    try:
        fn()
    except Exception as exc:
        print(f"skip {name}: {type(exc).__name__}: {exc}")


def main() -> int:
    add_existing()
    add_app_layouts()
    add_short_svgs()
    add_compact_visuals()
    add_manual_diagrams()
    safe("svgx", lambda: add_svgx(500))
    safe("svgx-un", lambda: add_svgx_un(300))
    safe("code-search", lambda: add_code_search(350))
    safe("code-instructions", lambda: add_code_instructions(250))
    safe("webui", lambda: add_webui(150))
    safe("flux-prompts", lambda: add_flux_prompts(200))
    safe("flashcards", lambda: add_flashcards(250))

    # Preserve the original held-out test rows as an intrinsic eval set.
    old_test: list[dict] = []
    old_test_path = OLD / "test.jsonl"
    if old_test_path.exists():
        for line in old_test_path.read_text(encoding="utf-8").splitlines():
            if line.strip():
                item = json.loads(line)
                msgs = item.get("messages") or []
                if len(msgs) >= 3:
                    old_test.append(
                        {
                            "source": "aria-test",
                            "messages": msgs,
                        }
                    )

    random.Random(42).shuffle(records)
    # 90 / 5 / 5, with at least a small validation/test set.
    n = len(records)
    n_test = max(8, int(n * 0.05))
    n_valid = max(8, int(n * 0.05))
    test = records[:n_test]
    valid = records[n_test : n_test + n_valid]
    train = records[n_test + n_valid :]
    test = old_test + test

    OUT.mkdir(parents=True, exist_ok=True)
    for name, rows in (("train", train), ("valid", valid), ("test", test)):
        with (OUT / f"{name}.jsonl").open("w", encoding="utf-8") as fh:
            for row in rows:
                fh.write(
                    json.dumps({"messages": row["messages"]}, ensure_ascii=False) + "\n"
                )
        with (OUT / f"{name}.meta.jsonl").open("w", encoding="utf-8") as fh:
            for row in rows:
                fh.write(
                    json.dumps(
                        {
                            "source": row["source"],
                            "user": row["messages"][1]["content"],
                            "assistant": row["messages"][2]["content"],
                        },
                        ensure_ascii=False,
                    )
                    + "\n"
                )
        print(f"{name}: {len(rows)}")

    print(f"total: {n} new + {len(old_test)} held-out test -> {OUT}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
