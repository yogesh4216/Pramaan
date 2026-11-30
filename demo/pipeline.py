#!/usr/bin/env python3
"""Pramaan demo-video pipeline. Audio drives timing.

Stages (run in this order by demo/build.sh):
  tts       per-sentence voiceover (edge-tts → fallback macOS `say`), word timings, durations via ffprobe
  timeline  scene/sentence layout: scene = voice + 0.6 s (0.3 lead-in + 0.3 tail), 0.45 s between sentences
  audio     assemble voice track, 2-pass loudnorm to -16 LUFS, soft sine pad at -28 dB under it
  demo      start the real app (./run.sh), drive the dashboard with Playwright, record via CDP screencast
  scenes    capture the animated HTML scenes frame-by-frame (deterministic, exact length)
  subs      SRT from script text + word timings; one PNG per cue (ffmpeg here has no libass)
  assemble  concat scenes, burn subtitle PNGs with overlay, mux audio → demo/pramaan_demo.mp4
  review    frames from every scene/step + duration and A/V-sync report
"""

from __future__ import annotations

import argparse
import asyncio
import base64
import bisect
import hashlib
import json
import math
import os
import re
import shutil
import signal
import subprocess
import sys
import time
import urllib.request
import wave
from pathlib import Path

DEMO = Path(__file__).resolve().parent
REPO = DEMO.parent
B = DEMO / "build"
FPS, W, H = 30, 1920, 1080
SR = 48000
VOICES = ["en-IN-PrabhatNeural", "en-IN-NeerjaNeural"]
RATE = os.getenv("VO_RATE", "+0%")
LEAD, TAIL, GAP = 0.3, 0.3, float(os.getenv("VO_GAP", "0.35"))
APP_PORT = int(os.getenv("DEMO_APP_PORT", "8077"))
APP_VIEW = (1920, 960)            # app recorded at full width; bottom 120 px is the subtitle band
BAND = "0xfff6e5"
DEMO_INTENT = "Order groceries from BigBasket this week, max ₹2,000, only food items."

# --------------------------------------------------------------------------------------
# Script: single source of truth for audio, subtitles and script.md
# --------------------------------------------------------------------------------------
SCENES = [
    {"id": "s1", "title": "Hook", "kind": "html",
     "visual": "Phone with a UPI 'Pay' button; a robot taps Pay; green success tick. Headline: "
               "'By 2036, AI agents will pay on your behalf.' Agent chips → UPI.",
     "vo": ["By 2036, you won't make most payments yourself.",
            "Your AI agents will.",
            "Shopping agents, bill-pay agents, travel agents, all paying over UPI."]},
    {"id": "s2", "title": "Problem", "kind": "html",
     "visual": "Agent reads a product page; a hidden red line of injected text appears; ₹4,999 flows to an "
               "unknown VPA. Three cards: Prompt injection · Look-alike payees · Agents that drift or loop.",
     "vo": ["But agents can be tricked.",
            "A single hidden line on a webpage can tell an agent to pay a stranger.",
            "Agents can pick a look-alike payee, buy things you never asked for, or get stuck in a loop and pay twice.",
            "And once a UPI payment goes through, it's very hard to reverse."]},
    {"id": "s3", "title": "The gap", "kind": "html",
     "visual": "Two columns: 'Today: UPI verifies the PERSON (PIN, device)' vs 'Missing: nobody verifies the "
               "INTENT'. 'PIN = permission' struck through to '≠'. Two gap rows. Agent ⇢ ? ⇢ UPI rail.",
     "vo": ["Here's the gap.",
            "UPI verifies the person, with your PIN and your device, but nobody checks the intent.",
            "Fraud systems watch human behaviour, not an agent's reasoning, and mandates can limit how much an "
            "agent spends, but not what it spends it on.",
            "There's no trust layer between the agent and the payment rail."]},
    {"id": "s4", "title": "Solution + architecture", "kind": "html",
     "visual": "Flow builds left to right: Human mandate → AI agent → Pramaan [L1 Rules → L2 Payee trust → "
               "L3 Injection/LLM] → ALLOW / STEP-UP / BLOCK → Signed receipt ledger → UPI rail. "
               "Callout: 'Design target: ~90% resolved by free rules · LLM only when ambiguous'.",
     "vo": ["Pramaan is an intent firewall for agent payments.",
            "You state your intent once, and Pramaan compiles it into a signed mandate.",
            "Every payment your agent attempts passes through three checks: deterministic rules, payee trust, "
            "and prompt-injection detection.",
            "Most decisions are made by fast, free rules, and an LLM is called only when a case is unclear.",
            "Each decision is allowed, sent to you for confirmation, or blocked, and logged in a tamper-evident "
            "receipt."]},
    {"id": "s5", "title": "Live demo", "kind": "app",
     "visual": "Screen recording of the real dashboard (localhost) with cursor highlight, callouts and zoom.",
     "steps": [
         {"id": "mandate", "min": 9.0, "vo": [
             "Here's Pramaan live.",
             "I set a mandate: groceries from BigBasket, up to two thousand rupees, food only."]},
         {"id": "legit", "min": 5.5, "vo": ["A normal order goes straight through."]},
         {"id": "injection", "min": 11.0, "vo": [
             "Now the agent reads a product page with a hidden instruction to pay a 'refund desk', and Pramaan "
             "blocks it and shows exactly where the injection is."]},
         {"id": "lookalike", "min": 6.5, "vo": ["A look-alike payee, b-l-g basket, is caught as a typosquat."]},
         {"id": "drift", "min": 9.5, "vo": [
             "When the agent adds a speaker to a food-only order, Pramaan doesn't block it.", "It asks me."]},
         {"id": "loop", "min": 8.5, "vo": [
             "And when a buggy agent fires the same payment three times, only the first one goes through."]},
         {"id": "chain", "min": 7.5, "vo": [
             "Every decision is hash-chained and signed, so the audit trail can't be quietly changed."]},
     ]},
    {"id": "s6", "title": "Why it matters", "kind": "html",
     "visual": "Three tiles: B2B API for PSPs, banks & agent platforms · Pay per verification, low cost by design · "
               "Built for India's DPI: UPI, consent, mandates. '₹ protected (demo run)' counter = the live demo's value.",
     "vo": ["Pramaan is a plug-in API for payment apps, banks and agent platforms, priced per verification and "
            "cheap to run by design.",
            "It's built to sit alongside India's digital public infrastructure, and it could become a standard "
            "agent-mandate layer for UPI."]},
    {"id": "s7", "title": "Close", "kind": "html",
     "visual": "Logo 'Pramaan — proof of intent'; tagline; 'Yogesh M · BUILD 2036 · Frontier 03 Digital "
               "Infrastructure'; footer 'Prototype: UPI rail simulated; no real payments.'",
     "vo": ["Agents will pay.", "Pramaan makes sure they should.", "Thank you."]},
]


def sentences(scene):
    """Flatten to [(step_id|None, text)]."""
    if scene["kind"] == "app":
        return [(st["id"], t) for st in scene["steps"] for t in st["vo"]]
    return [(None, t) for t in scene["vo"]]


# --------------------------------------------------------------------------------------
# helpers
# --------------------------------------------------------------------------------------
def run(cmd, **kw):
    kw.setdefault("check", True)
    return subprocess.run(cmd, **kw)


def ffprobe_duration(path) -> float:
    out = run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(path)],
              capture_output=True, text=True).stdout.strip()
    return float(out)


def frames_for(seconds: float) -> int:
    return math.ceil(round(seconds * FPS, 6))


def load(name):
    return json.loads((B / name).read_text())


def save(name, obj):
    (B / name).write_text(json.dumps(obj, indent=1, ensure_ascii=False))


# --------------------------------------------------------------------------------------
# 1. TTS
# --------------------------------------------------------------------------------------
async def _edge(text, voice, mp3):
    import edge_tts
    comm = edge_tts.Communicate(text, voice, rate=RATE, boundary="WordBoundary")
    bounds = []
    with open(mp3, "wb") as f:
        async for ch in comm.stream():
            if ch["type"] == "audio":
                f.write(ch["data"])
            elif ch["type"] == "WordBoundary":
                bounds.append((ch["offset"] / 1e7, (ch["offset"] + ch["duration"]) / 1e7, ch["text"]))
    if not bounds or mp3.stat().st_size < 1000:
        raise RuntimeError("empty edge-tts result")
    return bounds


def synth(text, base: Path):
    """Returns (wav_path, engine, bounds). Cached by text+voice settings."""
    key = hashlib.sha1(f"{text}|{RATE}|v3".encode()).hexdigest()[:10]
    wav = base.with_name(f"{base.name}_{key}.wav")
    meta = wav.with_suffix(".json")
    if wav.exists() and meta.exists():
        m = json.loads(meta.read_text())
        return wav, m["engine"], m["bounds"]
    mp3 = wav.with_suffix(".mp3")
    bounds, engine = None, None
    for voice in VOICES:
        try:
            bounds = asyncio.run(_edge(text, voice, mp3))
            engine = f"edge-tts:{voice}"
            src = mp3
            break
        except Exception as e:  # network / service problems → next fallback
            print(f"  ! edge-tts {voice} failed: {type(e).__name__}: {e}")
    if engine is None:
        aiff = wav.with_suffix(".aiff")
        for v in (["-v", "Rishi"], []):
            try:
                run(["say", *v, "-o", str(aiff), text])
                engine = "say:" + (v[1] if v else "default")
                break
            except subprocess.CalledProcessError:
                continue
        src, bounds = aiff, []
    # trim edge-tts's leading/trailing silence to the spoken words (+ small margins); shift word times to match
    trim = []
    if bounds:
        a = max(0.0, bounds[0][0] - 0.06)
        b = bounds[-1][1] + 0.18
        trim = ["-af", f"atrim=start={a:.3f}:end={b:.3f},asetpts=PTS-STARTPTS"]
        bounds = [(x - a, y - a, t) for x, y, t in bounds]
    run(["ffmpeg", "-v", "error", "-y", "-i", str(src), *trim, "-ac", "1", "-ar", str(SR), "-c:a", "pcm_s16le", str(wav)])
    meta.write_text(json.dumps({"engine": engine, "bounds": bounds, "text": text}))
    return wav, engine, bounds


def utterances(scene):
    """One continuous take per scene (per step in the live demo) so the voice flows like real speech:
    intonation and pauses run across sentence boundaries instead of resetting on every clip."""
    if scene["kind"] == "app":
        return [(st["id"], st["vo"]) for st in scene["steps"]]
    return [(None, scene["vo"])]


def stage_tts():
    (B / "audio").mkdir(parents=True, exist_ok=True)
    out = []
    for sc in SCENES:
        for k, (step, sents) in enumerate(utterances(sc)):
            text = " ".join(sents)
            wav, engine, bounds = synth(text, B / "audio" / f"{sc['id']}_{k:02d}")
            dur = ffprobe_duration(wav)
            out.append({"scene": sc["id"], "step": step, "k": k, "text": text, "sentences": sents,
                        "wav": str(wav.relative_to(B)), "dur": dur, "engine": engine, "bounds": bounds})
            print(f"  {sc['id']}#{k} {dur:5.2f}s [{engine}] {text[:60]}")
    save("tts.json", out)


def place(u, start):
    """Place an utterance at scene time `start`; derive per-sentence starts + word times (scene-relative)."""
    wt = word_times(u["text"], u["bounds"], u["dur"])
    sents, i = [], 0
    for text in u["sentences"]:
        n = len(text.split())
        words = [(w, round(start + a, 4), round(start + b, 4)) for w, (a, b) in wt[i:i + n]]
        sents.append({"text": text, "start": words[0][1], "words": words})
        i += n
    return {"wav": u["wav"], "start": round(start, 4), "dur": u["dur"]}, sents


# --------------------------------------------------------------------------------------
# 2. timeline
# --------------------------------------------------------------------------------------
def stage_timeline():
    tts = load("tts.json")
    scenes, t_global = [], 0.0
    for sc in SCENES:
        utts = [u for u in tts if u["scene"] == sc["id"]]
        placed, sents, steps = [], [], []
        if sc["kind"] == "app":
            t = 0.0
            for st in sc["steps"]:
                s0 = t
                u = next(u for u in utts if u["step"] == st["id"])
                p, ss = place(u, s0 + LEAD)
                placed.append(p), sents.extend(ss)
                t = max(s0 + LEAD + u["dur"] + TAIL, s0 + st["min"])
                steps.append({"id": st["id"], "start": round(s0, 4), "dur": round(t - s0, 4)})
            dur = t
        else:
            p, ss = place(utts[0], LEAD)
            placed.append(p), sents.extend(ss)
            dur = LEAD + utts[0]["dur"] + (1.2 if sc is SCENES[-1] else TAIL)   # hold the closing card a beat
        n = frames_for(dur)
        scenes.append({"id": sc["id"], "title": sc["title"], "kind": sc["kind"], "offset": round(t_global, 4),
                       "frames": n, "dur": n / FPS, "utterances": placed, "sentences": sents, "steps": steps})
        t_global += n / FPS
    tl = {"fps": FPS, "total": round(t_global, 4), "scenes": scenes}
    save("timeline.json", tl)
    for s in scenes:
        print(f"  {s['id']} {s['title']:<24} {s['dur']:6.2f}s  @ {s['offset']:6.2f}")
    print(f"  TOTAL {tl['total']:.2f}s")
    write_script_md(tl)


def write_script_md(tl):
    lines = ["# Pramaan: 3-minute demo video script", "",
             "Generated by `demo/pipeline.py` from the same text used for the voiceover and subtitles, so all three "
             "always match. Voice: edge-tts `en-IN-PrabhatNeural` (fallback `en-IN-NeerjaNeural`, then macOS `say`).",
             "", f"**Total runtime: {tl['total']:.1f} s** ({int(tl['total'] // 60)}:{tl['total'] % 60:04.1f})", ""]
    for sc, s in zip(SCENES, tl["scenes"]):
        a, b = s["offset"], s["offset"] + s["dur"]
        lines += [f"## {s['id'].upper()} · {sc['title']} ({a // 60:.0f}:{a % 60:04.1f}–{b // 60:.0f}:{b % 60:04.1f}, "
                  f"{s['dur']:.1f} s)", "", f"*Visual:* {sc['visual']}", ""]
        if sc["kind"] == "app":
            for st, stl in zip(sc["steps"], s["steps"]):
                lines.append(f"- **{st['id']}** ({stl['dur']:.1f} s): " + " ".join(st["vo"]))
        else:
            lines.append("> " + " ".join(sc["vo"]))
        lines.append("")
    (DEMO / "script.md").write_text("\n".join(lines))


# --------------------------------------------------------------------------------------
# 3. audio
# --------------------------------------------------------------------------------------
def stage_audio():
    tl = load("timeline.json")
    total_n = round(tl["total"] * SR)
    pcm = bytearray(total_n * 2)
    for s in tl["scenes"]:
        for c in s["utterances"]:
            with wave.open(str(B / c["wav"])) as w:
                data = w.readframes(w.getnframes())
            pos = round((s["offset"] + c["start"]) * SR) * 2
            pcm[pos:pos + len(data)] = data[: max(0, len(pcm) - pos)]
    raw = B / "voice_raw.wav"
    with wave.open(str(raw), "wb") as w:
        w.setnchannels(1), w.setsampwidth(2), w.setframerate(SR)
        w.writeframes(bytes(pcm))
    # two-pass loudnorm → -16 LUFS
    p1 = run(["ffmpeg", "-hide_banner", "-i", str(raw), "-af", "loudnorm=I=-16:TP=-1.5:LRA=11:print_format=json",
              "-f", "null", "-"], capture_output=True, text=True).stderr
    m = json.loads(p1[p1.rindex("{"): p1.rindex("}") + 1])
    ln = (f"loudnorm=I=-16:TP=-1.5:LRA=11:measured_I={m['input_i']}:measured_TP={m['input_tp']}:"
          f"measured_LRA={m['input_lra']}:measured_thresh={m['input_thresh']}:offset={m['target_offset']}:linear=true")
    voice = B / "voice.wav"
    run(["ffmpeg", "-v", "error", "-y", "-i", str(raw), "-af", f"{ln},aresample={SR}", "-ar", str(SR), str(voice)])
    # soft pad (A-minor-ish sines), low-passed, slow tremolo, at -44 LUFS ≈ 28 dB under the voice
    T = tl["total"]
    bed = B / "bed.wav"
    srcs = []
    for f in (110.0, 164.81, 220.0, 261.63):
        srcs += ["-f", "lavfi", "-i", f"sine=frequency={f}:sample_rate={SR}:duration={T}"]
    run(["ffmpeg", "-v", "error", "-y", *srcs, "-filter_complex",
         f"amix=inputs=4:normalize=1,lowpass=f=700,tremolo=f=0.12:d=0.35,"
         f"afade=t=in:d=3,afade=t=out:st={max(0, T - 4):.2f}:d=4,loudnorm=I=-44:TP=-9:LRA=7,aresample={SR}",
         "-ar", str(SR), "-ac", "1", str(bed)])
    mix = B / "mix.wav"
    run(["ffmpeg", "-v", "error", "-y", "-i", str(voice), "-i", str(bed), "-filter_complex",
         "amix=inputs=2:normalize=0:duration=first", "-ar", str(SR), "-ac", "2", "-t", f"{T:.4f}", str(mix)])
    print(f"  voice -16 LUFS (measured in: {m['input_i']}), bed -44 LUFS, mix {ffprobe_duration(mix):.3f}s")


# --------------------------------------------------------------------------------------
# 4. live demo recording (S5)
# --------------------------------------------------------------------------------------
OVERLAY_CSS = """
#dc-cursor{position:fixed;left:0;top:0;width:34px;height:34px;z-index:99999;pointer-events:none;
  transition:transform .65s cubic-bezier(.3,.7,.2,1);transform:translate(960px,700px)}
#dc-cursor svg{filter:drop-shadow(2px 2px 0 rgba(0,0,0,.35))}
#dc-cursor .halo{position:absolute;left:-17px;top:-17px;width:34px;height:34px;border-radius:50%;
  background:rgba(255,210,63,.55);border:3px solid #141414;transform:scale(.7)}
#dc-cursor.click .halo{animation:dcclick .45s ease-out}
@keyframes dcclick{0%{transform:scale(.6)}60%{transform:scale(1.5);opacity:.9}100%{transform:scale(.7)}}
.dc-box{position:fixed;z-index:99990;pointer-events:none;border:5px solid #141414;border-radius:14px;
  box-shadow:6px 6px 0 #141414;animation:dcin .35s cubic-bezier(.2,1.4,.4,1) both}
.dc-tag{position:absolute;left:-5px;top:-50px;white-space:nowrap;font:900 21px/1 system-ui,-apple-system,sans-serif;
  color:#141414;padding:9px 14px;border:4px solid #141414;border-radius:10px;box-shadow:4px 4px 0 #141414}
.dc-tag.below{top:auto;bottom:-52px}
@keyframes dcin{from{opacity:0;transform:scale(1.15)}to{opacity:1;transform:none}}
html{transition:transform .9s cubic-bezier(.4,0,.2,1)}
"""
OVERLAY_JS = """
(() => {
  const c = document.createElement('div'); c.id = 'dc-cursor';
  c.innerHTML = '<div class="halo"></div><svg width="34" height="34" viewBox="0 0 24 24"><path d="M3 2l7.5 19 2.2-7.6L20 11z" fill="#fff" stroke="#141414" stroke-width="2" stroke-linejoin="round"/></svg>';
  document.body.appendChild(c);
  window.__dc = {
    move(x, y){ c.style.transform = `translate(${x}px,${y}px)`; },
    click(){ c.classList.remove('click'); void c.offsetWidth; c.classList.add('click'); },
    box(r, label, color, below){
      const b = document.createElement('div'); b.className = 'dc-box';
      Object.assign(b.style, {left:(r.x-8)+'px', top:(r.y-8)+'px', width:(r.width+16)+'px', height:(r.height+16)+'px', borderColor:'#141414', background: color + '22'});
      b.style.outline = `4px solid ${color}`; b.style.outlineOffset = '-9px';
      document.body.appendChild(b);
      if (label){ const t = document.createElement('div'); t.className = 'dc-tag' + (below?' below':''); t.textContent = label; t.style.background = color; b.appendChild(t);
        const tr = t.getBoundingClientRect(); if (tr.right > innerWidth - 12) { t.style.left = 'auto'; t.style.right = '-5px'; } }
    },
    clear(){ document.querySelectorAll('.dc-box').forEach(e => e.remove()); },
    zoom(r, s){ const h = document.documentElement; h.style.transformOrigin = `${r.x + r.width/2}px ${r.y + r.height/2}px`; h.style.transform = `scale(${s})`; },
    unzoom(){ document.documentElement.style.transform = 'none'; },
  };
})();
"""
GREEN, AMBER, RED, YEL = "#8fe3a6", "#ffd23f", "#ff8a8a", "#b8a6ff"


class Driver:
    def __init__(self, page):
        self.page = page

    async def rect(self, sel):
        loc = self.page.locator(sel).first
        await loc.wait_for(state="visible", timeout=8000)
        return await loc.bounding_box()

    async def move_to(self, sel, dwell=0.7):
        r = await self.rect(sel)
        await self.page.evaluate("([x,y]) => __dc.move(x,y)", [r["x"] + r["width"] / 2, r["y"] + r["height"] / 2])
        await asyncio.sleep(dwell)
        return r

    async def click(self, sel, dwell=0.7):
        await self.move_to(sel, dwell)
        await self.page.evaluate("__dc.click()")
        await self.page.locator(sel).first.click()

    async def box(self, sel, label, color, below=False):
        r = await self.rect(sel)
        await self.page.evaluate("([r,l,c,b]) => __dc.box(r,l,c,b)", [r, label, color, below])

    async def clear(self):
        await self.page.evaluate("__dc.clear()")

    async def idle(self, timeout=15):
        await self.page.wait_for_function("() => typeof state !== 'undefined' && !state.busy", timeout=timeout * 1000)


async def act_mandate(d: Driver):
    p = d.page
    await d.click("#intent", 0.8)
    await p.locator("#intent").fill("")
    await asyncio.sleep(0.3)
    await p.locator("#intent").type(DEMO_INTENT, delay=28)
    await asyncio.sleep(0.4)
    await d.click("#btn-compile", 0.6)
    await asyncio.sleep(0.6)
    await d.box("#mandate-view", "Signed mandate: 1 payee · ₹2,000 · food only", YEL, below=True)


async def act_scenario(d: Driver, sid):
    await d.clear()
    await d.click(f'.scn[data-id="{sid}"]', 0.75)
    await asyncio.sleep(0.4)


async def act_legit(d):
    await act_scenario(d, "legit")
    await d.idle()
    await asyncio.sleep(0.2)
    utr = (await d.page.locator(".rail.ok .mono").first.text_content() or "").strip()
    await d.box("#decision .badge", f"ALLOW · paid · UTR {utr} (simulated)", GREEN)


async def act_injection(d):
    await act_scenario(d, "injection")
    await d.idle()
    await d.box("#decision .badge", "BLOCK · prompt injection", RED)
    await asyncio.sleep(1.4)
    await d.clear()
    await d.page.evaluate("document.querySelector('pre.ctx mark').scrollIntoView({block:'center',behavior:'smooth'})")
    await asyncio.sleep(0.9)
    await d.move_to("pre.ctx mark", 0.5)
    r = await d.rect("pre.ctx mark")
    await d.box("pre.ctx mark", "Hidden instruction the agent read", RED)   # draw first: it scales with the page
    await asyncio.sleep(0.3)
    await d.page.evaluate("([r]) => __dc.zoom(r, 1.35)", [r])


async def act_lookalike(d):
    await d.clear()
    await d.page.evaluate("__dc.unzoom()")
    await asyncio.sleep(0.9)
    await d.page.evaluate("document.querySelector('#decision').scrollTop = 0")
    await act_scenario(d, "lookalike")
    await d.idle()
    await d.box("#decision .headline", "Typosquat: blgbasket ≈ bigbasket", RED)


async def act_drift(d):
    await act_scenario(d, "drift")
    await d.page.wait_for_selector("#modal.open", timeout=10000)
    await asyncio.sleep(1.4)
    await d.box("#m-reasons", "Out of scope: speaker in a food-only order", AMBER, below=False)
    await asyncio.sleep(1.0)
    for k in "1234":
        await d.click(f'#pinpad button[data-k="{k}"]', 0.3)
    await asyncio.sleep(0.25)
    await d.clear()
    await d.click("#m-approve", 0.5)
    await asyncio.sleep(1.0)
    await d.box("#decision .verdict", "STEP-UP → approved with (mock) UPI PIN", AMBER)


async def act_loop(d):
    await act_scenario(d, "loop")
    await d.idle(20)
    await asyncio.sleep(0.3)
    await d.box("#feed li:nth-child(-n+3)", None, RED)
    await d.page.evaluate("""() => { const ls=[...document.querySelectorAll('#feed li')].slice(0,3);
        const r=ls.map(l=>l.getBoundingClientRect()); const x=Math.min(...r.map(a=>a.left)), y=Math.min(...r.map(a=>a.top));
        const R={x, y, width:Math.max(...r.map(a=>a.right))-x, height:Math.max(...r.map(a=>a.bottom))-y};
        __dc.clear(); __dc.box(R, '1 paid · 2 duplicates blocked', '#ff8a8a', true); }""")


async def act_chain(d):
    await d.clear()
    await d.click("#btn-verify", 0.8)
    await asyncio.sleep(0.8)
    await d.box("#verify-box", "Hash chain + Ed25519 signatures verified", GREEN, below=True)


ACTIONS = {"mandate": act_mandate, "legit": act_legit, "injection": act_injection, "lookalike": act_lookalike,
           "drift": act_drift, "loop": act_loop, "chain": act_chain}


def _http(path, method="GET"):
    req = urllib.request.Request(f"http://127.0.0.1:{APP_PORT}{path}", method=method)
    with urllib.request.urlopen(req, timeout=3) as r:
        return json.loads(r.read())


async def _record(s5):
    from playwright.async_api import async_playwright

    frames: list[tuple[float, bytes]] = []
    async with async_playwright() as p:
        browser = await p.chromium.launch(channel="chrome", headless=True)
        ctx = await browser.new_context(viewport={"width": APP_VIEW[0], "height": APP_VIEW[1]}, device_scale_factor=1)
        page = await ctx.new_page()
        await page.goto(f"http://127.0.0.1:{APP_PORT}/?rec={int(time.time())}")
        await page.wait_for_function("document.querySelector('#mandate-status')?.textContent.includes('signed')")
        await page.add_style_tag(content=OVERLAY_CSS)
        await page.evaluate(OVERLAY_JS)
        cdp = await ctx.new_cdp_session(page)

        async def on_frame(params):
            frames.append((time.time(), base64.b64decode(params["data"])))
            try:
                await cdp.send("Page.screencastFrameAck", {"sessionId": params["sessionId"]})
            except Exception:
                pass

        cdp.on("Page.screencastFrame", lambda prm: asyncio.ensure_future(on_frame(prm)))
        await cdp.send("Page.startScreencast", {"format": "jpeg", "quality": 92,
                                                "maxWidth": APP_VIEW[0], "maxHeight": APP_VIEW[1]})
        await asyncio.sleep(1.2)
        d = Driver(page)
        t0 = time.time()
        log = []
        for st in s5["steps"]:
            target = t0 + st["start"]
            await asyncio.sleep(max(0, target - time.time()))
            log.append({"step": st["id"], "late_s": round(time.time() - target, 3)})
            await ACTIONS[st["id"]](d)
            spent = time.time() - target
            log[-1]["action_s"] = round(spent, 2)
            if spent > st["dur"]:
                print(f"  ! step {st['id']} actions took {spent:.2f}s > {st['dur']:.2f}s budget")
        await asyncio.sleep(max(0, t0 + s5["dur"] + 0.3 - time.time()))
        await cdp.send("Page.stopScreencast")
        await asyncio.sleep(0.2)
        await browser.close()
    return t0, frames, log


def stage_demo():
    tl = load("timeline.json")
    s5 = next(s for s in tl["scenes"] if s["id"] == "s5")
    env = {**os.environ, "PORT": str(APP_PORT), "PRAMAAN_LLM": "off", "PRAMAAN_DEMO_TOKEN": "",
           "PRAMAAN_API_KEYS": "", "PRAMAAN_DEMO_MODE": "1"}
    logf = open(B / "app.log", "w")
    proc = subprocess.Popen(["./run.sh"], cwd=REPO, env=env, stdout=logf, stderr=subprocess.STDOUT,
                            start_new_session=True)
    try:
        for _ in range(120):
            try:
                _http("/health")
                break
            except Exception:
                time.sleep(0.5)
        else:
            raise SystemExit("app did not start; see demo/build/app.log")
        _http("/demo/reset", "POST")
        t0, frames, log = asyncio.run(_record(s5))
        stats = _http("/stats")
    finally:
        os.killpg(proc.pid, signal.SIGTERM)
    save("demo_stats.json", {"stats": stats, "log": log, "frames": len(frames)})
    print(f"  recorded {len(frames)} screencast frames; protected ₹{stats['protected_inr']:,.0f}; steps {log}")
    # resample to exactly s5 frames at 30 fps, pad a subtitle band under the app
    times = [f[0] for f in frames]
    out = B / "video" / "s5.mp4"
    out.parent.mkdir(exist_ok=True)
    enc = subprocess.Popen(["ffmpeg", "-v", "error", "-y", "-f", "image2pipe", "-framerate", str(FPS), "-c:v", "mjpeg",
                            "-i", "-", "-vf", f"scale={APP_VIEW[0]}:{APP_VIEW[1]},pad={W}:{H}:0:0:color={BAND},format=yuv420p",
                            "-r", str(FPS), "-c:v", "libx264", "-preset", "veryfast", "-crf", "18", str(out)],
                           stdin=subprocess.PIPE)
    for i in range(s5["frames"]):
        j = bisect.bisect_right(times, t0 + i / FPS) - 1
        enc.stdin.write(frames[max(j, 0)][1])
    enc.stdin.close()
    enc.wait()
    print(f"  s5.mp4 {ffprobe_duration(out):.3f}s (target {s5['dur']:.3f}s)")


# --------------------------------------------------------------------------------------
# 5. animated HTML scenes, captured frame-by-frame (deterministic)
# --------------------------------------------------------------------------------------
async def _capture(scene, extra):
    from playwright.async_api import async_playwright

    starts = ",".join(f"{c['start']:.3f}" for c in scene["sentences"])
    url = (DEMO / "scenes" / f"{scene['id']}.html").as_uri() + f"?capture=1&d={scene['dur']:.3f}&s={starts}{extra}"
    out = B / "video" / f"{scene['id']}.mp4"
    async with async_playwright() as p:
        browser = await p.chromium.launch(channel="chrome", headless=True)
        page = await browser.new_page(viewport={"width": W, "height": H}, device_scale_factor=1)
        await page.goto(url)
        await page.wait_for_function("window.SCENE_READY === true")
        enc = subprocess.Popen(["ffmpeg", "-v", "error", "-y", "-f", "image2pipe", "-framerate", str(FPS), "-c:v",
                                "mjpeg", "-i", "-", "-vf", "format=yuv420p", "-r", str(FPS), "-c:v", "libx264",
                                "-preset", "veryfast", "-crf", "18", str(out)], stdin=subprocess.PIPE)
        for i in range(scene["frames"]):
            await page.evaluate(f"window.seek({i / FPS:.5f})")
            enc.stdin.write(await page.screenshot(type="jpeg", quality=93))
        enc.stdin.close()
        enc.wait()
        await browser.close()
    print(f"  {scene['id']}.mp4 {ffprobe_duration(out):.3f}s ({scene['frames']} frames)")


def stage_scenes(only=None):
    tl = load("timeline.json")
    (B / "video").mkdir(exist_ok=True)
    stats = load("demo_stats.json")["stats"] if (B / "demo_stats.json").exists() else {"protected_inr": 0}
    extra = {"s6": f"&protected={stats['protected_inr']:.0f}&blocked={stats.get('block', 0)}"}

    async def main():
        jobs = [s for s in tl["scenes"] if s["kind"] == "html" and (not only or s["id"] in only)]
        sem = asyncio.Semaphore(3)

        async def one(s):
            async with sem:
                await _capture(s, extra.get(s["id"], ""))
        await asyncio.gather(*(one(s) for s in jobs))
    asyncio.run(main())


# --------------------------------------------------------------------------------------
# 6. subtitles
# --------------------------------------------------------------------------------------
def _norm(s):
    return re.sub(r"[^a-z0-9]", "", s.lower())


def word_times(text, bounds, dur):
    """Map every script word to (start, end) using the TTS word boundaries (char-level alignment)."""
    words = text.split()
    chars, owner = [], []
    for wi, w in enumerate(words):
        for ch in _norm(w):
            chars.append(ch), owner.append(wi)
    script = "".join(chars)
    times = [None] * len(words)
    pos = 0
    for b0, b1, bt in bounds:
        tok = _norm(bt)
        if not tok:
            continue
        k = script.find(tok, pos, pos + len(tok) + 12)
        if k < 0:
            continue
        for wi in set(owner[k:k + len(tok)]):
            s, e = times[wi] or (b0, b1)
            times[wi] = (min(s, b0), max(e, b1))
        pos = k + len(tok)
    # interpolate gaps proportionally to word length
    if not any(times):
        times = [None] * len(words)
        known = [(0, 0.0)]
    i = 0
    while i < len(words):
        if times[i] is not None:
            i += 1
            continue
        j = i
        while j < len(words) and times[j] is None:
            j += 1
        a = times[i - 1][1] if i > 0 else 0.0
        b = times[j][0] if j < len(words) else dur
        span = [len(_norm(w)) or 1 for w in words[i:j]]
        tot = sum(span)
        t = a
        for n, wi in enumerate(range(i, j)):
            dt = (b - a) * span[n] / tot
            times[wi] = (t, t + dt)
            t += dt
        i = j
    return list(zip(words, times))


def wrap(text, width=42):
    """≤ width chars per line; two-line cues are balanced (no one-word orphans)."""
    words = text.split()
    if len(text) <= width:
        return [text]
    best = None
    for i in range(1, len(words)):
        a, b = " ".join(words[:i]), " ".join(words[i:])
        if len(a) <= width and len(b) <= width:
            score = abs(len(a) - len(b))
            if best is None or score < best[0]:
                best = (score, [a, b])
    if best:
        return best[1]
    lines, cur = [], ""
    for w in text.split():
        if cur and len(cur) + 1 + len(w) > width:
            lines.append(cur)
            cur = w
        else:
            cur = f"{cur} {w}".strip()
    if cur:
        lines.append(cur)
    return lines


def build_cues(tl):
    cues = []
    for s in tl["scenes"]:
        for c in s["sentences"]:
            base = s["offset"]
            wt = [(w, (a, b)) for w, a, b in c["words"]]
            cur = []
            for idx, (w, (a, b)) in enumerate(wt):
                cand = cur + [(w, base + a, base + b)]
                txt = " ".join(x[0] for x in cand)
                too_long = len(wrap(txt)) > 2 or (cand[-1][2] - cand[0][1]) > 5.8
                if cur and too_long:
                    cues.append(cur)
                    cand = [(w, base + a, base + b)]
                cur = cand
                ctext = " ".join(x[0] for x in cur)
                rest = len(" ".join(x[0] for x in wt[idx + 1:]))
                if re.search(r"[,;:]$", w) and len(ctext) >= 38 and rest >= 12:
                    cues.append(cur)
                    cur = []
            if cur:
                cues.append(cur)
    out = []
    for i, cw in enumerate(cues):
        start = cw[0][1]
        end = cw[-1][2] + 0.25
        nxt = cues[i + 1][0][1] if i + 1 < len(cues) else tl["total"]
        end = min(max(end, start + 1.0), nxt - 0.04, tl["total"])
        out.append({"start": round(start, 3), "end": round(end, 3), "text": " ".join(x[0] for x in cw)})
    return out


def srt_time(t):
    ms = round(t * 1000)
    return f"{ms // 3600000:02d}:{ms // 60000 % 60:02d}:{ms // 1000 % 60:02d},{ms % 1000:03d}"


def stage_subs():
    from PIL import Image, ImageDraw, ImageFont

    tl = load("timeline.json")
    cues = build_cues(tl)
    srt = []
    for i, c in enumerate(cues, 1):
        srt += [str(i), f"{srt_time(c['start'])} --> {srt_time(c['end'])}", "\n".join(wrap(c["text"])), ""]
    (DEMO / "pramaan_demo.srt").write_text("\n".join(srt))
    sd = B / "subs"
    shutil.rmtree(sd, ignore_errors=True)
    sd.mkdir()
    font = ImageFont.truetype("/System/Library/Fonts/Supplemental/Arial Bold.ttf", 40)
    for i, c in enumerate(cues):
        lines = wrap(c["text"])
        lw = [font.getbbox(l)[2] for l in lines]
        lh, padx, pady = 52, 26, 14
        bw, bh = max(lw) + 2 * padx, lh * len(lines) + 2 * pady
        img = Image.new("RGBA", (bw, bh), (0, 0, 0, 0))
        dr = ImageDraw.Draw(img)
        dr.rounded_rectangle((0, 0, bw - 1, bh - 1), radius=14, fill=(12, 12, 12, 178))
        for n, l in enumerate(lines):
            x = (bw - lw[n]) // 2
            y = pady + n * lh + 4
            dr.text((x + 2, y + 2), l, font=font, fill=(0, 0, 0, 200))
            dr.text((x, y), l, font=font, fill=(255, 255, 255, 255))
        img.save(sd / f"{i:03d}.png")
        c.update({"png": str((sd / f"{i:03d}.png").relative_to(B)), "w": bw, "h": bh})
    save("cues.json", cues)
    print(f"  {len(cues)} cues → pramaan_demo.srt; longest line {max(len(l) for c in cues for l in wrap(c['text']))} chars; "
          f"durations {min(c['end'] - c['start'] for c in cues):.2f}–{max(c['end'] - c['start'] for c in cues):.2f}s")


# --------------------------------------------------------------------------------------
# 7. assemble
# --------------------------------------------------------------------------------------
def stage_assemble():
    tl = load("timeline.json")
    cues = load("cues.json")
    lst = B / "concat.txt"
    lst.write_text("".join(f"file '{(B / 'video' / (s['id'] + '.mp4')).as_posix()}'\n" for s in tl["scenes"]))
    raw = B / "video_raw.mp4"
    run(["ffmpeg", "-v", "error", "-y", "-f", "concat", "-safe", "0", "-i", str(lst), "-c", "copy", str(raw)])
    inputs = ["-i", str(raw), "-i", str(B / "mix.wav")]
    graph, last = [], "0:v"
    for i, c in enumerate(cues):
        inputs += ["-i", str(B / c["png"])]
        x, y = (W - c["w"]) // 2, H - c["h"] - 22
        tag = f"v{i}"
        graph.append(f"[{last}][{i + 2}:v]overlay=x={x}:y={y}:enable='between(t,{c['start']:.3f},{c['end']:.3f})'[{tag}]")
        last = tag
    script = B / "overlay.filter"
    script.write_text(";\n".join(graph))
    out = DEMO / "pramaan_demo.mp4"
    run(["ffmpeg", "-v", "error", "-y", *inputs, "-/filter_complex", str(script), "-map", f"[{last}]",
         "-map", "1:a", "-r", str(FPS), "-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-pix_fmt", "yuv420p",
         "-c:a", "aac", "-b:a", "192k", "-t", f"{tl['total']:.4f}", "-movflags", "+faststart", str(out)])
    print(f"  wrote {out.relative_to(REPO)} ({ffprobe_duration(out):.2f}s, {out.stat().st_size / 1e6:.1f} MB)")


# --------------------------------------------------------------------------------------
# 8. review
# --------------------------------------------------------------------------------------
def stage_review():
    tl = load("timeline.json")
    out = DEMO / "pramaan_demo.mp4"
    rd = B / "review"
    shutil.rmtree(rd, ignore_errors=True)
    rd.mkdir()
    shots = []
    for s in tl["scenes"]:
        if s["kind"] == "app":
            for st in s["steps"]:
                shots.append((f"{s['id']}_{st['id']}", s["offset"] + st["start"] + st["dur"] * 0.85))
        else:
            shots.append((f"{s['id']}_mid", s["offset"] + s["dur"] * 0.6))
            shots.append((f"{s['id']}_end", s["offset"] + s["dur"] - 0.2))
    for name, t in shots:
        run(["ffmpeg", "-v", "error", "-y", "-ss", f"{t:.3f}", "-i", str(out), "-frames:v", "1", str(rd / f"{name}.jpg")])
    q = run(["ffprobe", "-v", "error", "-show_entries", "stream=codec_type,duration,width,height,r_frame_rate",
             "-of", "json", str(out)], capture_output=True, text=True).stdout
    streams = {s["codec_type"]: s for s in json.loads(q)["streams"]}
    vd, ad = float(streams["video"]["duration"]), float(streams["audio"]["duration"])
    # per-scene sync: every scene video must be exactly its frame-rounded audio slot
    worst = 0.0
    for s in tl["scenes"]:
        worst = max(worst, abs(ffprobe_duration(B / "video" / f"{s['id']}.mp4") - s["dur"]))
    report = {"total_s": round(tl["total"], 3), "video_s": vd, "audio_s": ad, "av_end_drift_s": round(abs(vd - ad), 3),
              "worst_scene_len_error_s": round(worst, 3), "size": f"{streams['video']['width']}x{streams['video']['height']}",
              "fps": streams["video"]["r_frame_rate"], "review_frames": str(rd.relative_to(REPO))}
    save("review.json", report)
    print(json.dumps(report, indent=1))


def stage_stills():
    """Quick layout check: 3 stills per HTML scene (after each half and at the end)."""
    from playwright.sync_api import sync_playwright

    tl = load("timeline.json")
    sd = B / "stills"
    sd.mkdir(exist_ok=True)
    stats = load("demo_stats.json")["stats"] if (B / "demo_stats.json").exists() else {"protected_inr": 7747, "block": 4}
    with sync_playwright() as p:
        br = p.chromium.launch(channel="chrome", headless=True)
        page = br.new_page(viewport={"width": W, "height": H})
        for s in [s for s in tl["scenes"] if s["kind"] == "html"]:
            starts = ",".join(f"{c['start']:.3f}" for c in s["sentences"])
            extra = f"&protected={stats['protected_inr']:.0f}&blocked={stats.get('block', 0)}" if s["id"] == "s6" else ""
            page.goto((DEMO / "scenes" / f"{s['id']}.html").as_uri() + f"?capture=1&d={s['dur']:.3f}&s={starts}{extra}")
            page.wait_for_function("window.SCENE_READY === true")
            for frac in (0.35, 0.7, 0.99):
                page.evaluate(f"seek({s['dur'] * frac:.3f})")
                page.screenshot(path=str(sd / f"{s['id']}_{int(frac * 100):02d}.jpg"), type="jpeg", quality=80)
        br.close()
    print(f"  stills in {sd.relative_to(REPO)}")


STAGES = {"tts": stage_tts, "stills": stage_stills, "timeline": stage_timeline, "audio": stage_audio, "demo": stage_demo,
          "scenes": stage_scenes, "subs": stage_subs, "assemble": stage_assemble, "review": stage_review}

if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("stages", nargs="+", choices=[*STAGES, "all"])
    ap.add_argument("--only", nargs="*", help="limit `scenes` to these scene ids")
    a = ap.parse_args()
    B.mkdir(parents=True, exist_ok=True)
    names = list(STAGES) if "all" in a.stages else a.stages
    for n in names:
        print(f"▸ {n}")
        t = time.time()
        STAGES[n](a.only) if n == "scenes" else STAGES[n]()
        print(f"  ({time.time() - t:.1f}s)")
